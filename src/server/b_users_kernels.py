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
