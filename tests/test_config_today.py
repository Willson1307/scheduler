"""卡 fix/today-follows-clock：未钉死时 today 跟随系统日期。

2026-12-06 线上实测：服务器时钟在某一刻错乱成 `2026-12-06`，服务正好在那时
启动，`today` 被冻结成非法日期；时钟被 chrony 校回之后，**不重启也永远不改**，
`/api/health` 一直报错日期、课表窗口落在错误的周，而且不报任何错。

修复口径（三条，缺一条就会退化）：
  1. `load_config()` 没有显式 `--today` / `SCHEDULER_TODAY` → `today_pinned=False`
     → `get_current_config()` 跨天自动对齐系统日期。
  2. 显式注入或 `--demo` → 钉死，保证演示/测试可复现。
  3. 直接 `ServerConfig(today=…)` 构造 → **默认钉死**，单测与演示脚本语义与改前一致。
"""

import os
import sys
import unittest
from datetime import date, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from server import config as C  # noqa: E402


class TestTodayFollowsClock(unittest.TestCase):
    def tearDown(self):
        C.set_current_config(None)

    def test_load_config_without_today_is_unpinned(self):
        """生产路径（不带 --today）：必须允许跟随系统日期。"""
        cfg = C.load_config(["--db", "x.db", "--no-seed"])
        self.assertFalse(cfg.today_pinned)

    def test_load_config_with_today_is_pinned(self):
        """显式注入：钉死，日期就是给的那天。"""
        cfg = C.load_config(["--db", "x.db", "--no-seed", "--today", "2026-09-09"])
        self.assertTrue(cfg.today_pinned)
        self.assertEqual(cfg.today, date(2026, 9, 9))

    def test_unpinned_follows_system_date(self):
        """跨天必须自动对齐 —— 这是本卡要修的核心行为。"""
        cfg = C.load_config(["--db", "x.db", "--no-seed"])
        C.set_current_config(cfg)
        tomorrow = cfg.today + timedelta(days=1)
        with mock.patch.object(C, "_system_today", return_value=tomorrow):
            got = C.get_current_config()
        self.assertEqual(got.today, tomorrow, "不能停在启动那天")

    def test_pinned_ignores_system_date(self):
        """钉死后系统日期怎么变都不动。"""
        cfg = C.load_config(["--db", "x.db", "--no-seed", "--today", "2026-09-09"])
        C.set_current_config(cfg)
        with mock.patch.object(C, "_system_today", return_value=date(2030, 1, 1)):
            got = C.get_current_config()
        self.assertEqual(got.today, date(2026, 9, 9))

    def test_direct_construct_is_pinned_by_default(self):
        """直接构造（单测 / 演示脚本）默认钉死，语义与改前一致。"""
        cfg = C.ServerConfig(today=date(2026, 9, 8), db_path="x.db")
        self.assertTrue(cfg.today_pinned)
        C.set_current_config(cfg)
        with mock.patch.object(C, "_system_today", return_value=date(2030, 1, 1)):
            got = C.get_current_config()
        self.assertEqual(got.today, date(2026, 9, 8))


if __name__ == "__main__":
    unittest.main(verbosity=2)
