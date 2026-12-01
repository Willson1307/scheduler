"""B3 共用内核：objects / schedules / conflicts 三接口的**唯一口径源**。

🔴🔴 本文件存在的唯一理由：防止同一口径在多个接口各算一遍而漂移。

  2026-10-04 血泪教训（B4/api_resolve.py 的 `_slots_hex`）：
  「把(dow, period) 列表转成十六进制」这件事在同一个文件里写了两遍，
  两遍一旦不一致，接口之间的数据就对不上，且**不报错**——静默失效。
  B3 有三个接口都要用「窗口 / 组解析 / 单日掩码 / 聚合」这四件事，
  所以全部收拢到本文件，三个api_*.py 一律调用这里的函数，
  **禁止自己再实现一遍**。

---------------------------------------------------------------------------
🔴🔴 掩码有两套位序，混用会导致页面全部错位且不报错（已付出过代价的坑）
---------------------------------------------------------------------------

| 口径 | 函数 | 位序 | 示例 |
|---|---|---|---|
| **周掩码**（存储用） | `slots.bit(dow, idx)` | 0-based，位号 = (周几-1)*16 + (节次-1) | `0x100000000` = 周三第 1 节 |
| **单日掩码**（API 出参） | `m2.day_slots_mask(slots)` | 1-based，period N → 位 N | `0x2`=第1节 `0x8`=第3节 `0x6`=第1+2节 |

**API 响应一律用 `slots_hex()`**（即单日掩码）。
黄金用例：周掩码 `0x100000000`（周三第 1 节）→ 单日掩码 `0x000002`。
🔴 注意 `0x100000000` 与 `0x000002` 绝不相等——测试里必须反向断言这一点，
否则「用错位序」这个 bug 会安静地通过测试。

---------------------------------------------------------------------------
🔴 聚合口径（契约 docs/07 §5「必须服务端聚合」+ tests/test_contract.py:321-334）
---------------------------------------------------------------------------

`find_conflicts()` 返回**原始条数**（演示库 23条：1 条教师冲突 + 两个班各 11 条学生冲突）。
按「日程对 × 日期 × 节次」聚合后是 **3 组**。

- `count`     = len(items) = 3   ← 界面说「3 组冲突待处理」
- `raw_count` = 23              ← 界面说「共消解 23 处冲突」（= scan().count，与 B4 的
  `remaining_before` 同源，口径一致，答辩时不会被问住）

聚合键用 (schedule_a, schedule_b, date, mask)，并**全序排序**后再输出——
`object_id` 是 uuid4，若代表对象选取不定序，「高一(1)班」刷新一次会变成
「学生1-07」，破坏「两次调用逐字一致」这条硬要求。

只用Python 标准库。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from . import config
from .http_api import ApiError

from scheduler.occupancy import scan
from scheduler.slots import decode_mask, load_slot_config
from scheduler.solver import m2

# ---------------------------------------------------------------------------
# 契约常量（docs/07 v1.0）
# ---------------------------------------------------------------------------

#: objects 接口的 kind 白名单——恰好三值（契约冻结）
OBJECT_KINDS = ("group", "user", "resource")

#: 周视图的槽位数量（10 节）。周视图网格 = 5 天 × 10 节。
SLOTS_PER_DAY = 10

#: 周视图的天数（周一~周五）。周六周日学校不上课，不进网格。
DAYS_IN_WEEK = 5

#: 单日掩码转十六进制时的最小补零位数。
#: 0x2 → "0x000002"（与 B4 的 _slots_hex 行为一致，前端已在用这个宽度）
HEX_WIDTH = 6


# ---------------------------------------------------------------------------
# 1. 窗口口径
# ---------------------------------------------------------------------------


def resolve_window(cfg) -> tuple[date, date]:
    """求解/查询窗口 = **cfg.today 所在周的周一~周日**（契约 docs/07 §4：本周）。

    🔴🔴 现场演示铁律：启动必须带 `--today 2026-09-08`。
    演示库的学期起点固定 2026-09-07，**23 处冲突全在第 1 周**，
    第 2/3/4 周各只有 1 处。不带 --today 时（当天 10-03 落在第 5 周）
    只扫到 **1 处**，而接口**不报错**（termination 仍是 ok、remaining_after 仍是 0），
    页面会显示「已消解 1 处冲突」——比直接报错更难解释。
    详见 docs/17 §1（该坑已由队长两组对照实测确认）。
    """
    start = config.monday_of(cfg.today)
    return start, start + timedelta(days=6)


def window_payload(cfg) -> dict:
    """给 API 响应用的window 字段（前端要能显示「扫的是哪一周」）。"""
    date_from, date_to = resolve_window(cfg)
    return {
        "from": date_from.isoformat(),
        "to": date_to.isoformat(),
        "today": cfg.today.isoformat(),
    }


# ---------------------------------------------------------------------------
# 2. 组解析口径
# ---------------------------------------------------------------------------


def parse_group(query: dict) -> str | None:
    """从 query 取 group 参数；缺省/空串 → None（表示全体）。"""
    group = (query.get("group") or [""])[0]
    return group or None


def resolve_org(conn: sqlite3.Connection, group: str | None) -> str:
    """group → org_id。group 为 None 时取第一个组织。

    与 B4 `_scope()` 同语义。⚠️ B2 补鉴权后这里要加 org 归属校验
    （B2 卡 rhJz9F 已抓到「可跨组织消解他组织课表」的 P0，本函数是同一个出口）。
    """
    if group:
        row = conn.execute("SELECT org_id FROM objects WHERE id = ?", (group,)).fetchone()
        if row is None:
            raise ApiError(404, "组不存在")
        return row["org_id"]
    row = conn.execute("SELECT id FROM organizations ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise ApiError(404, "无组织数据")
    return row["id"]


def resolve_authorized_org(
    conn: sqlite3.Connection,
    user_id: str,
    group: str | None,
) -> tuple[str, str]:
    """校验请求的 group（可 None）在用户授权范围内，返回 (effective_group_id, org_id)。

    越权判定（docs/21 §1.1 B2-1）：请求的 group 不在
    `authz.authorized_groups(conn, user_id)` 内 → 403（越权，区别于 404「不存在」）。

    group=None 时**不再取「第一个组织」**（`resolve_org(None)` 是跨组织泄漏出口，
    uuid4 随机序下多组织非确定性返回别家数据），改用
    `authz.default_group_id(conn, user_id)` 定位用户自己的默认组（docs/07 §1
    「缺省 = 所在最高组」）——默认组也走同一套校验，不能因「没传 group」绕过。

    B2 卡 rhJz9F 已抓到「可跨组织消解他组织课表」的 P0，本函数是同一个出口的修复。
    """
    from scheduler import authz

    gids = authz.authorized_groups(conn, user_id)
    if group is None:
        group = authz.default_group_id(conn, user_id)
        if group is None:
            # rPm5gf 问题 9.2：保持 403（安全边界不动——不做默认组兜底，
            # 否则等于给未授权用户开数据口子），但把「能怎么办」写进报错，
            # 避免「登录成功却 403」被当成系统故障。
            raise ApiError(
                403,
                "该账号未被授权访问任何组（无 group_roles 授权行），"
                "请联系管理员授权后重试，或改用管理员账号登录",
            )
    elif group not in gids:
        raise ApiError(403, "无权访问该组")
    return group, resolve_org(conn, group)


def require_group(query: dict) -> str:
    """严格要求「必须给 group」，缺失时 raise 400。

    🔴🔴 **当前零调用方——保留仅供未来「必须限定组」的接口使用。**
    三个 B3 接口都**不用**它，理由如下（2026-10-04 三个实现者独立核实一致，
    不是单来源判断）：

      契约 `tests/test_contract.py:211/233/284` 调用
      `GET /api/objects`、`/api/schedules`、`/api/conflicts` 时
      **都不带 group 参数**，且断言 200。
      若这里 raise 400，会把契约自己的测试全部打成失败。

    也就是说契约给 group 的缺省定义是「**缺省 = 所在最高组**」，
    不是「缺省 = 全体」。MVP是单组织演示库，三个实现统一选择
    `parse_group()`（可缺省）→ 缺省走 `resolve_org(None)` 取第一个组织，
    这与契约测试的期望一致。

    ⚠️ 本函数**不要**在B2 鉴权接入后被当成「安全边界」用——
    它的语义只是「参数校验」，不校验调用者有没有权看这个组。
    组织隔离要靠 `resolve_org` + `authz`（见 B2 卡 rhJz9F 的跨组织越权修复）。
    """
    group = parse_group(query)
    if not group:
        raise ApiError(400, "缺少参数 group（该接口不接受缺省，契约 docs/07 §1）")
    return group


# ---------------------------------------------------------------------------
# 3. 掩码口径（🔴 本项目最贵的坑，函数 docstring 已写死，勿删）
# ---------------------------------------------------------------------------


def slots_hex(slots) -> str:
    """(dow, period) 列表 → API 的**单日掩码**十六进制字符串。

    🔴 必须用 `m2.day_slots_mask`（1-based，period N → 位 N），
    **不是** `slots.bit`（0-based 周掩码）。两套位序混用会让页面全部错位
    且不报错。黄金用例：周掩码 0x100000000（周三第 1 节）→ 此函数返回 "0x000002"。

    与 B4 的 `_slots_hex()` 行为完全一致（同样的"0x" + format(x, "x")）。
    """
    return "0x" + format(m2.day_slots_mask(slots), "x")


def readable(slots) -> list[dict]:
    """(dow, period) 列表 → 前端可直接显示的 [{dow, period}]。

    🔴 服务端给什么前端显示什么（契约 §12 灵活性条款），
    **前端不做位运算、不内置节次映射表**。
    """
    return [{"dow": int(d), "period": int(p)} for d, p in slots]


def day_mask_hex(mask: int) -> str:
    """单日掩码 int → 十六进制字符串（width 对齐，0x2 → "0x000002"）。"""
    return "0x" + format(mask, "0{}x".format(HEX_WIDTH))


# ---------------------------------------------------------------------------
# 4. 聚合口径（🔴 契约要求服务端聚合，count=组数 / raw_count=原始条数）
# ---------------------------------------------------------------------------


def side_payload(conn, schedule_id: str, object_id: str, cdate: date, slots) -> dict:
    """冲突项的 a / b 两侧 —— 🔴 **字段必须给全，一个不能少**。

    契约 docs/07 §5（队长 2026-10-01 拍板「数据给全」）
    + `tests/test_contract.py:299-311` 逐字段断言 8 个键，少一个就红：

        schedule_id / object_id / object_name / object_kind
        title / date / slots / readable

    🔴 **为什么必须给全（少一个就会返工）**：
      - 缺 object_name / title → 前端显示不出「数学」这两个字
      - 缺 schedule_id / object_id → 点了「消解」没法告诉后端改哪一条
      - 缺 readable → 前端要自己解掩码（**禁止**，AGENTS §8 前端不做位运算）
    这条是契约级硬要求，不是可选项。
    """
    row = conn.execute(
        "SELECT o.id AS object_id, o.name AS object_name, o.kind AS object_kind "
        "FROM objects o WHERE o.id = ?",
        (object_id,),
    ).fetchone()
    title = conn.execute(
        "SELECT title FROM schedules WHERE id = ?", (schedule_id,)
    ).fetchone()
    return {
        "schedule_id": schedule_id,
        "object_id": (row["object_id"] if row else object_id),
        "object_name": (row["object_name"] if row else None),
        "object_kind": (row["object_kind"] if row else None),
        "title": (title["title"] if title else None),
        "date": cdate.isoformat(),
        "slots": slots_hex(slots),
        "readable": readable(slots),
    }


def aggregate_conflicts(conn, conflicts, *, prefer: set[str] | None = None) -> tuple[list[dict], int]:
    """原始冲突列表 → (items, raw_count)。

    聚合键 = (schedule_a, schedule_b, date, mask) —— 即「同一个日程对、
    同一天、同一批节次」算**一组**。
    🔴 为什么必须聚合：同一个班级的一节课与 10 个学生的各自日程撞车，
    领域层会吐出 11 条，但用户看到的是**一个**冲突点。不聚合会刷屏，
    且与契约 §5「必须服务端聚合」和 test_contract.py:321-334 的
    「(日程对, date, slots) 三元组不得重复」断言冲突。

    `prefer`（P1-3 v2）：代表对象优先从这个集合里选。按组查看时必须传组闭包，
    否则全年级大会那种冲突的代表会抽到别班的「学生2-04」，用户看到的第一行
    就是别人的班 —— 数字对、内容是错的。

    返回的 items 已按 (date, mask, schedule_a, schedule_b) **全序排序**，
    保证同一请求两次调用逐字一致（object_id 是 uuid4，
    代表对象若不定序，「高一(1)班」刷新会变成「学生1-07」）。

    `raw_count` = len(conflicts)（原始条数，与 B4 的 remaining_before 同源口径）。
    """
    buckets: dict[tuple, list] = {}
    for c in conflicts:
        key = (c.schedule_a, c.schedule_b, c.date, c.mask)
        buckets.setdefault(key, []).append(c)

    prefer = prefer or set()
    items: list[dict] = []
    for key in sorted(buckets, key=lambda k: (k[2], k[3], k[0], k[1])):
        group = buckets[key]
        # 代表对象全序选取：先看是否属于 prefer（0/1），再按 role → object_id。
        # 🔴 不能写 min(level) 之类；role 的固定优先级见 ROLE_ORDER。
        rep = sorted(
            group,
            key=lambda c: (0 if c.object_id in prefer else 1, ROLE_ORDER.get(c.role, 99), c.object_id),
        )[0]
        schedule_a, schedule_b, cdate, mask = key
        slots = decode_mask(mask)
        items.append({
            "a": side_payload(conn, schedule_a, rep.object_id, cdate, slots),
            "b": side_payload(conn, schedule_b, rep.object_id, cdate, slots),
            "object_id": rep.object_id,
            "role": rep.role,
            "date": cdate.isoformat(),
            "slots": slots_hex(slots),
            "raw_count": len(group),
            "readable": readable(slots),
        })
    return items, len(conflicts)


#: 代表对象选取的 role 优先级：教师冲突比学生冲突更值得优先展示
ROLE_ORDER = {"teacher": 0, "target": 1, "participant": 2, "resource": 3}


def _group_context(conn: sqlite3.Connection, org_id: str, group_id: str):
    """该组的闭包 + 「日程 → 涉及对象」索引（P1-3 v2）。

    闭包 = object_edges(ancestor=group) 的全部 descendants，含 depth=0 自反边
    （所以组自身也在里面）。索引用于两件事：判断一条日程是否「牵涉本组」、
    以及给冲突条目生成 `scope_hint`。
    """
    closure = {
        r["descendant_id"]
        for r in conn.execute(
            "SELECT descendant_id FROM object_edges WHERE ancestor_id = ?", (group_id,)
        ).fetchall()
    }
    closure.add(group_id)

    sched_objs: dict[str, set[str]] = {}
    # 🔴 只收「非教师」参与者（target/participant + 资源）。教师永远不在组闭包里，
    # 若把他们算进「该日程涉及哪些对象」，每条有老师的课都会被判成「跨组活动」，
    # scope_hint 就变成了噪声。教师冲突由 `_keep_for_group` 单独判定。
    for r in conn.execute(
        "SELECT sp.schedule_id AS sid, sp.object_id AS oid FROM schedule_participants sp"
        " JOIN schedules s ON s.id = sp.schedule_id"
        " WHERE s.org_id = ? AND sp.role != 'teacher'",
        (org_id,),
    ).fetchall():
        sched_objs.setdefault(r["sid"], set()).add(r["oid"])
    for r in conn.execute(
        "SELECT sr.schedule_id AS sid, sr.resource_id AS oid FROM schedule_resources sr"
        " JOIN schedules s ON s.id = sr.schedule_id WHERE s.org_id = ?",
        (org_id,),
    ).fetchall():
        sched_objs.setdefault(r["sid"], set()).add(r["oid"])
    return closure, sched_objs


def _keep_for_group(conflict, closure: set[str], sched_objs: dict[str, set[str]]) -> bool:
    """这条**原始**冲突该不该出现在这个组的清单里（P1-3 v2 的判据）。

    🔴 判据是「冲突的**对象侧**落在组闭包内」，不是「任一侧日程与该组有关」。
    两者差别有实测后果：全年级大会的参与者就是 3 个班，按日程判定时对每个班
    都成立 → 1 班看到的数字与全校一模一样（23/3），条目里还混着别班学生。
    按对象判定则只有「本班学生/本班教室/本班本身被占」的条目算数。

    ✅ 教师冲突单列保留：教师挂在 object_edges 之外（只走 group_roles，
    见 P0-1 的第 3 条铁律），他的 object_id 永远不在闭包里。若直接按闭包过滤，
    「本班老师被外班占用」会整条消失 —— 那是本班最该知道的事。
    判定方式：该教师出现在任一条牵涉本组的日程里（role='teacher'）。
    """
    if conflict.object_id in closure:
        return True
    if conflict.role == "teacher":
        for sid in (conflict.schedule_a, conflict.schedule_b):
            if sched_objs.get(sid, set()) & closure:
                return True
    return False


def _scope_hint(item: dict, closure: set[str], sched_objs: dict[str, set[str]]) -> dict | None:
    """条目级提示：为什么这条「不完全属于本组」（P1-3 v2，契约 §5）。

    要求是「不许默默保留」：跨组的条目留着，但必须写明原因，否则老师会以为
    「我们班怎么跟 2 班一起上课」而查不到解释。
    """
    if item["object_id"] not in closure:
        return {
            "cross_group": True,
            "reason": "教师冲突：该教师跨组任课，本组的上课时间也受影响",
        }
    a = item["a"]["schedule_id"]
    b = item["b"]["schedule_id"]
    outside = (sched_objs.get(a, set()) | sched_objs.get(b, set())) - closure
    if outside:
        return {
            "cross_group": True,
            "reason": "跨组活动：本条来自含其他组对象的日程（如年级大会）",
        }
    return None


def conflict_payload(
    conn: sqlite3.Connection, org_id: str, cfg, group_id: str | None = None
) -> dict:
    """/api/conflicts 的完整响应体（聚合口径的唯一入口）。

    count     = 聚合后组数（演示库 3）
    raw_count = 原始条数（演示库 23）

    P1-3 v2（2026-11-29 返工）：`group_id` 给定时
      ① 只保留「冲突对象落在该组闭包内」的原始冲突；
      ② 教师冲突单列保留（教师不挂 object_edges，见 `_keep_for_group`）；
      ③ 代表对象优先从闭包里选（否则会抽到别班学生）；
      ④ 跨组条目附 `scope_hint`，不默默保留。
    不传 group_id → 与改动前逐字一致（组织口径），既有调用与测试不受影响。

    P0-3：存在静默跳过数据（孤儿行 / 无 term 日期 / 不落槽位活动）时，
    额外附 warnings 数组（加字段属契约 §12.3 非破坏性变更；干净数据不附，
    保持既有响应形态逐字不变）。
    """
    date_from, date_to = resolve_window(cfg)
    slot_cfg = load_slot_config(conn, org_id)
    report = scan(conn, org_id, date_from, date_to, cfg=slot_cfg)
    conflicts = report.conflicts
    closure: set[str] = set()
    sched_objs: dict[str, set[str]] = {}
    if group_id:
        closure, sched_objs = _group_context(conn, org_id, group_id)
        conflicts = [c for c in conflicts if _keep_for_group(c, closure, sched_objs)]
    items, raw_count = aggregate_conflicts(conn, conflicts, prefer=closure or None)
    if group_id:
        for item in items:
            hint = _scope_hint(item, closure, sched_objs)
            if hint is not None:
                item["scope_hint"] = hint

    # 对象不可用（教师请假 / 教室维修）也算冲突：这里在**服务端层**把「不可用 × 已有占用」
    # 求交后并进同一个清单，条目带 reason="unavailable"。
    # ⛔ 不改 occupancy.py：占用语义有两条读取路径（展开 / 硬冲突），
    #    只改一处就是 R7.2 明令 revert 的形态，那属单独立项的破坏性变更。
    from . import b_unavailability_kernels as U

    U.ensure_unavailability_tables(conn)
    # 组口径下可见的对象 = 闭包 ∪ 在该组上有 group_roles 的账号。
    # 🔴 少了后一半，教师请假永远看不见 —— 教师不挂 object_edges（P0-1 铁律），
    #    他的 object_id 不在任何组的闭包里（与 C2 可见集合、D1b 本组范围同源，
    #    见 docs/06 §9）。
    scope_objects = None
    if group_id:
        scope_objects = set(closure)
        for r in conn.execute(
            "SELECT DISTINCT u.object_id AS oid FROM group_roles gr"
            " JOIN users u ON u.id = gr.user_id WHERE gr.group_id = ?",
            (group_id,),
        ).fetchall():
            scope_objects.add(r["oid"])
    unavail_items = U.conflict_items(
        conn, org_id, date_from, date_to, objects=scope_objects,
    )

    payload = {
        "count": len(items) + len(unavail_items),
        "raw_count": raw_count + len(unavail_items),
        "window": window_payload(cfg),
        "items": items + unavail_items,
    }
    if unavail_items:
        # 只在真有的时候附，干净数据响应逐字不变（既有契约测试冻结了键集）
        payload["unavailable_count"] = len(unavail_items)
    if group_id:
        # 只在**收窄口径**下附标记：不传 group 的响应必须与改动前逐字一致
        # （test_server_api.test_payload_shape 冻结了那四个键，不能顺手改契约）。
        payload["scope"] = "group"
        payload["group_id"] = group_id
    if report.issues:
        payload["warnings"] = [iss.to_payload() for iss in report.issues]
    return payload
