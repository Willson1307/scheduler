"""对象不可用时段（教师请假 / 教室维修）：内核（卡 B）。

为什么需要它：
    现在要表达「张老师周三请假」，只能把那天 5–8 条课**一条条取消**，
    而且一键消解会去动**别人的**课（消解器只认「日程 vs 日程」的冲突）。
    一次请假产生 8 次操作 + 一批看不懂的挪动，老师会直接放弃用系统。

建模口径（🔴 三条必须一起看，任何一条漏了都会「看起来生效、其实没有」）：
  1. 不可用 = **对象 × 日期区间 × 节次**。节次掩码用「当天位」（`1<<节次`，
     `0x2` = 第 1 节），与 `POST /api/exceptions` 的 `new_mask` 同一套写法；
     日期由 `date_from/date_to` 给出，因此同一份记录对区间内每一天都按「当天第 N 节」解释。
  2. 冲突侧：在**这层**把「不可用」与已有占用求交，产出 `reason="unavailable"` 的
     冲突条目。⛔ 不改 `occupancy.py`：领域层红线（R7.1/R7.2），
     占用语义的两条读取路径（展开 / 硬冲突）必须同步改，那是单独立项的破坏性变更。
  3. 消解侧：只挪**与不可用对象相关**的日程，且挪到「该日程全部参与对象都空 +
     不在任何不可用时段」的位置。别人的课一条不动（这是本卡的核心诉求）。

审计：写 `ops_events`（本模块建表）。⛔ **不写 `event_log`** —— 那是试用采集表
（`org_kind` 只认 trial/demo、payload 有字段白名单），混进去会污染章程第八条(六)
的资格项数据；同 P0-1 的 `import_events` 取舍。

只用 Python 标准库。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

from .http_api import ApiError

from scheduler.db import new_id
from scheduler.occupancy import build_occupancy
from scheduler.slots import MAX_PERIODS_PER_DAY, bit, decode_mask, load_slot_config

#: 单条记录的日期跨度上限（防手滑把「一个学期」写成不可用）
MAX_SPAN_DAYS = 400

#: 一次查询的时间窗上限（与 /api/calendar/days 同口径）
MAX_QUERY_DAYS = 400


# ---------------------------------------------------------------------------
# 建表（幂等，PRAGMA/IF NOT EXISTS；⛔ 不写进 schema.sql，见 docs/02 §六）
# ---------------------------------------------------------------------------


def ensure_unavailability_tables(conn: sqlite3.Connection) -> None:
    """建 `object_unavailability` 与 `ops_events`（幂等，连跑两次结果一致）。

    先查 `sqlite_master`：两张表都在就**直接返回**，不执行任何 DDL、不 commit。
    这函数会被 `/api/conflicts` 每次调用（老库可能没有这两张表），
    每次都 CREATE + commit 会在只读请求里制造无谓的写事务。
    """
    names = {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name IN ('object_unavailability', 'ops_events')"
        ).fetchall()
    }
    if len(names) == 2:
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS object_unavailability ("
        "  id          TEXT PRIMARY KEY,"
        "  org_id      TEXT NOT NULL,"
        "  object_id   TEXT NOT NULL,"
        "  date_from   TEXT NOT NULL,"          # YYYY-MM-DD（含）
        "  date_to     TEXT NOT NULL,"          # YYYY-MM-DD（含）
        "  mask        INTEGER NOT NULL,"       # 当天位掩码：1<<节次（0x2 = 第 1 节）
        "  reason      TEXT,"                   # 人话：请假 / 维修 / 教研…
        "  created_by  TEXT,"
        "  created_at  TEXT NOT NULL DEFAULT (datetime('now'))"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_unavail_org_date"
        " ON object_unavailability(org_id, date_from, date_to)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_unavail_object"
        " ON object_unavailability(org_id, object_id)"
    )
    # 业务审计（不写 event_log：那是试用采集表，见模块头）
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ops_events ("
        "  id          TEXT PRIMARY KEY,"
        "  org_id      TEXT NOT NULL,"
        "  actor_id    TEXT,"
        "  action      TEXT NOT NULL,"           # unavailability.create / .delete
        "  target_type TEXT NOT NULL,"           # object_unavailability
        "  target_id   TEXT,"
        "  detail_json TEXT NOT NULL DEFAULT '{}',"
        "  created_at  TEXT NOT NULL DEFAULT (datetime('now'))"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ops_events_org ON ops_events(org_id, created_at)"
    )
    conn.commit()


def _audit(conn, org_id: str, actor_id: str | None, action: str, target_id: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO ops_events (id, org_id, actor_id, action, target_type, target_id, detail_json)"
        " VALUES (?,?,?,?,'object_unavailability',?,?)",
        (new_id("ops"), org_id, actor_id, action, target_id, json.dumps(detail, ensure_ascii=False)),
    )


# ---------------------------------------------------------------------------
# 掩码与日期
# ---------------------------------------------------------------------------


def parse_mask(raw) -> int:
    """`0x0006` / `6` / 6 → 当天位掩码（1<<节次）。位 0 无意义、上限 16 节。"""
    if isinstance(raw, bool):
        raise ApiError(400, "mask 必须是十六进制字符串或整数")
    if isinstance(raw, str):
        text = raw.strip()
        if text.lower().startswith("0x"):
            text = text[2:]
        try:
            mask = int(text, 16)
        except ValueError as exc:
            raise ApiError(400, f"mask 不是合法十六进制：{raw!r}") from exc
    elif isinstance(raw, int):
        mask = raw
    else:
        raise ApiError(400, f"mask 必须是十六进制字符串或整数，收到 {type(raw).__name__}")

    if mask == 0:
        raise ApiError(400, "mask 不能为 0：不可用至少要有 1 节（全天不可用请填 0xFFFE）")
    if mask & 1:
        raise ApiError(400, f"mask 的位 0 无意义（节次从 1 开始），收到 {raw!r}")
    if mask >> (MAX_PERIODS_PER_DAY + 1):
        raise ApiError(400, f"mask 超出每天 {MAX_PERIODS_PER_DAY} 节的宽度，收到 {raw!r}")
    return mask


def mask_periods(mask: int) -> list[int]:
    """当天位掩码 → 节次列表（1-based，升序）。"""
    return [p for p in range(1, MAX_PERIODS_PER_DAY + 1) if (mask >> p) & 1]


def parse_iso(raw, field: str) -> date:
    if not isinstance(raw, str) or len(raw.strip()) != 10:
        raise ApiError(400, f"{field} 需要 YYYY-MM-DD 格式，收到 {raw!r}")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ApiError(400, f"{field} 不是合法日期：{raw!r}") from exc


# ---------------------------------------------------------------------------
# 权限：own 档，且对象必须在我能管的组里
# ---------------------------------------------------------------------------


def covering_groups(conn: sqlite3.Connection, object_id: str) -> set[str]:
    """「谁管这个对象」→ 覆盖它的组集合。

    三部分（少一部分就会误判，与 docs/06 §9 同源）：
      ① 它自己的祖先组（班级/场地/学生都挂在组下）；
      ② 它本身就是组时，包含它自己（组长管自己）；
      ③ **教师不挂 object_edges**（P0-1 铁律，只走 `group_roles`）→
         必须把它有授权的组也算进来，否则「给老师记请假」永远 403。
    """
    ids: set[str] = set()
    row = conn.execute("SELECT kind FROM objects WHERE id = ?", (object_id,)).fetchone()
    kind = row["kind"] if row else None
    if kind == "group":
        ids.add(object_id)
    for r in conn.execute(
        "SELECT e.ancestor_id AS aid FROM object_edges e"
        " JOIN objects o ON o.id = e.ancestor_id"
        " WHERE e.descendant_id = ? AND o.kind = 'group'",
        (object_id,),
    ).fetchall():
        ids.add(r["aid"])
    for r in conn.execute(
        "SELECT gr.group_id AS gid FROM group_roles gr JOIN users u ON u.id = gr.user_id"
        " WHERE u.object_id = ?",
        (object_id,),
    ).fetchall():
        ids.add(r["gid"])
    return ids


def require_own_on_object(conn: sqlite3.Connection, user_id: str, object_id: str) -> None:
    """写权限：对「覆盖该对象的组」中至少一个拥有 own 档；跨组织直接 403。

    🔴 越权一律 403，不返回空列表（R11.5）：空集合会被当成「没有不可用时段」。
    """
    from scheduler import authz  # 延迟导入：避免 server 包初始化期循环依赖

    groups = covering_groups(conn, object_id)
    if not groups:
        raise ApiError(404, "对象不存在或没有被任何组包含")
    for gid in sorted(groups):
        if authz.effective_level(conn, user_id, gid) == "own":
            return
    raise ApiError(403, "需要该对象所属组的 own 档权限")


# ---------------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------------


def create(
    conn: sqlite3.Connection,
    org_id: str,
    actor_id: str,
    *,
    object_id,
    date_from,
    date_to,
    mask=None,
    periods=None,
    reason=None,
) -> dict:
    """新增一条不可用记录（直接生效，不走审批）。"""
    if not isinstance(object_id, str) or not object_id.strip():
        raise ApiError(400, "缺少 object_id（哪位老师 / 哪间教室）")
    oid = object_id.strip()
    row = conn.execute(
        "SELECT id, name, kind FROM objects WHERE id = ? AND org_id = ?", (oid, org_id)
    ).fetchone()
    if row is None:
        # 别组织的对象 → 403（不是 404）：不泄露它是否存在
        other = conn.execute("SELECT 1 FROM objects WHERE id = ?", (oid,)).fetchone()
        raise ApiError(403 if other else 404, "对象不属于当前组织" if other else "对象不存在")

    require_own_on_object(conn, actor_id, oid)

    d1 = parse_iso(date_from, "date_from")
    d2 = parse_iso(date_to or date_from, "date_to")
    if d2 < d1:
        raise ApiError(400, f"date_to（{d2}）早于 date_from（{d1}）")
    if (d2 - d1).days + 1 > MAX_SPAN_DAYS:
        raise ApiError(400, f"日期跨度超过 {MAX_SPAN_DAYS} 天，请分段登记")
    # 也接受「节次列表」（periods），由服务端换算成掩码：
    # 🔴 前端不做位运算（AGENTS §8），让前端自己 1<<n 拼掩码就是把位序搬到浏览器里，
    #    两处位序一旦漂移，界面显示第 3 节、库里存成第 4 节，且不报错。
    if mask is None and periods is not None:
        if not isinstance(periods, list) or not periods:
            raise ApiError(400, "periods 必须是非空的节次数组（1..16）")
        pmask = 0
        for p in periods:
            if isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= MAX_PERIODS_PER_DAY:
                raise ApiError(400, f"periods 含非法节次：{p!r}（应为 1..{MAX_PERIODS_PER_DAY} 的整数）")
            pmask |= 1 << p
    else:
        pmask = parse_mask(mask)

    cand = conn.execute(
        "SELECT id FROM object_unavailability WHERE org_id = ? AND object_id = ?"
        " AND date_from = ? AND date_to = ? AND mask = ?",
        (org_id, oid, d1.isoformat(), d2.isoformat(), pmask),
    ).fetchone()
    if cand is not None:
        raise ApiError(409, "同一对象、同一区间、同一节次已有记录（重复登记）")

    uid = new_id("un")
    conn.execute(
        "INSERT INTO object_unavailability"
        " (id, org_id, object_id, date_from, date_to, mask, reason, created_by)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (uid, org_id, oid, d1.isoformat(), d2.isoformat(), pmask,
         (reason or "").strip() or None, actor_id),
    )
    _audit(
        conn, org_id, actor_id, "unavailability.create", uid,
        {"object_id": oid, "date_from": d1.isoformat(), "date_to": d2.isoformat(),
         "mask": hex(pmask), "reason": (reason or "").strip()},
    )
    conn.commit()
    return _row_payload(conn, {
        "id": uid, "object_id": oid, "date_from": d1.isoformat(),
        "date_to": d2.isoformat(), "mask": pmask, "reason": (reason or "").strip() or None,
        "created_by": actor_id,
    })


def list_rows(
    conn: sqlite3.Connection,
    org_id: str,
    *,
    object_id: str | None = None,
    date_from=None,
    date_to=None,
) -> list[dict]:
    """列不可用记录（可选按对象 / 区间过滤）。"""
    sql = (
        "SELECT id, object_id, date_from, date_to, mask, reason, created_by"
        " FROM object_unavailability WHERE org_id = ?"
    )
    args: list = [org_id]
    if object_id:
        sql += " AND object_id = ?"
        args.append(object_id)
    if date_from:
        sql += " AND date_to >= ?"
        args.append(parse_iso(date_from, "from").isoformat())
    if date_to:
        sql += " AND date_from <= ?"
        args.append(parse_iso(date_to, "to").isoformat())
    if date_from and date_to:
        d1 = parse_iso(date_from, "from")
        d2 = parse_iso(date_to, "to")
        if d2 < d1:
            raise ApiError(400, "to 早于 from")
        if (d2 - d1).days + 1 > MAX_QUERY_DAYS:
            raise ApiError(400, f"查询跨度超过 {MAX_QUERY_DAYS} 天")
    sql += " ORDER BY date_from, object_id, id"
    return [_row_payload(conn, dict(r)) for r in conn.execute(sql, tuple(args)).fetchall()]


def _row_payload(conn: sqlite3.Connection, row: dict) -> dict:
    name = conn.execute(
        "SELECT name, kind FROM objects WHERE id = ?", (row["object_id"],)
    ).fetchone()
    return {
        "id": row["id"],
        "object_id": row["object_id"],
        "object_name": name["name"] if name else None,
        "object_kind": name["kind"] if name else None,
        "date_from": row["date_from"],
        "date_to": row["date_to"],
        "mask": hex(row["mask"]),
        "periods": mask_periods(row["mask"]),
        "reason": row.get("reason"),
        "created_by": row.get("created_by"),
    }


def delete(conn: sqlite3.Connection, org_id: str, actor_id: str, unavailability_id) -> dict:
    """撤销一条不可用记录。撤销后冲突必须回到原值（不残留任何东西）。"""
    if not isinstance(unavailability_id, str) or not unavailability_id.strip():
        raise ApiError(400, "缺少 id（撤销哪一条不可用记录）")
    uid = unavailability_id.strip()
    row = conn.execute(
        "SELECT * FROM object_unavailability WHERE id = ? AND org_id = ?", (uid, org_id)
    ).fetchone()
    if row is None:
        raise ApiError(404, "不可用记录不存在")
    require_own_on_object(conn, actor_id, row["object_id"])
    conn.execute("DELETE FROM object_unavailability WHERE id = ?", (uid,))
    _audit(conn, org_id, actor_id, "unavailability.delete", uid,
           {"object_id": row["object_id"], "date_from": row["date_from"],
            "date_to": row["date_to"], "mask": hex(row["mask"])})
    conn.commit()
    return {"ok": True, "id": uid, "deleted": 1}


# ---------------------------------------------------------------------------
# 冲突侧：把「不可用」与已有占用求交
# ---------------------------------------------------------------------------


def _ranges(conn, org_id: str, d0: date, d1: date) -> list[sqlite3.Row]:
    # 老库可能还没有这张表：读之前自己兜一层（幂等 + 命中即返回，不产生写事务）。
    # ⛔ 不要指望调用方保证 —— 消解/冲突/审批三条链路都会走到这里，
    #    漏一处就是「换个库就 500」，且只在没登记过不可用的库上出现。
    ensure_unavailability_tables(conn)
    return conn.execute(
        "SELECT * FROM object_unavailability WHERE org_id = ?"
        " AND date_to >= ? AND date_from <= ?",
        (org_id, d0.isoformat(), d1.isoformat()),
    ).fetchall()


def overlaps(conn: sqlite3.Connection, org_id: str, d0: date, d1: date) -> list[dict]:
    """返回「不可用 与 已有日程」的交集（一条 = 一个未处理点）。

    每条：{unavailability_id, object_id, schedule_id, date, week_mask, periods}
      · `week_mask` 是**周掩码**（`bit(dow, idx)`），与 occupancy 同一套；
      · `periods` 是这一天被不可用覆盖的节次（前端直接显示）。
    """
    ranges = _ranges(conn, org_id, d0, d1)
    if not ranges:
        return []
    by_obj: dict[str, list[sqlite3.Row]] = {}
    for r in ranges:
        by_obj.setdefault(r["object_id"], []).append(r)

    # 🔴 只重建「不可用覆盖到的那几天」的占用，不重建整个窗口（通常是 62 天）：
    #    一天请假却重算一学期，会让 /api/conflicts 从 3.1s 涨到 3.4s（实测 60 班），
    #    而这只是为了一条记录。窗口本身仍按调用方给的 d0/d1 过滤。
    lo = max(d0, min(date.fromisoformat(r["date_from"]) for r in ranges))
    hi = min(d1, max(date.fromisoformat(r["date_to"]) for r in ranges))
    if lo > hi:
        return []
    cfg = load_slot_config(conn, org_id)
    entries = build_occupancy(conn, org_id, lo, hi, cfg=cfg, expand_groups=False)

    out: list[dict] = []
    seen: set[tuple] = set()
    for e in entries:
        rows = by_obj.get(e.object_id)
        if not rows:
            continue
        iso = e.date.isoformat()
        for r in rows:
            if not (r["date_from"] <= iso <= r["date_to"]):
                continue
            hit = {idx for _dow, idx in decode_mask(e.mask)} & set(mask_periods(r["mask"]))
            if not hit:
                continue
            key = (r["id"], e.schedule_id, iso)
            if key in seen:
                continue
            seen.add(key)
            dow = e.date.isoweekday()
            week_mask = 0
            for idx in sorted(hit):
                week_mask |= bit(dow, idx)
            out.append({
                "unavailability_id": r["id"],
                "object_id": e.object_id,
                "schedule_id": e.schedule_id,
                "date": iso,
                "week_mask": week_mask,
                "periods": sorted(hit),
            })
    out.sort(key=lambda x: (x["date"], x["periods"], x["schedule_id"]))
    return out


def conflict_items(
    conn: sqlite3.Connection,
    org_id: str,
    d0: date,
    d1: date,
    *,
    objects: set[str] | None = None,
) -> list[dict]:
    """把 `overlaps` 转成 `/api/conflicts` 的条目形状（带 `reason="unavailable"`）。

    形状刻意与真实冲突**同构**（a / b / date / slots / readable 全给），
    只有两处不同：`b.schedule_id` 为空串（不存在第二条日程），条目多一个 `reason`。
    前端 `conflictTargets` 会跳过空 schedule_id，所以「提议改期」只会给真实那条。
    """
    items: list[dict] = []
    for ov in overlaps(conn, org_id, d0, d1):
        if objects is not None and ov["object_id"] not in objects:
            continue
        sched = conn.execute(
            "SELECT s.title AS title, o.name AS name, o.kind AS kind"
            " FROM schedules s LEFT JOIN objects o ON o.id = ?"
            " WHERE s.id = ?",
            (ov["object_id"], ov["schedule_id"]),
        ).fetchone()
        un = conn.execute(
            "SELECT * FROM object_unavailability WHERE id = ?", (ov["unavailability_id"],)
        ).fetchone()
        un_name = conn.execute(
            "SELECT name, kind FROM objects WHERE id = ?", (un["object_id"],)
        ).fetchone()
        dow = date.fromisoformat(ov["date"]).isoweekday()
        slots = [(dow, p) for p in ov["periods"]]
        readable = [{"dow": dow, "period": p} for p in ov["periods"]]
        side_obj = {
            "object_id": ov["object_id"],
            "object_name": sched["name"] if sched else ov["object_id"],
            "object_kind": sched["kind"] if sched else None,
        }
        items.append({
            "a": {
                "schedule_id": ov["schedule_id"],
                "object_id": side_obj["object_id"],
                "object_name": side_obj["object_name"],
                "object_kind": side_obj["object_kind"],
                "title": sched["title"] if sched else "",
                "date": ov["date"],
                "slots": slots,
                "readable": readable,
            },
            "b": {
                # 空串：这里**没有**第二条日程。前端据此不给它「提议改期」入口。
                "schedule_id": "",
                "object_id": un["object_id"],
                "object_name": un_name["name"] if un_name else un["object_id"],
                "object_kind": un_name["kind"] if un_name else None,
                "title": "不可用" + (f"：{un['reason']}" if un["reason"] else ""),
                "date": ov["date"],
                "slots": slots,
                "readable": readable,
            },
            "object_id": ov["object_id"],
            "role": "unavailable",
            "reason": "unavailable",
            "date": ov["date"],
            "slots": f"0x{ov['week_mask']:x}",
            "readable": readable,
            "raw_count": 1,
            "unavailability": {
                "id": un["id"],
                "object_id": un["object_id"],
                "object_name": un_name["name"] if un_name else un["object_id"],
                "reason": un["reason"],
                "date_from": un["date_from"],
                "date_to": un["date_to"],
                "mask": hex(un["mask"]),
            },
        })
    return items


# ---------------------------------------------------------------------------
# 硬约束：改到不可用时段一律拒绝（审批 / 临时改期共用同一处判定）
# ---------------------------------------------------------------------------


def blocked_mask(conn: sqlite3.Connection, org_id: str, object_ids, iso: str, week_mask: int) -> int:
    """给定对象集合在某天某掩码上，被不可用挡住的部分（0 = 没挡住）。"""
    ids = [o for o in object_ids if o]
    if not ids or not week_mask:
        return 0
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return 0
    periods = {idx for _dow, idx in decode_mask(week_mask)}
    if not periods:
        return 0
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT mask FROM object_unavailability WHERE org_id = ?"
        f" AND object_id IN ({placeholders}) AND date_from <= ? AND date_to >= ?",
        (org_id, *ids, iso, iso),
    ).fetchall()
    blocked: set[int] = set()
    for r in rows:
        blocked |= periods & set(mask_periods(r["mask"]))
    if not blocked:
        return 0
    dow = d.isoweekday()
    out = 0
    for p in blocked:
        out |= bit(dow, p)
    return out


def assert_slot_available(
    conn: sqlite3.Connection, org_id: str, schedule_id: str, iso: str, week_mask: int
) -> None:
    """硬约束：日程的参与对象在该时段不可用 → 409（不静默改成功）。"""
    from scheduler.solver.m2 import related_objects

    people, resources = related_objects(conn, schedule_id)
    hit = blocked_mask(conn, org_id, list(people) + list(resources), iso, week_mask)
    if hit:
        raise ApiError(
            409,
            f"{iso} 该时段有参与对象处于不可用状态（请假/维修），不能排到"
            f" 0x{hit:x} 这几节；请换一个时段，或先撤销那条不可用时段",
        )


# ---------------------------------------------------------------------------
# 消解侧：只挪「与不可用对象相关」的日程
# ---------------------------------------------------------------------------


def relocate(
    conn: sqlite3.Connection,
    org_id: str,
    d0: date,
    d1: date,
    *,
    movable_ids: set[str] | None = None,
    window_days: int = 5,
) -> dict:
    """把与不可用对象撞上的日程挪到「相关对象都空且不在不可用」的位置。

    返回 `{"moved": N, "remaining": M, "skipped": K, "moves": [...]}`：
      · `remaining` = 挪不动的（没空位 / 不在可动集合），前端据此如实提示；
      · **不 commit**：由调用方（POST /api/resolve）在同一事务里决定提交与否。
    别人的课一条不动 —— 候选位置必须让该日程的**全部**参与对象同时有空。
    """
    cfg = load_slot_config(conn, org_id)
    ov = overlaps(conn, org_id, d0, d1)
    if not ov:
        return {"moved": 0, "remaining": 0, "skipped": 0, "moves": []}

    from scheduler.solver.m2 import related_objects

    # 占用地图：(object_id, ISO) → 周掩码；挪完之后就地更新，避免两次挪到同一格
    busy: dict[tuple[str, str], int] = {}
    for e in build_occupancy(conn, org_id, d0, d1, cfg=cfg, expand_groups=False):
        key = (e.object_id, e.date.isoformat())
        busy[key] = busy.get(key, 0) | e.mask

    # 不可用地图：(object_id, ISO) → 不可用节次集合
    unavail: dict[tuple[str, str], set[int]] = {}
    for r in _ranges(conn, org_id, d0, d1):
        cur = date.fromisoformat(r["date_from"])
        end = date.fromisoformat(r["date_to"])
        ps = set(mask_periods(r["mask"]))
        while cur <= end:
            unavail.setdefault((r["object_id"], cur.isoformat()), set()).update(ps)
            cur += timedelta(days=1)

    def free(obj_ids: list[str], iso: str, periods: list[int]) -> bool:
        dow = date.fromisoformat(iso).isoweekday()
        mask = 0
        for p in periods:
            if cfg.get(dow, p) is None or not cfg.get(dow, p)["enabled"]:
                return False
            mask |= bit(dow, p)
        for oid in obj_ids:
            if busy.get((oid, iso), 0) & mask:
                return False
            if unavail.get((oid, iso), set()) & set(periods):
                return False
        return True

    moved: list[dict] = []
    remaining = 0
    skipped = 0
    for item in ov:
        sid = item["schedule_id"]
        if movable_ids is not None and sid not in movable_ids:
            skipped += 1
            continue
        people, resources = related_objects(conn, sid)
        involved = list(dict.fromkeys(list(people) + list(resources)))
        if not involved:
            involved = [item["object_id"]]
        need = item["periods"]
        old_iso = item["date"]
        old_dow = date.fromisoformat(old_iso).isoweekday()
        old_mask = 0
        for p in need:
            old_mask |= bit(old_dow, p)

        placed = None
        start = date.fromisoformat(old_iso)

        # ① 先试同一天其它节次（代价最小：日期不变，只换节次）
        for p in range(1, MAX_PERIODS_PER_DAY + 1):
            if p in need:
                continue
            if free(involved, old_iso, [p]):
                placed = (old_iso, [p])
                break

        # ② 再试前后几天（同周内；越近越优先）
        if placed is None:
            for delta in range(1, window_days + 1):
                for cand in (start + timedelta(days=delta), start - timedelta(days=delta)):
                    if not (d0 <= cand <= d1):
                        continue
                    iso = cand.isoformat()
                    if free(involved, iso, need):
                        placed = (iso, need)
                        break
                if placed:
                    break

        if placed is None:
            remaining += 1
            continue

        new_iso, new_periods = placed
        new_dow = date.fromisoformat(new_iso).isoweekday()
        new_mask = 0
        for p in new_periods:
            new_mask |= bit(new_dow, p)
        from . import b9_kernels as B9

        if new_iso == old_iso:
            # 同一天换节次：一条 move 例外就够（不动周掩码、不影响别的周）
            B9.create(
                conn, org_id, sid, old_iso, "move", new_mask,
                f"对象不可用：{old_iso} 换到第 {'/'.join(map(str, new_periods))} 节",
                commit=False,
            )
        else:
            # 🔴 跨天不能只写 move：`schedule_exceptions` 的 new_mask 是「当天位」，
            #    换到另一天必须「撤掉原那天 + 补一条一次性」。只写 move 会把
            #    周二的位置画在周一的日期上 —— 表面成功、实际课表还是错的。
            B9.create(
                conn, org_id, sid, old_iso, "cancel", None,
                f"对象不可用：{old_iso} 这节课改到 {new_iso}（见补课条）",
                commit=False,
            )
            _copy_once(conn, org_id, sid, new_iso, new_periods, cfg,
                       note=f"由 {old_iso} 改期")
        for oid in involved:
            busy[(oid, old_iso)] = busy.get((oid, old_iso), 0) & ~old_mask
            busy[(oid, new_iso)] = busy.get((oid, new_iso), 0) | new_mask
        moved.append({
            "schedule_id": sid,
            "from": old_iso,
            "to": new_iso,
            "periods": new_periods,
            "kind": "move" if new_iso == old_iso else "copy_once",
        })

    return {"moved": len(moved), "remaining": remaining, "skipped": skipped, "moves": moved}


def _copy_once(
    conn: sqlite3.Connection,
    org_id: str,
    src_sid: str,
    new_iso: str,
    periods: list[int],
    cfg,
    *,
    note: str,
) -> str:
    """把一条日程「这一天」复制成新日期上的一次性活动（跨天挪课用）。

    ⛔ 不调 `schedules.create_once`：它内部 commit，会打断 `POST /api/resolve`
    的「一个事务里完成挪课」——中途失败会留下半截数据。这里直写四张表。
    `group_id` 留空：跨天活动由本模块一次建成，不需要前端按 group 聚合。
    """
    from scheduler.db import new_id

    row = conn.execute(
        "SELECT title FROM schedules WHERE id = ? AND org_id = ?", (src_sid, org_id)
    ).fetchone()
    if row is None:
        raise ApiError(404, f"日程不存在：{src_sid}")
    dow = date.fromisoformat(new_iso).isoweekday()
    slots = [cfg.get(dow, p) for p in sorted(periods)]
    if any(s is None for s in slots):
        raise ApiError(400, f"{new_iso} 缺第 {sorted(periods)} 节的作息配置")

    new_sid = new_id("sch")
    conn.execute(
        "INSERT INTO schedules(id, org_id, kind, title, created_by)"
        " VALUES (?,?, 'once', ?, NULL)",
        (new_sid, org_id, row["title"] + "（" + note + "）"),
    )
    conn.execute(
        "INSERT INTO schedule_once(schedule_id, start_at, end_at, group_id)"
        " VALUES (?,?,?, NULL)",
        (
            new_sid,
            f"{new_iso}T{slots[0]['start_time']}",
            f"{new_iso}T{slots[-1]['end_time']}",
        ),
    )
    conn.execute(
        "INSERT INTO schedule_participants(schedule_id, object_id, role)"
        " SELECT ?, object_id, role FROM schedule_participants WHERE schedule_id = ?",
        (new_sid, src_sid),
    )
    conn.execute(
        "INSERT INTO schedule_resources(schedule_id, resource_id)"
        " SELECT ?, resource_id FROM schedule_resources WHERE schedule_id = ?",
        (new_sid, src_sid),
    )
    return new_sid
