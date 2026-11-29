"""备份脚本自测（卡 F1）：只在临时目录里跑，不碰 data/demo.db 与 data/trial.db。

运行：python -m unittest discover -s tests -p "test_backup_script.py" -v

钉死三件事：
  1. 备份出来的库能打开、integrity_check == ok、且含业务表（不是空库）；
  2. 源库不存在 → 退出码 2，不产生任何文件；
  3. 保留期：超过 --keep 份的最旧文件被删，最新的一定在。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SCRIPT = os.path.join(ROOT, "scripts", "backup_trial.py")


def _make_db(path: str, rows: int = 3) -> None:
    """造一个最小业务库（有 schedules 表，便于脚本的存在性抽查）。"""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE schedules (id TEXT PRIMARY KEY, title TEXT)")
        conn.executemany(
            "INSERT INTO schedules(id, title) VALUES (?, ?)",
            [(f"s{i}", f"课{i}") for i in range(rows)],
        )
        conn.commit()
    finally:
        conn.close()


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


class BackupScriptCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "trial.db")
        self.out = os.path.join(self.tmp.name, "backups")
        _make_db(self.db)

    def tearDown(self):
        self.tmp.cleanup()


class TestBackup(BackupScriptCase):
    def test_backup_created_and_valid(self):
        res = _run("--db", self.db, "--out", self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        files = [f for f in os.listdir(self.out) if f.endswith(".db")]
        self.assertEqual(len(files), 1, files)

        # 最后一行固定是路径（外部脚本靠它取值）
        last = [ln for ln in res.stdout.strip().splitlines() if ln.strip()][-1]
        self.assertTrue(last.endswith(".db"), last)
        self.assertTrue(os.path.isabs(last), "输出必须是绝对路径")

        conn = sqlite3.connect(last)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM schedules").fetchone()[0], 3,
                "备份必须带全数据（不是只有结构）",
            )
        finally:
            conn.close()

    def test_missing_source_returns_2_and_writes_nothing(self):
        missing = os.path.join(self.tmp.name, "nope.db")
        res = _run("--db", missing, "--out", self.out)
        self.assertEqual(res.returncode, 2)
        self.assertFalse(os.path.exists(self.out), "失败时不得创建备份目录")

    def test_dry_run_writes_nothing(self):
        res = _run("--db", self.db, "--out", self.out, "--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("[DRY]", res.stdout)
        self.assertFalse(os.path.exists(self.out), "dry-run 不得写盘")

    def test_keep_limit_prunes_oldest(self):
        """保留 3 份：先造 5 个旧文件，再跑一次 → 只剩 3 份且新的在。"""
        os.makedirs(self.out, exist_ok=True)
        for i in range(5):
            old = os.path.join(self.out, f"trial-2026010{i + 1}-000000.db")
            _make_db(old, rows=1)
            # mtime 递增，确保「旧」的判定稳定
            os.utime(old, (1_000_000 + i, 1_000_000 + i))

        res = _run("--db", self.db, "--out", self.out, "--keep", "3")
        self.assertEqual(res.returncode, 0, res.stderr)
        files = sorted(f for f in os.listdir(self.out) if f.endswith(".db"))
        self.assertEqual(len(files), 3, files)
        # 最新的那份（本次生成）必须在
        last = res.stdout.strip().splitlines()[-1]
        self.assertIn(os.path.basename(last), files)

    def test_business_table_missing_is_error(self):
        """空库（没有课表表）→ 必须报错，而不是"备份成功"。"""
        empty = os.path.join(self.tmp.name, "empty.db")
        sqlite3.connect(empty).close()
        res = _run("--db", empty, "--out", self.out)
        self.assertEqual(res.returncode, 1)
        self.assertIn("空库", res.stderr + res.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
