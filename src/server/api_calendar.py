"""日历（放假 / 调休）：GET / POST / DELETE /api/calendar/days（卡 P1-1）。

契约（docs/07 §17）：
    GET    /api/calendar/days?group=<gid>&from=YYYY-MM-DD&to=YYYY-MM-DD
           → 200 {"ok":true,"days":[{date,kind,as_of_dow,note}]}，kind ∈ holiday|makeup
    POST   /api/calendar/days   body: {"date":"2026-10-01","kind":"holiday","note":"国庆"}
                                   {"date":"2026-10-11","kind":"makeup","as_of_dow":1}
           → 200 {"ok":true,"day":{...}}
    DELETE /api/calendar/days?group=<gid>&date=YYYY-MM-DD
           → 200 {"ok":true,"date":"...","deleted":N}

🔴 为什么 POST 一个接口同时管「放假」与「调休」：它们是同一件事的两面
（这一天到底上不上课、按哪天的课表上），分两个接口就会出现「都设了」的状态，
而 `load_exceptions` 遇到矛盾会直接抛错（occupancy.py:592-597）——那是请求之外炸。

签名约定（写死）：handle(method, path, query, body, headers, context=None）。
只用 Python 标准库。
"""

from __future__ import annotations

from . import auth
from . import b3_kernels as K
from . import b_import_common as IC
from . import b_term_kernels as T
from . import config
from .http_api import ApiError, json_body


def _one(query: dict, key: str) -> str:
    return (query.get(key) or [""])[0].strip()


@auth.require_auth
def list_days(method, path, query, body, headers, context=None):
    """GET /api/calendar/days —— 某区间内的放假/调休（读走组授权）。"""
    date_from = _one(query, "from")
    date_to = _one(query, "to")
    if not date_from or not date_to:
        raise ApiError(400, "缺少 from / to（YYYY-MM-DD）")
    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(conn, context["user_id"], K.parse_group(query))
        return {"ok": True, "days": T.list_calendar_days(conn, org_id, date_from, date_to)}
    finally:
        conn.close()


@auth.require_auth
def set_day(method, path, query, body, headers, context=None):
    """POST /api/calendar/days —— 标放假或调休（own 档）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        effective_group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "设置放假/调休")
        return {"ok": True, "day": T.set_calendar_day(conn, org_id, data)}
    finally:
        conn.close()


@auth.require_auth
def clear_day(method, path, query, body, headers, context=None):
    """DELETE /api/calendar/days?date= —— 撤掉该日设置（own 档）。"""
    date_value = _one(query, "date")
    conn = config.open_db()
    try:
        effective_group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "撤销放假/调休")
        return {"ok": True, **T.clear_calendar_day(conn, org_id, date_value)}
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/calendar/days"): list_days,
    ("POST", "/api/calendar/days"): set_day,
    ("DELETE", "/api/calendar/days"): clear_day,
}
