"""组织级软约束参数配置接口：GET | PUT /api/settings。

路由（精确匹配、**无 path 参数** —— http_api.py:129）：
  GET /api/settings?group=
  PUT /api/settings            body {group?, settings: {键: 值, …}}

用途（答辩口径）：
  四项软约束参数（单日课时上限 / 避开末节 / 偏好连堂 / 权重）原本写死在
  `SolverContext` 的 dataclass 默认值里 —— 换所学校就错，而且错得静默。
  本接口让管理员按组织改这四项，改完下一次消解立即生效（无缓存，读时取库）。

🔴 本文件只是接口层：取参数 → 调 b_settings_kernels → 拼响应。
   解析与校验规则只在 `scheduler/solver/settings.py` 实现一份
   （领域层要用同一套规则，两处各写一份必漂移）。

🔴 权限（与公告 §13 同口径）：
   · READ  = 登录 + 组织隔离（`B3.resolve_authorized_org`，view 档即可）
   · WRITE = `own` 档（「修改组」，docs/06）。教师天花板 = propose ⇒ 恒 403。
     配置写错的影响面是**全局**的（把 daily_limit 改成 120 会毁掉所有排课结果），
     所以写入口的档位闸比普通业务接口更严（docs/14 §10.3）。
   · 顺序刻意是「解析组织 → 档位闸 → 参数校验 → 落库」：教师带非法参数
     也稳定拿 403，不会因为 400 提前暴露配置键清单。

🔴 错误体统一用**嵌套**格式 {"error":{"code","message"}}（契约 §7）；
   `auth.require_auth` 的 401 与 `B3.resolve_authorized_org` 抛的 ApiError
   是扁平的，后者必须在本文件捕获并转换，否则同一个接口两套错误体。

只用 Python 标准库。
"""

from __future__ import annotations

from . import auth, config
from . import b3_kernels as B3
from . import b_settings_kernels as K
from .http_api import ApiError, json_body

#: ApiError.status → 契约错误码。ApiError 只带 message，没有 code。
_CODE_BY_STATUS = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found"}


def _err(status: int, code: str, message: str):
    """契约 §7 的统一嵌套错误体。"""
    return status, {"error": {"code": code, "message": message}}


def _err_from_api_error(exc: ApiError):
    return _err(exc.status, _CODE_BY_STATUS.get(exc.status, "error"), exc.message)


def _resolve_org(conn, user_id: str, group: str | None):
    """组织解析 + 越权闸，返回 `((effective_group, org_id), None)` 或 `(None, 错误响应)`。"""
    try:
        return B3.resolve_authorized_org(conn, user_id, group), None
    except ApiError as exc:
        return None, _err_from_api_error(exc)


def _require_own(conn, user_id: str, effective_group: str):
    """写入口的档位闸：不满足 own 一律 403，返回错误响应否则 None。"""
    from scheduler import authz

    if not authz.can(conn, user_id, effective_group, "own"):
        return _err(
            403,
            "forbidden",
            "需要 own 档权限（修改组织结构与规则）才能改求解器配置；教师最高档为 propose。",
        )
    return None


def _settings_body(data: dict) -> dict:
    """把内核返回值整理成对外结构。

    ⛔ 不回传 org_id：作用域由请求的 group 决定，前端不该拿到 org_id 去跨组
       （与 §13 公告同口径）。
    """
    return {
        "daily_limit": data["daily_limit"],
        "avoid_last_period": data["avoid_last_period"],
        "prefer_continuous": data["prefer_continuous"],
        "weights": data["weights"],
    }


@auth.require_auth
def get_settings(method: str, path: str, query: dict, body: bytes, headers: dict, context=None):
    """GET /api/settings?group= —— 本组织当前生效的四项 + `configured`。

    没有配置行时返回默认值（6 / true / true / {}），⛔ 不是 404、不是空对象：
    前端要能区分「用默认值」与「接口失败」。
    """
    group = B3.parse_group(query)
    conn = config.open_db()
    try:
        K.ensure_table(conn)
        resolved, err = _resolve_org(conn, context["user_id"], group)
        if err is not None:
            return err
        _effective_group, org_id = resolved
        data = K.read(conn, org_id)
        return {
            "ok": True,
            "settings": _settings_body(data),
            "configured": data["configured"],
        }
    finally:
        conn.close()


@auth.require_auth
def put_settings(method: str, path: str, query: dict, body: bytes, headers: dict, context=None):
    """PUT /api/settings —— 部分更新（只写传进来的键，未传的键保持原值）。

    `settings` 必须是非空对象；任意一个键非法 → **整批 400，一个字节都不落库**
    （避免「四项里改对三项、第四项失败」留下半套配置而调用方以为全没生效）。
    """
    try:
        data = json_body(body)
    except ApiError as exc:
        return _err_from_api_error(exc)

    group = data.get("group")
    if group is not None and not isinstance(group, str):
        # 防 int / list 传进 SQL 参数变 500
        return _err(400, "bad_request", "group 必须是字符串（组 id）")
    group = group or None

    conn = config.open_db()
    try:
        K.ensure_table(conn)
        resolved, err = _resolve_org(conn, context["user_id"], group)
        if err is not None:
            return err
        effective_group, org_id = resolved

        err = _require_own(conn, context["user_id"], effective_group)
        if err is not None:
            return err

        updates = data.get("settings")
        if not isinstance(updates, dict) or not updates:
            return _err(
                400,
                "bad_request",
                "缺少 settings（非空对象，如 {\"daily_limit\": 7}）；"
                f"可用键：{'、'.join(sorted(K.SPEC))}",
            )

        try:
            result = K.write(conn, org_id, updates)
        except K.SettingsError as exc:
            # 非法值 / 未知键：400 并带上内核给的具体原因（哪个键、允许什么）
            return _err(400, "bad_request", str(exc))

        return {
            "ok": True,
            "updated": result["updated"],
            "settings": _settings_body(result["settings"]),
            "configured": result["configured"],
        }
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/settings"): get_settings,
    ("PUT", "/api/settings"): put_settings,
}
