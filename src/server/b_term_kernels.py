"""学期 / 作息 / 日历（放假与调休）内核（纯函数，不注册路由）。

为什么需要这一层（卡 P1-1）：
  换一所学校 = 换学期起止、换作息时间表、标放假与调休。这三件事原来**只能改代码**
  （`scheduler.occupancy.create_term` 是领域函数，没有 HTTP 入口），
  于是「产品」实际上只能跑我们自己的示例数据。把写入口补上，才谈得上交付。

三条红线（都来自已发生过的静默失效）：
  1. 🔴 **不直接调 `occupancy.create_term`**：它是 `INSERT OR REPLACE`，
     同名再建会**静默覆盖**整个学期（含 id 引起的引用错位），且不报错。
     这里改成「先查后插」：同名 → 409，区间重叠 → 409，让冲突显式可见。
  2. 🔴 **调休必须写 `schedule_exceptions(scope='day', mode='as_of')`**，
     不是 `calendar_exceptions(kind='makeup')`——后者在代码里**已无任何效果**
     （只认 holiday，见 occupancy.py:551-553）。写错地方的表现是「设了调休、
     课表没变、也不报错」。
  3. 🔴 **同日「放假」与「调休」互斥**：同时存在时 `load_exceptions` 会抛矛盾
     （occupancy.py:592-597），但那是在**请求之外**炸；这里在写入时就 409。

只用 Python 标准库。
"""

from __future__ import annotations

import sqlite3
from datetime import date

from .http_api import ApiError

from scheduler.db import new_id
from scheduler.occupancy import ensure_schedule_exceptions
from scheduler.slots import MAX_PERIODS_PER_DAY

#: 学期名单个名称长度上限（防御性）
MAX_NAME_LEN = 64

#: 日历查询区间上限（天）：一个月足够排，防止一次拉整学年把响应撑爆
MAX_SPAN_DAYS = 400

_CALENDAR_KINDS = ("holiday", "makeup")


# ---------------------------------------------------------------------------
# 校验辅助
# ---------------------------------------------------------------------------


def parse_iso(value, label: str) -> str:
    """严格 YYYY-MM-DD（不接受 20260907 这类无连字符写法）。

    统一用字符串比较日期：ISO 日期字典序 = 时间序，SQL 里可以直接比大小。
    """
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"缺少{label}（YYYY-MM-DD）")
    text = value.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ApiError(400, f"{label} {text!r} 不是合法日期（要 YYYY-MM-DD）")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ApiError(400, f"{label} {text!r} 不是合法日期（要 YYYY-MM-DD）") from exc
    return text


def _parse_hhmm(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"缺少{label}（HH:MM）")
    text = value.strip()
    parts = text.split(":")
    if len(parts) != 2 or not all(p.isdigit() and len(p) == 2 for p in parts):
        raise ApiError(400, f"{label} {text!r} 不是合法时间（要 HH:MM，如 08:00）")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ApiError(400, f"{label} {text!r} 超出范围（00:00–23:59）")
    return f"{hh:02d}:{mm:02d}"


def _parse_int(value, label: str, low: int, high: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, f"{label} 必须是 {low}–{high} 的整数") from exc
    if not low <= num <= high:
        raise ApiError(400, f"{label} 必须在 {low}–{high} 之间，收到 {num}")
    return num


def _org_root_guard(conn: sqlite3.Connection, org_id: str) -> None:
    row = conn.execute("SELECT 1 FROM organizations WHERE id = ?", (org_id,)).fetchone()
    if row is None:
        raise ApiError(404, "组织不存在")


# ---------------------------------------------------------------------------
# 学期
# ---------------------------------------------------------------------------


def list_terms(conn: sqlite3.Connection, org_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, start_date, end_date, week1_parity FROM terms"
        " WHERE org_id = ? ORDER BY start_date, id",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def create_term_row(
    conn: sqlite3.Connection,
    org_id: str,
    name,
    start_date,
    end_date,
    week1_parity=1,
) -> dict:
    """新建学期。同名 / 区间重叠 → 409（绝不覆盖）。

    为什么不用 `occupancy.create_term`：它的 id 由「org 尾段 + 中文名」拼成，
    写入是 `INSERT OR REPLACE` —— 同名再建会把整个学期覆盖掉，而且**不报错**。
    换学校时最可能的操作恰恰是「同名学期改日期」，覆盖等于把旧数据悄悄挪走。
    """
    _org_root_guard(conn, org_id)
    text = (name or "").strip() if isinstance(name, str) else ""
    if not text:
        raise ApiError(400, "缺少学期名称")
    if len(text) > MAX_NAME_LEN:
        raise ApiError(400, f"学期名称超过 {MAX_NAME_LEN} 字")

    start = parse_iso(start_date, "起始日期")
    end = parse_iso(end_date, "结束日期")
    if end < start:
        raise ApiError(400, f"结束日期 {end} 早于起始日期 {start}")

    parity = _parse_int(week1_parity, "第 1 周单双周（1=单周 2=双周）", 1, 2)

    dup = conn.execute(
        "SELECT id FROM terms WHERE org_id = ? AND name = ?", (org_id, text)
    ).fetchone()
    if dup is not None:
        raise ApiError(
            409,
            f"本学期名称「{text}」已存在。改日期请先删除或换个名称——"
            "直接覆盖会让已排的课悄悄挂到错误的学期上",
        )

    overlap = conn.execute(
        "SELECT name, start_date, end_date FROM terms"
        " WHERE org_id = ? AND NOT (end_date < ? OR start_date > ?)"
        " ORDER BY start_date",
        (org_id, start, end),
    ).fetchall()
    if overlap:
        detail = "、".join(f"「{r['name']}」({r['start_date']}~{r['end_date']})" for r in overlap)
        raise ApiError(409, f"与已有学期时间重叠：{detail}。同一时间只能有一个学期在生效")

    term_id = "term_" + org_id.split("_")[-1] + "_" + text
    exists_id = conn.execute("SELECT 1 FROM terms WHERE id = ?", (term_id,)).fetchone()
    if exists_id is not None:
        raise ApiError(409, f"学期标识 {term_id} 已被占用，请换一个名称")
    conn.execute(
        "INSERT INTO terms(id, org_id, name, start_date, end_date, week1_parity)"
        " VALUES (?,?,?,?,?,?)",
        (term_id, org_id, text, start, end, parity),
    )
    conn.commit()
    return {
        "id": term_id,
        "name": text,
        "start_date": start,
        "end_date": end,
        "week1_parity": parity,
    }


# ---------------------------------------------------------------------------
# 作息（period_slots）
# ---------------------------------------------------------------------------


def list_period_slots(conn: sqlite3.Connection, org_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT day_of_week, idx, name, start_time, end_time, enabled FROM period_slots"
        " WHERE org_id = ? ORDER BY day_of_week, idx",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def upsert_period_slots(conn: sqlite3.Connection, org_id: str, items) -> dict:
    """改作息：按 (周几, 第几节) upsert 时间与开关。

    为什么返回「受影响日程数」：节次时间是**周掩码的解释依据**，改完之后
    已排的课含义会跟着变（例如第 5 节从 13:00 挪到 14:00）。这里不自动重排，
    但必须让操作者看见影响面，否则「改完没感觉，事后全错」。
    """
    _org_root_guard(conn, org_id)
    if not isinstance(items, list) or not items:
        raise ApiError(400, "缺少 slots（要改哪些节次，至少一条）")

    parsed: list[dict] = []
    for i, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            raise ApiError(400, f"slots 第 {i} 条不是对象")
        dow = _parse_int(raw.get("day_of_week"), f"第 {i} 条的 day_of_week（1=周一…7=周日）", 1, 7)
        idx = _parse_int(raw.get("idx"), f"第 {i} 条的 idx（第几节）", 1, MAX_PERIODS_PER_DAY)
        start = _parse_hhmm(raw.get("start_time"), f"第 {i} 条的 start_time")
        end = _parse_hhmm(raw.get("end_time"), f"第 {i} 条的 end_time")
        if end <= start:
            raise ApiError(400, f"第 {i} 条：结束时间 {end} 必须晚于开始时间 {start}")
        name = raw.get("name")
        if name is not None and not isinstance(name, str):
            raise ApiError(400, f"第 {i} 条的 name 必须是字符串")
        enabled = 1
        if "enabled" in raw and raw["enabled"] is not None:
            enabled = 1 if raw["enabled"] in (1, True, "1", "true", "True") else 0
        parsed.append(
            {
                "day_of_week": dow,
                "idx": idx,
                "name": (name or "").strip()[:MAX_NAME_LEN] or None,
                "start_time": start,
                "end_time": end,
                "enabled": enabled,
            }
        )

    for p in parsed:
        conn.execute(
            "INSERT INTO period_slots"
            " (id, org_id, day_of_week, idx, name, start_time, end_time, enabled)"
            " VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT (org_id, day_of_week, idx) DO UPDATE SET"
            "  name=excluded.name, start_time=excluded.start_time,"
            "  end_time=excluded.end_time, enabled=excluded.enabled",
            (
                new_id("psl"),
                org_id,
                p["day_of_week"],
                p["idx"],
                p["name"],
                p["start_time"],
                p["end_time"],
                p["enabled"],
            ),
        )
    conn.commit()

    affected = conn.execute(
        "SELECT COUNT(*) AS c FROM schedules s"
        " JOIN schedule_periodic p ON p.schedule_id = s.id WHERE s.org_id = ?",
        (org_id,),
    ).fetchone()["c"]
    return {
        "updated": len(parsed),
        "affected_schedules": affected,
        "hint": "节次时间是周掩码的解释依据：已排的课会按新时间显示，请复核本周视图",
    }


# ---------------------------------------------------------------------------
# 日历（放假 / 调休）
# ---------------------------------------------------------------------------


def _holiday_row(conn: sqlite3.Connection, org_id: str, iso: str):
    return conn.execute(
        "SELECT id, note FROM calendar_exceptions"
        " WHERE org_id = ? AND date = ? AND kind = 'holiday'",
        (org_id, iso),
    ).fetchone()


def _as_of_row(conn: sqlite3.Connection, org_id: str, iso: str):
    return conn.execute(
        "SELECT id, as_of_dow, note FROM schedule_exceptions"
        " WHERE org_id = ? AND scope = 'day' AND mode = 'as_of' AND date = ?"
        " ORDER BY id LIMIT 1",
        (org_id, iso),
    ).fetchone()


def list_calendar_days(conn: sqlite3.Connection, org_id: str, date_from, date_to) -> list[dict]:
    start = parse_iso(date_from, "起始日期")
    end = parse_iso(date_to, "结束日期")
    if end < start:
        raise ApiError(400, f"结束日期 {end} 早于起始日期 {start}")
    if (date.fromisoformat(end) - date.fromisoformat(start)).days > MAX_SPAN_DAYS:
        raise ApiError(400, f"查询区间超过 {MAX_SPAN_DAYS} 天，请分段查询")

    days: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT date, note FROM calendar_exceptions"
        " WHERE org_id = ? AND kind = 'holiday' AND date BETWEEN ? AND ?",
        (org_id, start, end),
    ).fetchall():
        days[r["date"]] = {"date": r["date"], "kind": "holiday", "as_of_dow": None, "note": r["note"]}
    for r in conn.execute(
        "SELECT date, as_of_dow, note FROM schedule_exceptions"
        " WHERE org_id = ? AND scope = 'day' AND mode = 'as_of' AND date BETWEEN ? AND ?"
        " ORDER BY date, id",
        (org_id, start, end),
    ).fetchall():
        days[r["date"]] = {
            "date": r["date"],
            "kind": "makeup",
            "as_of_dow": r["as_of_dow"],
            "note": r["note"],
        }
    return [days[k] for k in sorted(days)]


def set_calendar_day(conn: sqlite3.Connection, org_id: str, payload) -> dict:
    """标一天：`holiday`（放假）或 `makeup`（调休，按周几上课）。"""
    _org_root_guard(conn, org_id)
    if not isinstance(payload, dict):
        raise ApiError(400, "缺少请求体对象")
    iso = parse_iso(payload.get("date"), "日期")
    kind = payload.get("kind")
    if kind not in _CALENDAR_KINDS:
        raise ApiError(
            400,
            f"kind 必须是 holiday（放假）或 makeup（调休），收到 {kind!r}"
            "（kind='makeup' 在 calendar_exceptions 里已无效果，本接口把它翻译成"
            " schedule_exceptions 的 as_of 例外）",
        )
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        raise ApiError(400, "note 必须是字符串")
    note = (note or "").strip()[:200] or None

    ensure_schedule_exceptions(conn)
    ensure_calendar_exceptions(conn)

    if kind == "holiday":
        if _as_of_row(conn, org_id, iso) is not None:
            raise ApiError(
                409,
                f"{iso} 已设为调休（按周几上课）。同一天既放假又调休会互相矛盾，"
                "请先删除该日设置",
            )
        conn.execute(
            "INSERT INTO calendar_exceptions(id, org_id, date, kind, note)"
            " VALUES (?,?,?,'holiday',?)"
            " ON CONFLICT (org_id, date) DO UPDATE SET kind='holiday', note=excluded.note",
            (new_id("cal"), org_id, iso, note),
        )
        conn.commit()
        return {"date": iso, "kind": "holiday", "as_of_dow": None, "note": note}

    # 调休：先删同日 as_of（否则 load_exceptions 会因「同日多条 dow 矛盾」抛错），
    # 再插一条。删了再插是幂等的：重复提交同一天不会堆出多条。
    if _holiday_row(conn, org_id, iso) is not None:
        raise ApiError(409, f"{iso} 已设为放假。同一天既放假又调休会互相矛盾，请先删除该日设置")
    as_of_dow = _parse_int(
        payload.get("as_of_dow"), "调休按周几上课（1=周一…7=周日）", 1, 7
    )
    conn.execute(
        "DELETE FROM schedule_exceptions"
        " WHERE org_id = ? AND scope = 'day' AND mode = 'as_of' AND date = ?",
        (org_id, iso),
    )
    conn.execute(
        "INSERT INTO schedule_exceptions"
        " (id, org_id, scope, target_id, date, mode, as_of_dow, new_mask, set_id, note)"
        " VALUES (?,?,'day',NULL,?,'as_of',?,NULL,NULL,?)",
        (new_id("exc"), org_id, iso, as_of_dow, note),
    )
    conn.commit()
    return {"date": iso, "kind": "makeup", "as_of_dow": as_of_dow, "note": note}


def clear_calendar_day(conn: sqlite3.Connection, org_id: str, iso_value) -> dict:
    """撤掉某天的全部设置（放假 + 调休都删）。"""
    _org_root_guard(conn, org_id)
    iso = parse_iso(iso_value, "日期")
    ensure_schedule_exceptions(conn)
    ensure_calendar_exceptions(conn)
    holiday = conn.execute(
        "DELETE FROM calendar_exceptions WHERE org_id = ? AND date = ?", (org_id, iso)
    ).rowcount
    as_of = conn.execute(
        "DELETE FROM schedule_exceptions"
        " WHERE org_id = ? AND scope = 'day' AND date = ?",
        (org_id, iso),
    ).rowcount
    conn.commit()
    return {"date": iso, "deleted": holiday + as_of}


def ensure_calendar_exceptions(conn: sqlite3.Connection) -> None:
    """确保 calendar_exceptions 存在（幂等）。

    🔴 与 schema.sql 的 DDL 是**同一张表**：这里只在旧库缺表时补，绝不改列。
    年久的库（试用库）有可能是在这张表存在之前建的，缺表时写日历会 500，
    所以入口处兜一层。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS calendar_exceptions ("
        "  id     TEXT PRIMARY KEY,"
        "  org_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,"
        "  date   TEXT NOT NULL,"
        "  kind   TEXT NOT NULL CHECK (kind IN ('holiday', 'makeup')),"
        "  note   TEXT,"
        "  UNIQUE (org_id, date)"
        ")"
    )
    conn.commit()
