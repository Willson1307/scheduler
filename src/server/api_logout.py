"""退出登录：POST /api/logout（卡 C3）。

契约（docs/07 §19.3）：
    POST /api/logout → 200 {"ok":true}
    作用：`users.token_version + 1` → 该账号**已签发的令牌全部失效**。

为什么不是「前端删本地记录就完事」：
  令牌是无状态的，前端删了本地那份，令牌本身仍然有效 7 天。别人拿到它照样能写。
  所以退出必须动服务端状态。

⚠️ 已知边界（写进 docs/07 §19.3）：本地单进程、无会话表，只能做到「全端下线」，
   做不到「只踢这一台设备」。要按设备吊销得引入会话表——属另立项。
"""

from __future__ import annotations

from . import auth
from . import b_users_kernels as U
from . import config


@auth.require_auth
def logout(method, path, query, body, headers, context=None):
    """POST /api/logout → 200。"""
    conn = config.open_db()
    try:
        U.bump_token_version(conn, context["user_id"])
        return {"ok": True}
    finally:
        conn.close()


ROUTES = {
    ("POST", "/api/logout"): logout,
}
