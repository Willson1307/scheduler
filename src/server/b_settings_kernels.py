"""组织级软约束参数配置的读写内核（`org_settings`）。

用途与设计意图（答辩口径）：
  四项软约束参数（单日课时上限 / 避开末节 / 偏好连堂 / 权重）按组织配置，
  存在 `org_settings(org_id, key, value)` 里；求解器侧由
  `scheduler.solver.settings.load()` 读取并喂给 `m2.build_context()`。

  本文件只做接口层的两件事：
    · `read()`  —— 取本组织当前生效的四项（缺行即默认值）；
    · `write()` —— 白名单 + 值域校验后整批落库。
  解析与校验规则**不在本文件**：唯一实现是 `scheduler/solver/settings.py`。
  理由：`m2.build_context()` 在领域层，反向 import 本文件就是分层倒置；
  两处各写一份白名单，迟早一份改了另一份没改（本项目最贵的 bug 类型）。

🔴 写路径三条铁律（docs/14 §10.3）：
  1. **整批校验后才写**：任意一个键非法 → 整批 400，一个字节都不落库。
     否则「四项里改对了三项、第四项失败」会留下半套配置，
     而调用方只看到 400，以为全没生效。
  2. **非法值 raise，禁止静默回退**：不认识的键、超范围的值一律
     `SettingsError`，由接口层转 400 并带上可用键清单。
  3. **不写默认值行**：默认值只有 `settings.DEFAULTS` 一处定义。
     把默认值也存一份进库，等于把默认值复制两份，改一处必漂移。

⚠️ 未实现（docs/14 §10.3 第 3 条「必须留痕」）：本卡范围不含配置变更审计。
  待后续卡接入 `ops_events`（与 b_unavailability_kernels._audit 同范式）。

签名约定：本文件不注册路由，因此文件名**不能**是 `api_*.py`
（routes.py 会 glob 扫到它并要求导出非空 ROUTES）。
只用 Python 标准库。
"""

from __future__ import annotations

import sqlite3

from scheduler.solver.settings import (  # noqa: F401  (ensure_table 供接口层复用)
    DESCRIPTIONS,
    SPEC,
    SettingsError,
    ensure_table,
    load,
    to_text,
)


def read(conn: sqlite3.Connection, org_id: str) -> dict:
    """本组织当前生效的四项参数 + `configured`（显式配过的键，按字母序）。

    没有配置行时四项全是默认值（6 / True / True / {}），与改造前的
    `SolverContext` dataclass 默认值逐字一致。
    """
    return load(conn, org_id)


def write(conn: sqlite3.Connection, org_id: str, updates: dict) -> dict:
    """整批写入配置，返回 `{"updated": [...], "settings": {...}, "configured": [...]}`。

    `updates` 是 `{键: JSON 值}`（来自 PUT 请求体）。语义是**部分更新**：
    只写传进来的键，未传的键保持原值（⛔ 不是整表替换 —— 前端改一项
    不该把另外三项悄悄清成默认值）。

    🔴 校验与写库分成两段：先全部 `to_text()`（任一非法即抛，
    此时尚未执行任何 SQL），再统一 UPSERT + 一次 commit。
    """
    if not isinstance(updates, dict) or not updates:
        raise SettingsError(
            f"至少给一项配置（可用：{'、'.join(sorted(SPEC))}）"
        )

    # ① 全量校验 + 规范化（不碰库）
    rows: list[tuple[str, str]] = []
    for key, raw in updates.items():
        rows.append((key, to_text(key, raw)))  # 非法 → SettingsError，整批不写

    # ② 落库：UPSERT，冲突目标是主键 (org_id, key)
    ensure_table(conn)
    for key, text in rows:
        conn.execute(
            "INSERT INTO org_settings (org_id, key, value) VALUES (?, ?, ?)"
            " ON CONFLICT(org_id, key) DO UPDATE SET value = excluded.value",
            (org_id, key, text),
        )
    conn.commit()

    current = load(conn, org_id)
    return {
        "updated": sorted(k for k, _ in rows),
        "settings": {
            "daily_limit": current["daily_limit"],
            "avoid_last_period": current["avoid_last_period"],
            "prefer_continuous": current["prefer_continuous"],
            "weights": current["weights"],
        },
        "configured": current["configured"],
    }


def describe(key: str) -> str:
    """键的人话说明（接口 400 用）。未知键返回空串，由调用方决定措辞。"""
    return DESCRIPTIONS.get(key, "")


__all__ = ["DESCRIPTIONS", "SPEC", "SettingsError", "describe", "ensure_table", "read", "write"]
