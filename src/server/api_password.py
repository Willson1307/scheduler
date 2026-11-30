"""改密接口：POST /api/password（卡 C1）。

契约（docs/07 §19）：
    POST /api/password
        body: {"old": "旧口令", "new": "新口令"}
        → 200 {"ok":true,"token":"<新令牌>","must_change_password":false}
    错误：400（旧口令不正确 / 强度不合规，message 直接给人看）；401 未登录。

🔴 这是**未改密账号唯一能调用的写接口**（另一个是埋点 /api/ping）：
    闸门在 auth.require_auth 里，本接口必须在白名单内，否则死锁
    （要求改密，却不允许调用改密接口）。

改密后必须**重新签发令牌**：旧令牌里没有 `token_version` 语义之前（C1 这批）
改密不影响旧令牌，但让前端拿到新令牌可以保证「改完立刻能用、不用重新登录」；
C3 引入 `token_version` 后，旧令牌会同时失效并被迫重登，届时前端以新令牌为准。

签名约定（写死）：handle(method, path, query, body, headers, context=None)。
只用 Python 标准库。
"""

from __future__ import annotations

from . import auth
from . import b_users_kernels as U
from . import config
from .http_api import json_body


@auth.require_auth
def change_password(method, path, query, body, headers, context=None):
    """POST /api/password → 200（见模块 docstring）。"""
    data = json_body(body)
    conn = config.open_db()
    try:
        who = U.change_password(
            conn, context["user_id"], data.get("old"), data.get("new")
        )
        token = auth.issue_token(
            context["user_id"],
            who["login"],
            who["role"],
            who["object_id"],
            token_version=who["token_version"],
        )
        return {"ok": True, "token": token, "must_change_password": False}
    finally:
        conn.close()


ROUTES = {
    ("POST", "/api/password"): change_password,
}
