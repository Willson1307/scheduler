"""试用库每日备份脚本（卡 F1）：本地跑，按运维卡口径留 14 天。

为什么必须有（不是"运维可以手敲 cp"）：
  1. `cp` 一个正在被写的 SQLite 库会拷到**半截事务**：文件在、数据不全、
     `integrity_check` 报错，而 cp 不会告诉你。脚本用 `Connection.backup`，
     它走 SQLite 的在线备份 API，拿到的是事务一致快照。
  2. 保留期靠人记一定会破：第 30 天磁盘满了才发现备份把盘占满，
     这种事发生在考试周就没人处理。脚本每次跑完顺手裁掉超出保留期的文件。
  3. 备份出来不验等于没备：脚本对每份新备份跑一次 `PRAGMA integrity_check`，
     不是 `ok` 就报错退出（退出码 1），让定时任务/人立刻看见。

⛔ 本脚本**只在本机跑**：不 ssh、不装 cron、不碰 systemd。
   部署与计划任务由运维卡规定的人来做（docs/34 恢复演练手册配套）。

运行：
    python scripts/backup_trial.py                      # 默认备份 data/trial.db → data/backups/
    python scripts/backup_trial.py --db data/demo.db    # 换库
    python scripts/backup_trial.py --dry-run            # 只说要做什么，不写盘不删文件
    python scripts/backup_trial.py --keep 14 --out /path/to/backups

输出（最后一行固定是新备份的绝对路径，便于外部脚本取用）：
    <ABS_PATH>
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime

#: 默认保留份数（运维卡口径：14 天，每天一份）
DEFAULT_KEEP = 14

#: 备份文件名前缀：<库名>-YYYYmmdd-HHMMSS.db
TIME_FMT = "%Y%m%d-%H%M%S"

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def default_db_path() -> str:
    """默认备份哪个库：优先试用库，其次演示库（都不存在则由调用方 --db 指定）。"""
    for name in ("trial.db", "demo.db"):
        path = os.path.join(REPO_ROOT, "data", name)
        if os.path.exists(path):
            return path
    return os.path.join(REPO_ROOT, "data", "trial.db")


def backup_name(db_path: str, now: datetime | None = None) -> str:
    """备份文件名：带上库名与秒级时间戳（同秒重复运行会得到同名文件 → 由调用方追加序号）。"""
    stem = os.path.splitext(os.path.basename(db_path))[0]
    stamp = (now or datetime.now()).strftime(TIME_FMT)
    return f"{stem}-{stamp}.db"


def _unique_path(out_dir: str, name: str) -> str:
    """同秒重复运行时避免覆盖：已存在就追加 -1、-2…"""
    path = os.path.join(out_dir, name)
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(name)
    i = 1
    while True:
        candidate = os.path.join(out_dir, f"{stem}-{i}{ext}")
        if not os.path.exists(candidate):
            return candidate
        i += 1


def do_backup(db_path: str, out_path: str) -> None:
    """用 SQLite 在线备份 API 拷贝，并校验完整性与可读性。

    🔴 只读打开源库（mode=ro）：备份脚本**绝不能**成为"写生产库"的那条路径。
    """
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"源库不存在：{db_path}")
    uri = f"file:{db_path}?mode=ro"
    src = sqlite3.connect(uri, uri=True)
    try:
        dst = sqlite3.connect(out_path)
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise RuntimeError(f"备份完整性校验失败：{check}")
            # 抽查一张业务表：只验完整性会漏掉"库能打开但表是空的"（旧库/错库）
            tables = {
                r[0]
                for r in dst.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "schedule_periodic" not in tables and "schedules" not in tables:
                raise RuntimeError("备份里没有任何课表相关表 —— 备份的可能是空库或错库")
        finally:
            dst.close()
    finally:
        src.close()


def prune(out_dir: str, prefix: str, keep: int) -> list[str]:
    """只保留最新 `keep` 份同前缀备份，返回被删除的文件名（按时间升序）。"""
    if keep <= 0:
        return []
    candidates = []
    for name in os.listdir(out_dir):
        if not (name.startswith(prefix) and name.endswith(".db")):
            continue
        path = os.path.join(out_dir, name)
        if os.path.isfile(path):
            candidates.append((os.path.getmtime(path), name))
    candidates.sort()
    doomed = candidates[:-keep] if len(candidates) > keep else []
    removed = []
    for _mtime, name in doomed:
        os.remove(os.path.join(out_dir, name))
        removed.append(name)
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="试用库每日备份（本地跑）")
    parser.add_argument("--db", default=None, help="要备份的 SQLite 文件；缺省 data/trial.db（不存在则 data/demo.db）")
    parser.add_argument("--out", default=None, help="备份目录；缺省 <仓库>/data/backups")
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP, help=f"保留份数，缺省 {DEFAULT_KEEP}")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写盘、不删文件")
    args = parser.parse_args(argv)

    db_path = os.path.abspath(args.db) if args.db else default_db_path()
    out_dir = os.path.abspath(args.out) if args.out else os.path.join(REPO_ROOT, "data", "backups")

    if not os.path.exists(db_path):
        print(f"[FAIL] 源库不存在：{db_path}\n       试用库路径见运维卡；用 --db 指定", file=sys.stderr)
        return 2

    name = backup_name(db_path)
    prefix = os.path.splitext(os.path.basename(db_path))[0] + "-"
    out_path = _unique_path(out_dir, name)

    if args.dry_run:
        print(f"[DRY] 源库：{db_path}")
        print(f"[DRY] 将写入：{out_path}")
        print(f"[DRY] 将保留最近 {args.keep} 份（前缀 {prefix}*.db，超出即删）")
        return 0

    os.makedirs(out_dir, exist_ok=True)
    try:
        do_backup(db_path, out_path)
    except Exception as exc:  # noqa: BLE001 — 备份失败必须让退出码非 0，调用方才知道
        # 失败时不留半成品：半个备份比没有备份更危险（有人会以为已经备了）
        if os.path.exists(out_path):
            os.remove(out_path)
        print(f"[FAIL] 备份失败：{exc}", file=sys.stderr)
        return 1

    size_mb = os.path.getsize(out_path) / 1024 / 1024
    removed = prune(out_dir, prefix, args.keep)
    print(f"[OK] 已备份：{out_path}（{size_mb:.2f} MB）")
    print(f"[OK] 完整性：ok；保留最近 {args.keep} 份，本次删除 {len(removed)} 份")
    for name in removed:
        print(f"     - 删除旧备份 {name}")
    print(out_path)  # 最后一行固定是路径
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
