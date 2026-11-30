"""账号管理接口：GET /api/users、POST /api/users、/status、/reset（卡 C2）。

契约（docs/07 §20）：
    GET  /api/users?group=<gid>      → 200 {"ok":true,"users":[{user_id,object_id,name,login,role,status,must_change_password}]}
    POST /api/users                  body {name, login, role, group_id?}
                                     → 200 {"ok":true,"user":{...,"password":"<一次性>"}}
    POST /api/users/status           body {object_id, status: active|disabled} → 200 {"ok":true,"user":{...}}
    POST /api/users/reset            body {object_id} → 200 {"ok":true,"user":{...,"password":"<一次性>"}}

🔴 可见集合 = 我有授权的组的 descendants 中 kind='user' ∪ {我自己}
   （见 b_users_kernels.visible_user_ids）。用 `WHERE org_id` 会把全校名单列给年级组长，
   不报错也不 403 —— 那是纯静默越权。
🔴 一次性口令只在响应里出现一次，不落库、不进日志。
🔴 停用 / 重置都会 `token_version+1`：否则旧令牌还能继续写（C3 的吊销口径）。

签名约定（写死）：handle(method, path, query, body, headers, context=None)。
只用 Python 标准库。
"""

from __future__ import annotations

from . import auth
from . import b3_kernels as K
from . import b_import_common as IC
from . import b_users_kernels as U
from . import config
from .http_api import ApiError, json_body


@auth.require_auth
def list_users(method, path, query, body, headers, context=None):
    """GET /api/users —— 只列我可见的人（读也要组授权：跨组织 403）。"""
    conn = config.open_db()
    try:
        K.resolve_authorized_org(conn, context["user_id"], K.parse_group(query))
        return {"ok": True, "users": U.list_users(conn, context["user_id"])}
    finally:
        conn.close()


@auth.require_auth
def create_user(method, path, query, body, headers, context=None):
    """POST /api/users —— 建账号（own 档）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        effective_group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "新建账号")
        user = U.create_login_user(
            conn,
            org_id,
            context["user_id"],
            data.get("name"),
            data.get("login"),
            data.get("role") or "teacher",
            data.get("group_id") or effective_group,
        )
        return {"ok": True, "user": user}
    finally:
        conn.close()


@auth.require_auth
def set_user_status(method, path, query, body, headers, context=None):
    """POST /api/users/status —— 停用 / 启用（own 档）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        effective_group, _org = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "停用/启用账号")
        result = U.set_status(
            conn, context["user_id"], data.get("object_id"), data.get("status")
        )
        return {"ok": True, "user": result}
    finally:
        conn.close()


@auth.require_auth
def reset_password(method, path, query, body, headers, context=None):
    """POST /api/users/reset —— 重置为一次性口令（own 档）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        effective_group, _org = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        IC.require_own(conn, context["user_id"], effective_group, "重置口令")
        result = U.reset_password(conn, context["user_id"], data.get("object_id"))
        return {"ok": True, "user": result}
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/users"): list_users,
    ("POST", "/api/users"): create_user,
    ("POST", "/api/users/status"): set_user_status,
    ("POST", "/api/users/reset"): reset_password,
}
