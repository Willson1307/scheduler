"""doctor 白名单必须与实扫路由一致（卡 chore/doctor-routes，2026-11-29 补齐历史欠账）。

为什么这条必须变成测试，而不是只放在 doctor 里：
  `EXPECTED_ROUTES` 的意义是「**即使某个 api_*.py 整个没合进 main**，也要报红」
  （B4 的 /api/resolve 事故）。但白名单本身漏登记时，doctor 是**自洽的绿**——
  扫描只看得见已注册的路由，缺的那个文件根本不在表里，怎么会不一致？
  于是「整个文件没合进 main」这类事故依旧测不出来。

  2026-11-29 实测：白名单 24 条、实扫 36 条，漏登记 12 条（含 /api/import/csv）。
  补齐后这份断言负责**不让欠账再长出来**：
    · 实扫里有的路由，白名单必须有（否则 doctor 失真）
    · 白名单里有的路由，实扫必须也有（幽灵条目会让 doctor 报假红）
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class TestDoctorRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "src"))
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        from server import routes

        import doctor

        routes.reset_cache()
        try:
            cls.scanned = set(routes.scan())
        finally:
            routes.reset_cache()
        cls.expected = set(doctor.EXPECTED_ROUTES)

    def test_no_unregistered_route(self):
        """实扫有、白名单没有 → 直接红（2026-11-29 之前差了 12 条）。"""
        missing = sorted(self.scanned - self.expected)
        self.assertEqual(
            missing, [],
            "以下路由没登记到 doctor.EXPECTED_ROUTES，"
            "「整个 api 文件没合进 main」时 doctor 不会报红：" + repr(missing),
        )

    def test_no_ghost_route(self):
        """白名单有、实扫没有 → 红（幽灵条目会让 doctor 报假红）。"""
        ghost = sorted(self.expected - self.scanned)
        self.assertEqual(ghost, [], "以下登记的路由并不存在（改名/删除后忘了同步）：" + repr(ghost))

    def test_import_objects_registered(self):
        """P0-1 / P0-4 的两条必须在内（新增接口的三件套之一）。"""
        self.assertIn(("POST", "/api/import/objects"), self.expected)
        self.assertIn(("GET", "/api/import/template"), self.expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
