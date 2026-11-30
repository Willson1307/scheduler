"""账号口令内核（卡 C1）：改密 + 口令强度校验（纯函数，不注册路由）。

为什么口令策略写在这里而不是接口里：
  ① 导入（对象导入的教师账号）与管理员重置、自助改密**三条路径**都要同一套校验，
     写在接口里就是三份，必然漂移；
  ② 强度规则要能被单测直接钉住（改弱了必须红）。

策略（2026-11-29 定的建议值，写进 docs/07 §19）：
  · 长度 8–64；
  · 至少包含「字母 / 数字 / 其他符号」中的**两类**；
  · 不能与旧口令相同、不能等于登录名。
  ⚠️ 不强制大小写混合、不强制符号：学校场景里老师常见的是「记不住 → 写便利贴」，
     强度门槛过高反而降低真实安全性。

只用 Python 标准库。
"""

from __future__ import annotations

import sqlite3

from .http_api import ApiError

from scheduler.object_graph import hash_password, verify_password

#: 口令长度上下界
MIN_LENGTH = 8
MAX_LENGTH = 64

#: 启动/重置时的随机口令字符集（剔除易混字符，口头转告不易听错）
TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
TEMP_LENGTH = 10


def strength_error(password, login: str | None = None, old: str | None = None) -> str | None:
    """校验口令强度；合规返回 None，不合规返回给用户看的原文。"""
    if not isinstance(password, str) or not password:
        return "新口令不能为空"
    if len(password) < MIN_LENGTH:
        return f"新口令至少 {MIN_LENGTH} 位"
    if len(password) > MAX_LENGTH:
        return f"新口令最多 {MAX_LENGTH} 位"
    if password.strip() != password:
        return "新口令首尾不能有空格（登录时会输不进去）"
    classes = 0
    if any(c.isalpha() for c in password):
        classes += 1
    if any(c.isdigit() for c in password):
        classes += 1
    if any(not c.isalnum() for c in password):
        classes += 1
    if classes < 2:
        return "新口令至少要包含字母、数字、符号中的两类"
    if login and password == login:
        return "新口令不能与登录名相同"
    if old is not None and password == old:
        return "新口令不能与当前口令相同"
    return None


def change_password(
    conn: sqlite3.Connection, user_id: str, old_password, new_password
) -> dict:
    """本人改密：验旧 → 校验强度 → 换 hash → 清 `must_change_password`。

    返回 {"login","role","object_id"}，供接口层重新签发令牌
    （旧令牌在 C3 之后会因 `token_version` 失效；C1 这一批先把新令牌发出去，
    让前端不必重新登录）。
    """
    if not user_id:
        raise ApiError(401, "未登录")
    row = conn.execute(
        "SELECT id, login, role, object_id, password_hash FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "账号不存在")

    if not isinstance(old_password, str) or not verify_password(old_password, row["password_hash"]):
        # 不区分「旧口令错」与「账号不存在」之外的细节，避免探测
        raise ApiError(400, "当前口令不正确")

    message = strength_error(new_password, login=row["login"], old=old_password)
    if message:
        raise ApiError(400, message)

    # token_version+1：改密即令该账号**所有旧令牌**失效（C3 的吊销口径）。
    # 接口层要拿新版本号去签新令牌，否则新令牌自己也会被判定为过期版本。
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0,"
        " token_version = token_version + 1 WHERE id = ?",
        (hash_password(new_password), user_id),
    )
    conn.commit()
    ver = conn.execute(
        "SELECT token_version FROM users WHERE id = ?", (user_id,)
    ).fetchone()[0]
    return {
        "login": row["login"],
        "role": row["role"],
        "object_id": row["object_id"],
        "token_version": int(ver or 0),
    }


def temp_password() -> str:
    """生成一次性口令（与对象导入同一字符集与长度口径）。

    🔴 必须**强制**包含字母与数字各至少一个：纯随机从这个字符集里取，
    约有 1/3 的概率抽不到数字，而强度规则要求「两类」——那会让
    「系统生成的口令自己不合规」，重置完用户改不过去。
    """
    import secrets

    body = "".join(secrets.choice(TEMP_ALPHABET) for _ in range(TEMP_LENGTH - 2))
    return body + secrets.choice("23456789") + secrets.choice("abcdefghjkmnpqrstuvwxyz")


def mark_must_change(conn: sqlite3.Connection, user_id: str, flag: int = 1) -> None:
    """打/清「必须改密」标记（管理员重置、导入建号时用）。"""
    conn.execute("UPDATE users SET must_change_password = ? WHERE id = ?", (1 if flag else 0, user_id))
    conn.commit()


def bump_token_version(conn: sqlite3.Connection, user_id: str) -> int:
    """令该账号已签发的令牌全部失效（退出登录 / 重置口令 / 停用账号都调它）。

    ⚠️ 本地单进程、无会话表，只能做到「全端下线」：做不到「只踢这一台设备」。
       这一点写进 docs/07 §19.3，避免日后被当成缺陷。
    """
    conn.execute(
        "UPDATE users SET token_version = token_version + 1 WHERE id = ?", (user_id,)
    )
    conn.commit()
    row = conn.execute("SELECT token_version FROM users WHERE id = ?", (user_id,)).fetchone()
    return int(row[0] or 0) if row else 0


# ---------------------------------------------------------------------------
# 账号管理（卡 C2）
# ---------------------------------------------------------------------------


def visible_object_ids(conn: sqlite3.Connection, user_id: str) -> set[str]:
    """「我能管理哪些账号」→ 返回 **objects.id** 集合。

    公式（docs/07 §20.1）：
      ① 我有授权的那些组的 descendants 中 kind='user'
      ② 在那些组上有 group_roles 的账号（教师不挂 object_edges，只靠授权——
         不并这一条，账号管理里将永远看不到老师）
      ③ 我自己（有的账号不挂在任何组下，只取闭包会把自己漏掉）

    为什么不是 `WHERE org_id = ?`：那会把全校名单列给年级组长——不报错、不 403，
    纯静默越权（R11.5）。
    """
    from scheduler import authz

    rows = conn.execute("SELECT object_id FROM users WHERE id = ?", (user_id,)).fetchone()
    ids: set[str] = {rows["object_id"]} if rows else set()

    groups = authz.authorized_groups(conn, user_id)
    if not groups:
        return ids
    placeholders = ",".join("?" * len(groups))

    for r in conn.execute(
        f"SELECT DISTINCT e.descendant_id AS oid FROM object_edges e"
        f" JOIN objects o ON o.id = e.descendant_id"
        f" WHERE e.ancestor_id IN ({placeholders}) AND o.kind = 'user'",
        tuple(groups),
    ).fetchall():
        ids.add(r["oid"])

    for r in conn.execute(
        f"SELECT DISTINCT u.object_id AS oid FROM group_roles gr"
        f" JOIN users u ON u.id = gr.user_id"
        f" WHERE gr.org_id IN (SELECT org_id FROM objects WHERE id IN ({placeholders}))"
        f"   AND gr.group_id IN ({placeholders})",
        tuple(groups) + tuple(groups),
    ).fetchall():
        ids.add(r["oid"])
    return ids


def list_users(conn: sqlite3.Connection, user_id: str) -> list[dict]:
    """可见账号清单（绝不含 password_hash）。"""
    ids = visible_object_ids(conn, user_id)
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT u.id, u.object_id, u.login, u.role, u.status,"
        f"       u.must_change_password, o.name"
        f" FROM users u JOIN objects o ON o.id = u.object_id"
        f" WHERE u.object_id IN ({placeholders})"
        f" ORDER BY o.name, u.login",
        tuple(ids),
    ).fetchall()
    return [
        {
            "user_id": r["id"],
            "object_id": r["object_id"],
            "name": r["name"],
            "login": r["login"],
            "role": r["role"],
            "status": r["status"],
            "must_change_password": bool(r["must_change_password"]),
        }
        for r in rows
    ]


def require_visible(conn: sqlite3.Connection, actor_id: str, target_object_id: str) -> sqlite3.Row:
    """目标账号必须在我可见范围内，否则 403（不是 404：这里不隐藏存在性，
    因为账号列表本来就看得到自己组的人；别组的人一律 403）。"""
    if target_object_id not in visible_object_ids(conn, actor_id):
        raise ApiError(403, "该账号不在你可管理的范围内")
    row = conn.execute(
        "SELECT id, object_id, login, role FROM users WHERE object_id = ?", (target_object_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "账号不存在")
    return row


def create_login_user(
    conn: sqlite3.Connection,
    org_id: str,
    actor_id: str,
    name,
    login,
    role="teacher",
    group_id: str | None = None,
) -> dict:
    """建一个可登录账号（对象 + users 行 + 一次性口令 + must_change=1）。

    与对象导入同一口径：口令随机、只出现一次、首次登录必须改。
    """
    from scheduler.object_graph import add_edge, create_object, create_user

    text_name = (name or "").strip() if isinstance(name, str) else ""
    text_login = (login or "").strip() if isinstance(login, str) else ""
    if not text_name or not text_login:
        raise ApiError(400, "姓名与登录名都要填")
    if role not in ("teacher", "student", "admin", "terminal"):
        raise ApiError(400, f"role 不合法：{role!r}")
    if conn.execute("SELECT 1 FROM users WHERE login = ?", (text_login,)).fetchone():
        raise ApiError(409, f"登录名「{text_login}」已被占用")

    obj_id = create_object(conn, org_id, "user", text_name)
    password = temp_password()
    uid = create_user(conn, obj_id, text_login, password, role=role)
    conn.execute("UPDATE users SET must_change_password = 1 WHERE id = ?", (uid,))

    if group_id:
        # 组必须在本组织，且我有 own 档 —— 否则等于给别组插人
        row = conn.execute(
            "SELECT org_id FROM objects WHERE id = ? AND kind = 'group'", (group_id,)
        ).fetchone()
        if row is None or row["org_id"] != org_id:
            raise ApiError(404, "组不存在或不属于当前组织")
        if not authz_own(conn, actor_id, group_id):
            raise ApiError(403, "你没有该组的 own 档权限")
        from scheduler.authz import grant_role

        grant_role(conn, org_id, group_id, uid, "own")
    conn.commit()
    return {
        "user_id": uid,
        "object_id": obj_id,
        "name": text_name,
        "login": text_login,
        "role": role,
        "password": password,
    }


def authz_own(conn: sqlite3.Connection, user_id: str, group_id: str) -> bool:
    from scheduler import authz

    return authz.effective_level(conn, user_id, group_id) == "own"


def set_status(conn: sqlite3.Connection, actor_id: str, target_object_id: str, status) -> dict:
    """停用 / 启用。停用时 `token_version+1` —— 否则旧令牌还能继续写。"""
    if status not in ("active", "disabled"):
        raise ApiError(400, f"status 只能是 active 或 disabled，收到 {status!r}")
    row = require_visible(conn, actor_id, target_object_id)
    conn.execute("UPDATE users SET status = ? WHERE id = ?", (status, row["id"]))
    if status == "disabled":
        conn.execute(
            "UPDATE users SET token_version = token_version + 1 WHERE id = ?", (row["id"],)
        )
    conn.commit()
    return {"user_id": row["id"], "login": row["login"], "status": status}


def reset_password(conn: sqlite3.Connection, actor_id: str, target_object_id: str) -> dict:
    """管理员重置口令：新一次性口令 + must_change=1 + 旧令牌全失效。"""
    row = require_visible(conn, actor_id, target_object_id)
    password = temp_password()
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 1,"
        " token_version = token_version + 1 WHERE id = ?",
        (hash_password(password), row["id"]),
    )
    conn.commit()
    return {"user_id": row["id"], "login": row["login"], "password": password}
