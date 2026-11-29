"""对象与名单导入内核：班级 / 教师 / 学生 / 场地（纯函数，不注册路由）。

契约（docs/07 §16，卡 P0-1）：
    POST /api/import/objects?type=classes|teachers|students|resources
    一条路由、路径固定、type 走 query —— 不做路径参数
    （R6.2：带路径参数的路由注册不上，表现为 404 静默）。

为什么不复用 /api/import/csv 自动判表头：
    「班级,教师,课程,…」与「班级,名称,…」开头一样，sniff 判错会把对象写进日程
    （或反过来），而两条写路径的权限档位不同，出错只报「契约不符」，查不出来。

四条硬规矩（评审会盯的）：
  1. **不自动建上级**：学生表里出现不存在的班级 → 报错并指行号。
     隐式创建的话，一个错别字就多一个垃圾班级，事后只能人工清。
  2. **导入顺序固定**：班级 → 教师 → 学生 → 场地（`b_import_common.IMPORT_ORDER`）。
     classes 的「上级」允许引用同一文件里**更靠前**的班级（按行序落库），
     引用后面的行 → 报错并指行号（结果可预期，不靠「多跑几遍就好了」）。
  3. **幂等**：同名（同父）已存在 → 跳过并计数，不重复建、不报错。
     与日程导入共用 `b_import_common` 的同一套计数口径。
  4. **上限**：复用 `b_import_common.MAX_ROWS` 的截断语义，
     不给学生导入另发明一个 5000 行的新上限。

🔴 教师**不写 object_edges**：`build_occupancy` 会把 group 参与者展开成
descendants（occupancy.py:848-852），教师挂到班下会被当成班级成员参与占用展开，
凭空造出「同一个老师同时上两节课」的假冲突。教师的「所属组」只走 group_roles 授权。

只用 Python 标准库。
"""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass, field

from . import b_import_common as C
from .http_api import ApiError

from scheduler.authz import grant_role
from scheduler.object_graph import add_edge, create_object, create_user, get_root_group

#: 临时口令字符集：剔除易混字符（0/O、1/l/I），老师口头转告时不至于听错
_PW_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_PW_LEN = 10

#: 场地容量上限（防御性；真实教室不会超过这个数）
_MAX_CAPACITY = 100000


@dataclass(frozen=True)
class Spec:
    """一类对象的列定义。列窄是刻意的：空单元格与「不该填」必须分得清。"""

    kind: str                      # objects.kind
    columns: tuple[str, ...]
    required: tuple[str, ...]
    label: str                     # 人话名称，用于错误文案


SPECS: dict[str, Spec] = {
    "classes": Spec("group", ("名称", "上级"), ("名称",), "班级"),
    "teachers": Spec("user", ("姓名", "登录名", "所属组"), ("姓名", "登录名", "所属组"), "教师"),
    "students": Spec("user", ("姓名", "班级"), ("姓名", "班级"), "学生"),
    "resources": Spec("resource", ("名称", "资源类型", "容量"), ("名称",), "场地"),
}


@dataclass
class Applied:
    """一次真实写入的结果计数（dry_run 与真写走同一段代码，只是在不同连接上）。"""

    created: int = 0
    skipped: int = 0
    grants: int = 0
    credentials: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 内存副本（dry_run 用真写预演，不是"假装写一遍"）
# ---------------------------------------------------------------------------


def memory_copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    """整库备份到内存副本：预演在副本上真写 + 真 commit，close() 即丢弃。

    为什么不在原库上 dry_run：原库的写入路径全是 `conn.commit()`（领域层红线），
    没有外层事务可回滚；只有副本能保证「预演绝不落库」。
    """
    preview = sqlite3.connect(":memory:")
    preview.row_factory = sqlite3.Row
    conn.backup(preview)
    return preview


# ---------------------------------------------------------------------------
# 查询辅助（全部带 org_id：跨组织既不是候选、也不能被解析成功）
# ---------------------------------------------------------------------------


def _find_group(conn: sqlite3.Connection, org_id: str, name: str) -> tuple[str | None, str | None]:
    """按名字在本组织内找组（班级/年级都 kind='group'）。

    >1 命中 → 报错并列出候选，绝不取第一条：取第一条会把学生挂到别的班，
    且不报错 —— 本项目最贵的 bug 类型就是这种静默错。
    """
    rows = conn.execute(
        "SELECT id FROM objects WHERE org_id = ? AND kind = 'group' AND name = ? ORDER BY id",
        (org_id, name),
    ).fetchall()
    if not rows:
        return None, f"「{name}」在系统里不存在（请先导入班级，再导入依赖它的对象）"
    if len(rows) > 1:
        ids = "、".join(r["id"] for r in rows)
        return None, f"「{name}」在本组织内有 {len(rows)} 个同名组，无法确定是哪个：{ids}"
    return rows[0]["id"], None


def _child_of(
    conn: sqlite3.Connection, org_id: str, kind: str, name: str, parent_id: str
) -> tuple[str | None, str | None]:
    """查「同父之下同名同 kind」的既有对象（幂等键的唯一实现）。

    返回 (object_id, error)。error 只在「已存在多条」时给：那是数据脏了，
    必须让管理员人工清理，不能默默挑一条。
    """
    rows = conn.execute(
        "SELECT o.id FROM objects o"
        " JOIN object_edges e ON e.descendant_id = o.id"
        " WHERE o.org_id = ? AND o.kind = ? AND o.name = ?"
        "   AND e.ancestor_id = ? AND e.depth = 1"
        " ORDER BY o.id",
        (org_id, kind, name, parent_id),
    ).fetchall()
    if len(rows) > 1:
        ids = "、".join(r["id"] for r in rows)
        return None, f"「{name}」在同一上级下已存在 {len(rows)} 条，需人工清理：{ids}"
    return (rows[0]["id"] if rows else None), None


def _user_by_login(conn: sqlite3.Connection, login: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT u.id, u.object_id, o.name FROM users u"
        " JOIN objects o ON o.id = u.object_id WHERE u.login = ?",
        (login,),
    ).fetchone()


def _has_grant(conn: sqlite3.Connection, org_id: str, group_id: str, user_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM group_roles WHERE org_id = ? AND group_id = ? AND user_id = ?",
        (org_id, group_id, user_id),
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# 校验 + 计划（先全量校验，任一行错 → 一条都不写）
# ---------------------------------------------------------------------------


def _plan(
    conn: sqlite3.Connection,
    org_id: str,
    object_type: str,
    header: list[str],
    rows: list[tuple[int, list[str]]],
) -> tuple[list[dict], list[dict]]:
    """把 CSV 行校验成计划条目。返回 (计划, 错误)。

    🔴 错误跨行全收：第 3 行坏不遮第 7 行的错。每行只报第一个错，
    足够定位，也避免一屏 20 条同类提示。
    """
    spec = SPECS[object_type]
    errors: list[dict] = []

    def err(line: int, message: str) -> None:
        errors.append({"line": line, "message": message})

    idx = {name: i for i, name in enumerate(header)}

    def cell(cells: list[str], name: str) -> str:
        i = idx.get(name)
        if i is None or i >= len(cells):
            return ""
        return cells[i]

    # classes 的「上级」可引用本文件里更靠前的行 → 先记下每个名称首次出现的行序
    declared: dict[str, int] = {}
    if object_type == "classes":
        for pos, (_line, cells) in enumerate(rows):
            name = cell(cells, "名称")
            if name:
                declared.setdefault(name, pos)

    plan: list[dict] = []
    for pos, (line, cells) in enumerate(rows):
        item: dict = {"line": line, "pos": pos}

        if object_type == "classes":
            name = cell(cells, "名称")
            parent = cell(cells, "上级")
            item.update(name=name, parent=parent)
            if not name:
                err(line, "缺少「名称」（班级名必填）")
                continue
            if len(name) > C.MAX_NAME_LEN:
                err(line, f"名称超过 {C.MAX_NAME_LEN} 字")
                continue
            if parent:
                if parent == name:
                    err(line, "上级不能是自己")
                    continue
                if parent in declared:
                    if declared[parent] > pos:
                        err(
                            line,
                            f"上级「{parent}」出现在第 {declared[parent] + 2} 行，"
                            "请把上级排在它前面（本文件按行序落库）",
                        )
                        continue
                else:
                    gid, gerr = _find_group(conn, org_id, parent)
                    if gerr:
                        err(line, f"上级{gerr}（不会自动创建上级）")
                        continue
                    item["parent_id"] = gid

        elif object_type == "teachers":
            name = cell(cells, "姓名")
            login = cell(cells, "登录名")
            group = cell(cells, "所属组")
            item.update(name=name, login=login, group=group)
            if not name or not login or not group:
                err(line, "「姓名 / 登录名 / 所属组」三列都必填")
                continue
            if len(name) > C.MAX_NAME_LEN or len(login) > C.MAX_NAME_LEN:
                err(line, f"姓名或登录名超过 {C.MAX_NAME_LEN} 字")
                continue
            gid, gerr = _find_group(conn, org_id, group)
            if gerr:
                err(line, f"所属组{gerr}（不会自动创建）")
                continue
            item["group_id"] = gid
            existing_user = _user_by_login(conn, login)
            if existing_user is not None:
                if existing_user["name"] != name:
                    err(
                        line,
                        f"登录名「{login}」已被「{existing_user['name']}」占用，"
                        "不能给另一个人使用",
                    )
                    continue
                item["existing_uid"] = existing_user["id"]
                item["existing_obj"] = existing_user["object_id"]

        elif object_type == "students":
            name = cell(cells, "姓名")
            klass = cell(cells, "班级")
            item.update(name=name, class_name=klass)
            if not name or not klass:
                err(line, "「姓名 / 班级」两列都必填")
                continue
            if len(name) > C.MAX_NAME_LEN:
                err(line, f"姓名超过 {C.MAX_NAME_LEN} 字")
                continue
            cid, cerr = _find_group(conn, org_id, klass)
            if cerr:
                err(line, f"班级{cerr}（不会自动创建班级）")
                continue
            item["class_id"] = cid

        else:  # resources
            name = cell(cells, "名称")
            rtype = cell(cells, "资源类型") or None
            raw_cap = cell(cells, "容量")
            item.update(name=name, rtype=rtype)
            if not name:
                err(line, "缺少「名称」（场地名必填）")
                continue
            if len(name) > C.MAX_NAME_LEN:
                err(line, f"名称超过 {C.MAX_NAME_LEN} 字")
                continue
            if raw_cap:
                try:
                    cap = int(raw_cap)
                except ValueError:
                    err(line, f"容量必须是整数，收到「{raw_cap}」")
                    continue
                if not 0 <= cap <= _MAX_CAPACITY:
                    err(line, f"容量必须在 0–{_MAX_CAPACITY} 之间，收到 {cap}")
                    continue
                item["capacity"] = cap
            else:
                item["capacity"] = None
            if rtype and len(rtype) > C.MAX_NAME_LEN:
                err(line, f"资源类型超过 {C.MAX_NAME_LEN} 字")
                continue

        plan.append(item)

    return plan, errors


# ---------------------------------------------------------------------------
# 落库（与 dry_run 共用同一段代码，只换连接）
# ---------------------------------------------------------------------------


def _apply(
    conn: sqlite3.Connection, org_id: str, object_type: str, plan: list[dict]
) -> tuple[Applied, list[dict]]:
    """按计划顺序落库。返回 (计数, 提示列表)。

    提示（warnings）≠ 错误：跳过是幂等的正常结果，但用户必须看得见，
    否则「导了 40 个学生、只建了 38 个」永远没人发现。
    """
    out = Applied()
    warnings: list[dict] = []
    root_id = None

    # 教师可能一行一个组、同一人多行 → 登录名 → (users.id, objects.id)
    teacher_ids: dict[str, tuple[str, str]] = {}
    # 班级在本次文件内新建的 id（供后面行的「上级」引用）
    class_ids: dict[str, str] = {}

    if object_type in ("classes", "resources"):
        root_id = get_root_group(conn, org_id)
        if root_id is None:
            raise ApiError(400, "该组织没有根组（全校），无法挂载对象，请先重建组织数据")

    for item in plan:
        line = item["line"]

        if object_type == "classes":
            parent_id = item.get("parent_id") or class_ids.get(item["parent"]) or root_id
            existing, derr = _child_of(conn, org_id, "group", item["name"], parent_id)
            if derr:
                warnings.append({"line": line, "message": derr})
                out.skipped += 1
                continue
            if existing:
                class_ids[item["name"]] = existing
                out.skipped += 1
                continue
            oid = create_object(conn, org_id, "group", item["name"])
            add_edge(conn, parent_id, oid)
            class_ids[item["name"]] = oid
            out.created += 1

        elif object_type == "teachers":
            login = item["login"]
            uid = item.get("existing_uid")
            if uid is None and login in teacher_ids:
                uid = teacher_ids[login][0]
            if uid is None:
                oid = create_object(conn, org_id, "user", item["name"])
                password = _temp_password()
                uid = create_user(conn, oid, login, password, role="teacher")
                # C1：导入生成的是一次性口令 → 首次登录必须改密（否则临时口令长期有效）
                conn.execute(
                    "UPDATE users SET must_change_password = 1 WHERE id = ?", (uid,)
                )
                conn.commit()
                teacher_ids[login] = (uid, oid)
                out.created += 1
                out.credentials.append({"login": login, "password": password})
            else:
                teacher_ids.setdefault(login, (uid, item.get("existing_obj")))
                out.skipped += 1
            # 授权补齐：已存在的教师第二次导入带新组时，权限必须补上，
            # 否则「导入成功」但权限没变 = 静默失效。
            if not _has_grant(conn, org_id, item["group_id"], uid):
                grant_role(conn, org_id, item["group_id"], uid, "own")
                out.grants += 1

        elif object_type == "students":
            class_id = item["class_id"]
            existing, derr = _child_of(conn, org_id, "user", item["name"], class_id)
            if derr:
                warnings.append({"line": line, "message": derr})
                out.skipped += 1
                continue
            if existing:
                warnings.append(
                    {
                        "line": line,
                        "message": f"「{item['name']}」在该班已存在，已跳过（若确有重名学生，请改名区分后重导）",
                    }
                )
                out.skipped += 1
                continue
            oid = create_object(conn, org_id, "user", item["name"])
            add_edge(conn, class_id, oid)
            out.created += 1

        else:  # resources
            existing, derr = _child_of(conn, org_id, "resource", item["name"], root_id)
            if derr:
                warnings.append({"line": line, "message": derr})
                out.skipped += 1
                continue
            if existing:
                out.skipped += 1
                continue
            oid = create_object(
                conn, org_id, "resource", item["name"], capacity=item.get("capacity")
            )
            add_edge(conn, root_id, oid)
            if item.get("rtype"):
                conn.execute(
                    "UPDATE objects SET resource_type = ? WHERE id = ?", (item["rtype"], oid)
                )
                conn.commit()
            out.created += 1

    return out, warnings


def _temp_password() -> str:
    """随机临时口令（10 字符）：只在本响应出现一次，不入库明文、不写日志。"""
    return "".join(secrets.choice(_PW_ALPHABET) for _ in range(_PW_LEN))


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------


def run_import_objects(
    conn: sqlite3.Connection,
    org_id: str,
    actor_id: str | None,
    object_type: str,
    csv_text: str,
    encoding: str,
    dry_run: bool,
):
    """完整流程。返回 200 dict 或 (400, dict)（行错误全在 errors 里）。

    400 用元组而不是 ApiError：ApiError 只能带一条 message，而行错误必须
    带**全部**行号（与 /api/import/csv 同口径，前端只需一套错误渲染）。
    """
    spec = SPECS.get(object_type)
    if spec is None:
        raise ApiError(
            400,
            f"type 必须是 {'/'.join(SPECS)} 之一，收到 {object_type!r}",
        )
    # 先补表结构：dry_run 的内存副本要带 resource_type 列，否则预演直接 500
    # （副本是旧库的备份，旧库没有这一列）。幂等，连跑两次结果一致。
    C.ensure_import_tables(conn)

    header, rows = C.parse_table(csv_text)
    errors: list[dict] = []

    def with_errors_csv(payload: dict) -> dict:
        """B1：400 里补上「出错行原样 CSV」，让老师改完存回去就能重导。

        只加在 400 上（200 不需要）；不加进 import_events —— 那是隐私红线。
        """
        payload["errors_csv"] = C.build_errors_csv(header, rows, errors)
        payload["errors_filename"] = C.errors_filename(f"{object_type}-错误行")
        return payload

    if not header:
        errors.append({"line": 1, "message": "CSV 为空：第一行必须是列名"})
        return 400, with_errors_csv(
            _payload(object_type, dry_run, encoding, 0, 0, 0, errors, [], None, 0)
        )

    missing = [c for c in spec.required if c not in header]
    if missing:
        errors.append({"line": 1, "message": f"表头缺少必填列：{'、'.join(missing)}"})
    unknown = [c for c in header if c not in spec.columns]
    if unknown:
        errors.append(
            {"line": 1, "message": f"表头出现不认识的列（本接口不静默忽略未知列）：{'、'.join(unknown)}"}
        )
    if errors:
        return 400, with_errors_csv(
            _payload(object_type, dry_run, encoding, 0, 0, 0, errors, [], None, len(rows))
        )

    kept, truncated, total = C.take_batch(rows)
    plan, plan_errors = _plan(conn, org_id, object_type, header, kept)
    if plan_errors:
        errors.extend(plan_errors)   # 让 errors_csv 能看到具体是哪些行
        return 400, with_errors_csv(
            _payload(object_type, dry_run, encoding, 0, 0, 0, plan_errors, [], None, total)
        )

    if dry_run:
        preview = memory_copy(conn)
        try:
            applied, warnings = _apply(preview, org_id, object_type, plan)
        finally:
            preview.close()
        # 预演不返回口令：预演生成的口令不会落库，给了会让人误以为能直接登录
        return _payload(
            object_type, True, encoding, applied.created, applied.skipped,
            applied.grants, [], warnings, C.next_hint(truncated, total, len(kept)), total,
        )

    C.ensure_import_tables(conn)
    applied, warnings = _apply(conn, org_id, object_type, plan)
    C.record_import_event(
        conn,
        org_id,
        actor_id,
        object_type,
        applied.created,
        applied.skipped,
        len(warnings),
        {"truncated": truncated, "total_rows": total, "encoding": encoding},
    )
    return _payload(
        object_type, False, encoding, applied.created, applied.skipped,
        applied.grants, [], warnings, C.next_hint(truncated, total, len(kept)), total,
        credentials=applied.credentials,
    )


def _payload(
    object_type: str,
    dry_run: bool,
    encoding: str,
    created: int,
    skipped: int,
    grants: int,
    errors: list[dict],
    warnings: list[dict],
    hint: str | None,
    total_rows: int,
    credentials: list[dict] | None = None,
) -> dict:
    """统一响应体。键序稳定，便于前端与测试逐字比对。"""
    return {
        "ok": not errors,
        "dry_run": dry_run,
        "type": object_type,
        "created": created,
        "skipped": skipped,
        "grants": grants,
        "truncated": bool(hint),
        "total_rows": total_rows,
        "encoding": encoding,
        "errors": errors,
        "warnings": warnings,
        "credentials": credentials or [],
        "next_hint": hint,
    }
