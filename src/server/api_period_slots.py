"""作息（period_slots）读写：GET / POST /api/period-slots（卡 P1-1）。

契约（docs/07 §17）：
    GET  /api/period-slots?group=<gid> → 200 {"ok":true,"slots":[{day_of_week,idx,name,start_time,end_time,enabled}]}
    POST /api/period-slots             → 200 {"ok":true,"updated":N,"affected_schedules":M,"hint":"..."}
         body: {"slots":[{"day_of_week":1,"idx":1,"name":"第1节",
                          "start_time":"08:00","end_time":"08:45","enabled":1}]}
         权限：own 档。

🔴 为什么不叫 `/api/slots`：`GET /api/slots` 已经在用（B 批·局部补排「查空位」，
参数是 target/from/to）。同路径两种语义 = 前端两套解析 + 排障时无法判断
「这个 400 是查空位还是改作息」。作息表本身叫 period_slots，路由跟着表名走。

签名约定（写死）：handle(method, path, query, body, headers, context=None)。
只用 Python 标准库。
"""

from __future__ import annotations

from . import auth
from . import b3_kernels as K
from . import b_import_common as IC
from . import b_term_kernels as T
from . import config
from .http_api import json_body


@auth.require_auth
def list_period_slots(method, path, query, body, headers, context=None):
    """GET /api/period-slots —— 当前作息（按 周几、第几节 全序）。"""
    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(conn, context["user_id"], K.parse_group(query))
        return {"ok": True, "slots": T.list_period_slots(conn, org_id)}
    finally:
        conn.close()


@auth.require_auth
def update_period_slots(method, path, query, body, headers, context=None):
    """POST /api/period-slots —— 改作息（own 档）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        effective_group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "修改作息")
        result = T.upsert_period_slots(conn, org_id, data.get("slots"))
        return {"ok": True, **result}
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/period-slots"): list_period_slots,
    ("POST", "/api/period-slots"): update_period_slots,
}
