"""学期读写：GET /api/terms、POST /api/terms（卡 P1-1）。

契约（docs/07 §17）：
    GET  /api/terms?group=<gid>   → 200 {"ok":true,"terms":[{id,name,start_date,end_date,week1_parity}]}
    POST /api/terms               → 200 {"ok":true,"term":{...}}
         body: {"name":"2026-2027 第一学期","start_date":"2026-09-07",
                "end_date":"2027-01-17","week1_parity":1}
         权限：own 档；同名 / 区间重叠 → 409（不覆盖）。

为什么单独一条路由：换学校第一件事就是换学期起止。原来只有领域函数
`scheduler.occupancy.create_term`，没有 HTTP 入口 → 换学校要改代码。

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
def list_terms(method, path, query, body, headers, context=None):
    """GET /api/terms —— 读也走组授权：跨组织 403，不是空列表。"""
    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(conn, context["user_id"], K.parse_group(query))
        return {"ok": True, "terms": T.list_terms(conn, org_id)}
    finally:
        conn.close()


@auth.require_auth
def create_term(method, path, query, body, headers, context=None):
    """POST /api/terms —— 新建学期（own 档）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        effective_group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "新建学期")
        term = T.create_term_row(
            conn,
            org_id,
            data.get("name"),
            data.get("start_date"),
            data.get("end_date"),
            data.get("week1_parity", 1),
        )
        return {"ok": True, "term": term}
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/terms"): list_terms,
    ("POST", "/api/terms"): create_term,
}
