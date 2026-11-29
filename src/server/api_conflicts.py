"""B3（S6）：GET /api/conflicts 冲突列表接口。

契约：docs/07 v1.0 §5；限频口径见 docs/07 §6。

用途与设计意图（答辩口径）：
  1. 本文件**只做三件事**：限频、解析 group、给内核的聚合结果补齐展示字段。
     窗口解析 / 扫描 / 掩码换算 / 聚合排序**全部在 b3_kernels.py**，
     本文件一行都不重复实现——
     同一口径在两个文件里写两遍，一旦漂移就静默失效（本项目已付出过代价）。
  2. 🔴🔴 `count` 与 `raw_count` 是**两个不同的数**，混淆会被前端和评委同时问住：
       count     = 聚合后的**冲突组数**，演示库 = 3（界面：「3 组冲突待处理」）
       raw_count = 领域层吐出的**原始条数**，演示库 = 23（界面：「共消解 23 处冲突」）
     两者关系：23 = 1 条教师冲突 + 两个班各 11 条学生冲突。
     一节课撞上 10 个学生的各自日程，领域层 `find_conflicts()` 会吐 11 条，
     但用户看到的是**一个**冲突点；不聚合会刷屏，且违反契约 §5「必须服务端聚合」。
     `raw_count` 与 B4 `api_resolve` POST 的 `remaining_before` **同源**
     （都是 `scan().count`），两个接口的数字对得上，不会被问「为什么这里 23 那里 3」。
  3. 补齐展示字段的依据是契约 §5「数据给全」+ test_contract.py:306-310
     （断言 a / b 两侧都必须有 schedule_id/object_id/object_name/object_kind/
     title/date/slots/readable 八个字段）。
     缺 object_name/title 前端显示不出「数学」；缺 schedule_id 点「消解」没法回传。

签名约定（写死，不得改）：
    handle(method, path, query, body, headers, context=None)

只用 Python 标准库。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import date

from . import auth
from . import b3_kernels as K
from . import config
from .http_api import ApiError

# ---------------------------------------------------------------------------
# 限频（只读接口，比 /api/resolve 宽松）
# ---------------------------------------------------------------------------

#: 每 token 每分钟 30 次。
#: 🔴 为何比 B4 消解接口（10 次/分）宽松：消解会**改写数据库**，
#: 重复触发有真实副作用，必须狠限；本接口是纯只读查询，
#: 现场演示时评委往往要求「刷新看看还有没有」，
#: 限太紧会让人以为接口不稳定。只读接口挡住的是「循环压测」，不是误触。
RATE_LIMIT = 30
RATE_WINDOW_SECONDS = 60

_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = {}


def _client_token(headers: dict) -> str:
    """从 Authorization 头取 token；缺省归入匿名桶（B4 未登录）。

    与 B4 同语义（B2 鉴权中间件接入前，演示一律走匿名桶）。
    """
    auth = headers.get("authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return "anonymous"


def _rate_limited(token: str) -> bool:
    """滑动窗口限频：最近 60 秒内已满 RATE_LIMIT 次 → True（应返回 429）。

    🔴 为什么在本文件自己实现一份而**不** `from . import api_resolve`：
    B3（本文件）与 B4（api_resolve）是**两人并行开发的两个独立交付物**。
    跨模块 import 会形成 B3 → B4 的编译期依赖：对方改动限频语义或常量名，
    本文件在队长验收时才会暴毙；而且五个接口各写一遍滑动窗口又是本项目
    反复踩过的「同一口径写多遍」的老毛病。
    所以**限频刻意不收拢到 b3_kernels**（它的定位是「业务口径」，
    限频是传输层关注点），而是每接口自带一份**参数不同、意图相同**的
    简单实现——重复的只有 15 行机械代码，重复的业务口径则零容忍。
    """
    now = time.time()
    with _rate_lock:
        bucket = _rate_buckets.setdefault(token, deque())
        while bucket and now - bucket[0] >= RATE_WINDOW_SECONDS:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT:
            return True
        bucket.append(now)
        return False


# ---------------------------------------------------------------------------
# 展示字段补齐
# ---------------------------------------------------------------------------


def _load_objects(conn, object_ids: set[str]) -> dict[str, dict]:
    """一次 IN 查询取回 object_id → {id, name, kind}。

    🔴 为什么批量而不是每个冲突查一次：items 与冲突条目数同阶（演示库 3 组，
    但一个组织可能有数百组），逐条查就是 N+1 次 SQL。
    """
    result: dict[str, dict] = {}
    if not object_ids:
        return result
    ids = sorted(object_ids)  # 排序只为让 SQL 文本稳定，便于排查
    for i in range(0, len(ids), 400):  # 400 远低于 SQLite 变量上限(999)
        chunk = ids[i : i + 400]
        placeholders = ",".join("?" * len(chunk))
        for row in conn.execute(
            f"SELECT id, name, kind FROM objects WHERE id IN ({placeholders})", chunk
        ).fetchall():
            result[row["id"]] = {"id": row["id"], "name": row["name"], "kind": row["kind"]}
    return result


def _load_titles(conn, schedule_ids: set[str]) -> dict[str, str]:
    """一次 IN 查询取回 schedule_id → title（前端要显示「数学」两个字）。"""
    result: dict[str, str] = {}
    if not schedule_ids:
        return result
    ids = sorted(schedule_ids)
    for i in range(0, len(ids), 400):
        chunk = ids[i : i + 400]
        placeholders = ",".join("?" * len(chunk))
        for row in conn.execute(
            f"SELECT id, title FROM schedules WHERE id IN ({placeholders})", chunk
        ).fetchall():
            result[row["id"]] = row["title"]
    return result


def _side(schedule_id: str, title: str, obj: dict, item: dict, role: str | None) -> dict:
    """构造冲突一侧的结构（契约 §5：a / b 结构相同、字段一律齐全）。

    🔴 为什么 a / b 两侧的 object_* 是同一组值：
    `find_conflicts()` 按 (object_id, date) 分桶——两条日程之所以撞车，
    正是因为它们争用**同一个对象**（同一节课的学生/教师/教室），
    所以「冲突点的对象」天然是共享的，不存在「a 的对象 / b 的对象」之分。

    🔴 date / slots / readable 是**冲突点本身**的属性（同一时刻、同一批节次），
    两侧共享同一份值——直接复用，不各自再解码一遍掩码。
    """
    s = {
        "schedule_id": schedule_id,
        # 🔴 对象行可能被手工删过（演示库不会，但线上可能有），
        #    此时宁可给空串也不给 None——前端拿 null 去拼字符串会显示成
        #    字面量 "null"，而契约 §12 要求「前端宽容降级」，空串天然可降级。
        "object_id": obj.get("id") or "",
        "object_name": obj.get("name") or "",
        "object_kind": obj.get("kind") or "",
        "title": title or "",
        "date": item["date"],
        "slots": item["slots"],
        "readable": item["readable"],
    }
    if role is not None:
        # role 说明「这个对象在该日程里是什么身份」（target/teacher/participant/
        # resource）。内核只给 a 侧 representative 的 role，b 侧不重复给——
        # 前端只用它决定冲突卡片的图标，不是必填字段。
        s["role"] = role
    return s


def _enrich(conn, payload: dict) -> dict:
    """给内核已算好的 items 补齐 a / b 两侧的展示字段（契约 §5「数据给全」）。

    🔴 本函数**不改动**内核已经确定的任何值：date / slots / raw_count /
    object_id / 排序全部原样保留，只**新增**字段
    （契约 §12.3：加字段属非破坏性变更）。
    """
    items = payload.get("items") or []
    if not items:
        return payload  # 空结果如实返回 count:0/raw_count:0/items:[]，不额外查库

    object_ids = {it["object_id"] for it in items}
    schedule_ids = {it["a"]["schedule_id"] for it in items} | {
        it["b"]["schedule_id"] for it in items
    }
    objects = _load_objects(conn, object_ids)
    titles = _load_titles(conn, schedule_ids)

    for it in items:
        obj = objects.get(it["object_id"]) or {}
        it["a"] = _side(
            it["a"]["schedule_id"],
            titles.get(it["a"]["schedule_id"], ""),
            obj,
            it,
            it["a"].get("role"),
        )
        it["b"] = _side(it["b"]["schedule_id"], titles.get(it["b"]["schedule_id"], ""), obj, it, None)
    return payload


# ---------------------------------------------------------------------------
# 一次性活动窗口哨兵（2026-10-27，治「活动过期 → 冲突归零且不报错」）
# ---------------------------------------------------------------------------

#: 一次性活动与扫描窗口相差超过这么多天才告警。
#: 为什么是 7：resolve_window 的窗口 = today 所在周的周一~周日，窗口内任何日期
#: 与 today 的距离都 ≤ 6 天；7 天是「还落在本周窗口内」的宽松上界，超过它
#: 活动必然扫不到。与 tests/test_trial_activity_window.py 的 MAX_WINDOW_DAYS 同口径。
ACTIVITY_GAP_WARN_DAYS = 7


def activity_window_advisory(conn, org_id: str, window: dict) -> dict:
    """一次性活动的日期落点 vs 本次扫描窗口 —— 不重叠就明确告警。

    🔴 为什么需要它（静默失效第 21 处形态，2026-10-26 实测）：
    同一份试用库，`--today 2026-10-14` → raw_count=30；`--today 2026-11-11`
    （教师试用日）→ raw_count=3。接口 **200、页面正常、没有任何报错**，
    老师打开看到的就是一个「没什么可消解」的空场景 —— 主场景整体消失。
    同类事故在演示库上同样成立：demo.db 裸起（不带 `--demo`）在 2026-11-16
    只扫到 1 处冲突（`--demo` 才有 23 处）。

    根因不是扫描算错，而是**一次性活动的日期被钉在过去的某一周**，
    而窗口跟着 today 走。所以判据只能是「活动日期区间 与 窗口区间 是否重叠」，
    跟冲突算法无关，这也是它必须放在接口层而不是内核层的原因
    （内核只负责在给定窗口内如实扫描，窗口外没有数据不是内核的错）。

    返回（**只新增字段，不动内核已定的任何值**，契约 §12.3）：
        {"has_once": bool, "count": int, "earliest": "YYYY-MM-DD"|None,
         "latest": ..., "gap_days": int|None, "advisory": str|None}

    `advisory` 非空 = 需要人看一眼；空 = 一切正常。**不抛异常**：
    数据缺失时如实降级（与 warnings 的态度一致），不能一条脏数据打死接口。
    """
    row = conn.execute(
        "SELECT MIN(o.start_at) AS lo, MAX(o.start_at) AS hi, COUNT(*) AS n"
        " FROM schedule_once o JOIN schedules s ON s.id = o.schedule_id"
        " WHERE s.org_id = ?",
        (org_id,),
    ).fetchone()

    count = int(row["n"] or 0) if row else 0
    if count == 0:
        return {
            "has_once": False,
            "count": 0,
            "earliest": None,
            "latest": None,
            "gap_days": None,
            "advisory": (
                "本组织没有任何一次性活动 —— 「活动撞课表」场景不存在，"
                "页面只会显示周期性冲突。演示/试用库请确认活动已被写入"
                "（build_trial_org.py / seeds.py）。"
            ),
        }

    lo = date.fromisoformat(row["lo"][:10])
    hi = date.fromisoformat(row["hi"][:10])
    w_from = date.fromisoformat(window["from"])
    w_to = date.fromisoformat(window["to"])

    if hi < w_from:  # 活动全在窗口左侧（最常见：活动已过期）
        gap = (w_from - hi).days
        where = "早于"
    elif lo > w_to:  # 活动全在窗口右侧（学期起点锚到未来）
        gap = (lo - w_to).days
        where = "晚于"
    else:  # 至少有一天重叠 —— 活动在窗口内，扫描得到
        gap = 0
        where = ""

    advisory = None
    if gap > ACTIVITY_GAP_WARN_DAYS:
        advisory = (
            f"一次性活动 {lo.isoformat()} ~ {hi.isoformat()} 全部{where}扫描窗口 "
            f"{w_from.isoformat()} ~ {w_to.isoformat()}（相差 {gap} 天）—— "
            f"「活动撞课表」场景不可见，页面只剩周期性冲突，且接口不会报错。"
            f"核对两处：① 学期起点是否锚到本期（build_trial_org.py --term-start）；"
            f"② 启动日期是否落在活动所在周（run_server.py --today / --demo）。"
        )

    return {
        "has_once": True,
        "count": count,
        "earliest": lo.isoformat(),
        "latest": hi.isoformat(),
        "gap_days": gap,
        "advisory": advisory,
    }


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------


@auth.require_auth
def list_conflicts(method, path, query, body, headers, context=None):
    """GET /api/conflicts?group=<id>（docs/07 §5）。

    成功 200：
        {"count": 3, "raw_count": 23,
         "window": {"from": "...", "to": "...", "today": "..."},
         "items": [...]}

    无冲突时返回 count=0 / raw_count=0 / items=[]，**不报错**
    （「没有冲突」是正常业务状态，不是异常）。

    错误码：401 未登录（@require_auth）/ 403 越权 group（K.resolve_authorized_org）
    / 429 限频超限 / 404 组或组织不存在。
    """
    if _rate_limited(_client_token(headers)):
        raise ApiError(429, "请求过于频繁，请稍后再试")

    # 🔴 group 用**宽松**口径（K.parse_group）而非 K.require_group：
    #    契约 §5 表格把 group 标为「可选」，且 test_contract.py:284 就是
    #    `GET /api/conflicts`（**不带 group**）——用 require_group 会直接 400。
    #    缺省时经 K.resolve_authorized_org 用 authz.default_group_id 定位
    #    用户自己的组（不再取第一个组织，杜绝跨组织泄漏）。
    user_id = context["user_id"]
    group = K.parse_group(query)
    cfg = config.get_current_config()

    conn = config.open_db()
    try:
        # 越权校验 + group → org_id（越权 403，组不存在 404）
        _group, org_id = K.resolve_authorized_org(conn, user_id, group)
        # P1-3 v2：传「用户显式给的 group」（不是 resolve 之后的默认组）——
        # 不带 group 的调用（契约 §5 标为可选，test_contract 就是这么打的）
        # 保持原来的**组织口径**逐字不变；带了才收窄到本组。
        payload = K.conflict_payload(conn, org_id, cfg, group_id=group)
        # 活动窗口哨兵：只加字段，不改内核已定的 count/raw_count/window/items
        payload["activity_window"] = activity_window_advisory(conn, org_id, payload["window"])
        return _enrich(conn, payload)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 🔴 已知风险：静默跳过（P0-3 起大部分已「可见化」，此处保留边界说明）
#
# P0-3 之后，`scan()` 链路里的三处静默跳过会以 ExpansionIssue 计数并
# 经 conflict_payload 的 warnings 数组透出（干净数据不附该字段）：
#   1. once_no_slot：活动时段不落在任何启用槽位（午休开会/周末活动）
#      → 活动当天不可见，现在会出现在 warnings 里。
#   2. periodic_no_term：窗口日期落在 terms 区间外时周期日程不展开
#      → 现在会出现在 warnings 里。
#   3. orphan_schedule：schedules 有主表行但缺扩展行 → INNER JOIN 视图
#      不含它 → 现在会出现在 warnings 里。
#
# 仍属设计内、不报警的（业务规则而非数据缺陷）：
#   - 节次配置里 enabled=0 的节不参与掩码运算（午休不上课，设计意图）；
#   - 单双周不匹配的日期不展开（设计意图）；
#   - 周末无启用槽位的周期日程不展开（设计意图）；
#   - calendar_exceptions 的 holiday / as_of 改变当日展开结果（正确行为）。
#
# 答辩口径：被问到时答「数据缺陷导致的不可见会以 warnings 明确列出，
# 规则性的不展开是槽位/学期/调休三层业务规则的结果，接口层不参与判断」。
#
#   另需注意（b3_kernels.resolve_window 的 docstring 已写死）：
#   启动**必须**带 `--today 2026-09-08`（演示库学期起点 2026-09-07，
#   23 处冲突全在第 1 周）。不带该参数时 today 落到第 5 周，
#   只扫到 1 处，而接口**不报错**、窗口字段仍会如实显示 from/to ——
#   届现场以「window.from 不是 09-07」作为第一个排查点。
#   （已实测：today=2026-10-13 → count=1/raw_count=1；today 落学期外
#     2027-06-01 → count=0/raw_count=0。两者都不报错。）
# ---------------------------------------------------------------------------


ROUTES = {
    ("GET", "/api/conflicts"): list_conflicts,
}
