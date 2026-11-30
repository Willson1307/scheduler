"""对象不可用时段（教师请假 / 教室维修）：路由（卡 B）。

契约（docs/07 §22）：
    GET    /api/unavailability?group=<gid>&object_id=<oid>&from=&to=
           → 200 {"ok":true,"items":[{id,object_id,object_name,object_kind,
                                      date_from,date_to,mask,periods,reason,created_by}]}
    POST   /api/unavailability   body: {"object_id":"obj_x","date_from":"2026-09-07",
                                        "date_to":"2026-09-07","mask":"0x7FE","reason":"请假"}
           → 200 {"ok":true,"item":{...}}
    DELETE /api/unavailability?group=<gid>&id=<un_x>
           → 200 {"ok":true,"id":"un_x","deleted":1}

🔴 为什么直接生效、不走审批：不可用是**事实**（人已经请假了、教室已经围起来了），
不是「请求」。走审批会让「老师明天不在」这件事在系统里悬着，而课表已经要改了。
代价与补偿：写操作记 `ops_events`（谁、什么时候、对谁、哪几天），事后可追溯。

🔴 为什么不用 `POST /api/exceptions` 一条条取消：一个老师一天 5–8 条课，
8 次操作 + 8 条例外，撤销时也要 8 次；而且它表达的是「这节课没了」，
不是「这个人不在」——后者才是一键消解该依据的事实。

签名约定（写死）：handle(method, path, query, body, headers, context=None）。
只用 Python 标准库。
"""

from __future__ import annotations

from . import auth
from . import b3_kernels as K
from . import b_unavailability_kernels as U
from . import config
from .http_api import ApiError, json_body


def _one(query: dict, key: str) -> str:
    return (query.get(key) or [""])[0].strip()


@auth.require_auth
def list_unavailability(method, path, query, body, headers, context=None):
    """GET /api/unavailability —— 读走组授权（未授权组 403，不是空列表）。"""
    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        U.ensure_unavailability_tables(conn)
        object_id = _one(query, "object_id") or None
        if object_id:
            row = conn.execute(
                "SELECT 1 FROM objects WHERE id = ? AND org_id = ?", (object_id, org_id)
            ).fetchone()
            if row is None:
                raise ApiError(404, "对象不存在或不属于当前组织")
        items = U.list_rows(
            conn, org_id,
            object_id=object_id,
            date_from=_one(query, "from") or None,
            date_to=_one(query, "to") or None,
        )
        return {"ok": True, "items": items, "count": len(items)}
    finally:
        conn.close()


@auth.require_auth
def create_unavailability(method, path, query, body, headers, context=None):
    """POST /api/unavailability —— 登记一段不可用（own 档，直接生效）。"""
    data = json_body(body)
    if not isinstance(data, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")
    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        U.ensure_unavailability_tables(conn)
        item = U.create(
            conn,
            org_id,
            context["user_id"],
            object_id=data.get("object_id"),
            date_from=data.get("date_from"),
            date_to=data.get("date_to"),
            mask=data.get("mask"),
            periods=data.get("periods"),
            reason=data.get("reason"),
        )
        return {"ok": True, "item": item}
    finally:
        conn.close()


@auth.require_auth
def delete_unavailability(method, path, query, body, headers, context=None):
    """DELETE /api/unavailability?id= —— 撤销（own 档）。"""
    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        U.ensure_unavailability_tables(conn)
        return U.delete(conn, org_id, context["user_id"], _one(query, "id"))
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/unavailability"): list_unavailability,
    ("POST", "/api/unavailability"): create_unavailability,
    ("DELETE", "/api/unavailability"): delete_unavailability,
}
