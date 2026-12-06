"""软约束参数的组织级配置：`org_settings` 的**唯一**读取/校验实现。

用途与设计意图（答辩口径）：
  求解器的四项软约束参数（单日课时上限、避开末节、偏好连堂、权重）
  原本写死在 `constraints.SolverContext` 的 dataclass 默认值里 ——
  等于把「本校每天 6 节、主科不排末节」当成了普适规则。换所学校就错，
  而且是**静默错**：结果照样出，只是不符合那所学校的习惯
  （docs/00 §1b「凡是换所学校会不一样的规则，一律落为数据」）。

  本模块只做三件事：
    1. `SPEC`：白名单 + 值域，一处定义；
    2. `to_text` / `from_text`：JSON 值 ↔ 存储文本的双向规范化，非法即 raise；
    3. `load`：读一个组织的四项参数，缺行取 `DEFAULTS`。

🔴 为什么读取逻辑放在**领域层**而不是 `b_settings_kernels`：
  `m2.build_context()` 在 scheduler 包里，而 `server` 依赖 `scheduler`，
  反过来 import 就是分层倒置（还会在 server.config 初始化期形成环）。
  所以「怎么解析、允许什么值」只有这一份，接口层 `b_settings_kernels`
  直接复用 —— 白名单若写两份，迟早一份改了另一份没改。

🔴 为什么读路径也校验（`from_text` 会对库里的文本再验一遍）：
  写路径拦得住接口，拦不住「有人直连 sqlite 改库」。若读路径容错回退默认值，
  表现就是「配置看起来生效了、其实没有」—— 本项目最贵的 bug 类型。
  宁可让求解器当场 500 并报出是哪个键、什么值，也不静默换一套参数跑。

只用 Python 标准库。
"""

from __future__ import annotations

import json
import math
import sqlite3

from ..db import init_db
from ..slots import MAX_PERIODS_PER_DAY

# ---------------------------------------------------------------------------
# 白名单与默认值（唯一事实源）
# ---------------------------------------------------------------------------

#: 四项软约束参数的默认值。**必须与 `constraints.SolverContext` 的 dataclass
#: 默认值逐字一致** —— 空表时求解结果要与改造前完全相同，靠的就是这一点。
DEFAULTS: dict = {
    "daily_limit": 6,
    "avoid_last_period": True,
    "prefer_continuous": True,
    "weights": {},
}

#: 键 → 人话说明（接口 400 的报错里回给用户，避免「invalid value」这种废话）。
DESCRIPTIONS: dict[str, str] = {
    "daily_limit": "同一教师/班级单日课时上限（1..%d 的整数）" % MAX_PERIODS_PER_DAY,
    "avoid_last_period": "是否避开末节（true / false）",
    "prefer_continuous": "是否偏好连堂（true / false）",
    "weights": "软约束权重（JSON 对象；键限于 daily_limit / avoid_last_period / "
    "prefer_continuous / morning，值为 0..%g 的数字）" % 1000.0,
}

#: 权重单项上限。不设上限的浮点数会让一个键的权重压死其余三项
#: （代价是相加比较的，1e9 的权重等于把别的约束全关掉）。
WEIGHT_MAX = 1000.0

#: `weights` 里**允许的权重名**。必须与 `constraints.soft_cost()` 里
#: `ctx.w("…")` 实际读的键逐一对应 —— 写错一个字母（`moring`）不会报错，
#: 只会让那份权重**永远不生效**，正是本项目最贵的静默失效形态。
#: ⚠️ 新增软约束时这里必须同批加，否则新权重写不进去（会 400，比静默好）。
WEIGHT_KEYS: frozenset[str] = frozenset({
    "daily_limit",        # constraints.py:150
    "avoid_last_period",  # constraints.py:158
    "prefer_continuous",  # constraints.py:166
    "morning",            # constraints.py:171
})

#: 布尔值在库里的规范文本。只认这四种写法，其余一律 raise。
_TRUE_TEXTS = frozenset({"true", "1", "yes", "on"})
_FALSE_TEXTS = frozenset({"false", "0", "no", "off"})

SPEC: frozenset[str] = frozenset(DEFAULTS)


class SettingsError(ValueError):
    """配置值非法。**一律 raise，不静默回退**（AGENTS P0-3 语义）。

    接口层把它转成 400；读路径上出现则说明库里有脏数据，会变成 500 —— 这是
    刻意的：宁可炸响，也不要「配置写了却没生效」。
    """


# ---------------------------------------------------------------------------
# 建表兜底
# ---------------------------------------------------------------------------


def ensure_table(conn: sqlite3.Connection) -> None:
    """确保 `org_settings` 存在（幂等）。

    🔴 为什么每次读前都要查：`ensure_database` 只在**库文件不存在**时 seed，
    已存在的 data/demo.db、data/trial.db 与线上库**不会自动补进 schema.sql
    新增的表**。缺表时 `load()` 会直接 OperationalError，而 `/api/health`
    仍报 200 —— 典型假绿灯（与 b_announcement_kernels.ensure_announcements
    同范式）。

    只查 `sqlite_master`、不缺表就不执行任何 DDL：本函数会被每次
    `build_context()`（= 每次消解）调用，每次都跑一遍全量 schema 会在
    只读请求里制造无谓的写事务。
    """
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'org_settings'"
    ).fetchone()
    if row is None:
        init_db(conn)


# ---------------------------------------------------------------------------
# 值 ↔ 存储文本
# ---------------------------------------------------------------------------


def _as_int(raw, key: str) -> int:
    """严格取整数：bool 显式排除（Python 里 True 是 int 的子类，会变 1）。"""
    if isinstance(raw, bool):
        raise SettingsError(f"{key} 必须是整数，不能是布尔值（收到 {raw!r}）")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float) and raw.is_integer():
        return int(raw)  # 7.0 → 7（JSON 里 7 和 7.0 前端可能都给）
    raise SettingsError(f"{key} 必须是整数（收到 {raw!r}）")


def _as_bool(raw, key: str) -> bool:
    if isinstance(raw, bool):
        return raw
    raise SettingsError(f"{key} 必须是布尔值 true/false（收到 {raw!r}）")


def _as_weights(raw, key: str) -> dict[str, float]:
    """权重：JSON 对象；键必须是 `WEIGHT_KEYS` 里的名字，值为有限数字且 0 ≤ w ≤ WEIGHT_MAX。

    空对象合法（= 全部用 1.0），与改造前 `weights={}` 等价。
    ⛔ 不认识的权重名一律 raise，不静默丢弃：拼错的权重名不生效，
       表现是「配了权重但排课结果没变」，查起来极难。
    """
    if not isinstance(raw, dict):
        raise SettingsError(f"{key} 必须是对象（键为权重名，值为数字），收到 {raw!r}")
    out: dict[str, float] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise SettingsError(f"{key} 的键必须是非空字符串，收到 {k!r}")
        if k not in WEIGHT_KEYS:
            raise SettingsError(
                f"不认识的权重名：{k!r}（可用：{'、'.join(sorted(WEIGHT_KEYS))}）"
            )
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise SettingsError(f"{key}.{k} 必须是数字，收到 {v!r}")
        fv = float(v)
        if not math.isfinite(fv):
            raise SettingsError(f"{key}.{k} 必须是有限数字，收到 {v!r}")
        if fv < 0 or fv > WEIGHT_MAX:
            raise SettingsError(f"{key}.{k} 必须在 0..{WEIGHT_MAX:g} 之间，收到 {v!r}")
        out[k] = fv
    return out


def _check_range(key: str, value):
    """值域校验（与类型校验分开：读路径只有文本，也要走同一套边界）。"""
    if key == "daily_limit" and not 1 <= value <= MAX_PERIODS_PER_DAY:
        raise SettingsError(
            f"daily_limit 必须在 1..{MAX_PERIODS_PER_DAY} 之间（每天最多 "
            f"{MAX_PERIODS_PER_DAY} 节的位序上界），收到 {value}"
        )
    return value


def to_text(key: str, raw) -> str:
    """JSON 值（来自 PUT 请求体）→ 规范存储文本。非法 raise `SettingsError`。

    规范化在这里完成，所以库里永远只有一种写法（`'7'` / `'true'` / `'{}'`），
    读路径不必兼容历史脏格式。
    """
    if key not in SPEC:
        raise SettingsError(
            f"不认识的配置键：{key!r}（可用：{'、'.join(sorted(SPEC))}）"
        )
    if key == "daily_limit":
        return str(_check_range(key, _as_int(raw, key)))
    if key in ("avoid_last_period", "prefer_continuous"):
        return "true" if _as_bool(raw, key) else "false"
    if key == "weights":
        w = _as_weights(raw, key)
        # sort_keys：同一份配置写两次得到同一段文本，便于比对与排查
        return json.dumps(w, ensure_ascii=False, sort_keys=True)
    raise SettingsError(f"配置键 {key!r} 缺少规范化规则（SPEC 加了键却没实现 to_text）")


def from_text(key: str, text: str):
    """规范存储文本 → 类型值。非法 raise `SettingsError`（读路径的最后一道闸）。"""
    if not isinstance(text, str):
        raise SettingsError(f"{key} 的存储值必须是文本，收到 {text!r}")
    if key == "daily_limit":
        try:
            return _check_range(key, int(text.strip()))
        except ValueError as exc:
            raise SettingsError(f"daily_limit 的存储值不是整数：{text!r}") from exc
    if key in ("avoid_last_period", "prefer_continuous"):
        low = text.strip().lower()
        if low in _TRUE_TEXTS:
            return True
        if low in _FALSE_TEXTS:
            return False
        raise SettingsError(f"{key} 的存储值不是布尔：{text!r}")
    if key == "weights":
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise SettingsError(f"weights 的存储值不是合法 JSON：{text!r}") from exc
        return _as_weights(parsed, key)
    raise SettingsError(f"配置键 {key!r} 缺少解析规则（SPEC 加了键却没实现 from_text）")


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------


def load(conn: sqlite3.Connection, org_id: str) -> dict:
    """读一个组织的四项软约束参数；**缺行取默认值**。

    返回 `{"daily_limit","avoid_last_period","prefer_continuous","weights"}`
    以及 `"configured"`（库里有行的键，按字母序）。后者不参与求解，
    只用于接口回显「哪些项是本组织显式配过的」。

    ⛔ 不认识的键直接跳过：`org_settings` 是**通用**配置表，将来别的功能
    （如 docs/00 §1b 的 parity_basis）也会写这张表，本模块不该因为别人的键
    而炸。但**自己认识的键若值非法，一律 raise**（见模块头）。
    """
    ensure_table(conn)
    out: dict = {
        "daily_limit": DEFAULTS["daily_limit"],
        "avoid_last_period": DEFAULTS["avoid_last_period"],
        "prefer_continuous": DEFAULTS["prefer_continuous"],
        "weights": {},  # ⛔ 不复用 DEFAULTS["weights"] 的同一个 dict 对象
        "configured": [],
    }
    for row in conn.execute(
        "SELECT key, value FROM org_settings WHERE org_id = ?", (org_id,)
    ).fetchall():
        key = row["key"]
        if key not in SPEC:
            continue
        out[key] = from_text(key, row["value"])
        out["configured"].append(key)
    out["configured"].sort()
    return out


__all__ = [
    "DEFAULTS",
    "DESCRIPTIONS",
    "SPEC",
    "WEIGHT_KEYS",
    "WEIGHT_MAX",
    "SettingsError",
    "ensure_table",
    "from_text",
    "load",
    "to_text",
]
