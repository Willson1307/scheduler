"""日程导入的幂等与分批（卡 P0-2 / P0-3）：P0-2 的会红回归测试在这里。

运行：python -m unittest discover -s tests -p "test_import_idempotent.py" -v

为什么必须有这个文件（真实事故口径）：
  去重原本只在**同一批 CSV 内**做（`MappedRow.dedup_key`），导两次就是双倍课表。
  而真实场景恰恰是「老师改完 Excel 又重导了一遍」——批次边界一变，旧去重全部失效，
  且**不报错**（导入成功、课表翻倍）。这类静默错误比报错危险得多。

本文件钉死四件事：
  1. 同一文件连导两次 → 第二次 imported=0、日程总数不变
     → TestIdempotent.test_second_import_is_noop（🔴 破坏法守卫：删掉跨批去重它必红）
  2. 批内重复行 → 跳过并给出「与第 N 行重复」，不是 400
     → TestIdempotent.test_duplicate_rows_in_file_are_skipped
  3. 同班同师同课但**教室不同** → 不是重复（误判成重复 = 静默丢课）
     → TestIdempotent.test_different_room_is_not_duplicate
  4. 超过单次上限 → 先写前 N 行 + truncated + 「还剩几行」，不是 400
     → TestBatching.*
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.authz import grant_role  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.occupancy import create_term  # noqa: E402
from scheduler.slots import setup_default_slots  # noqa: E402
from server import auth, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 15)
MONDAY = "2026-09-14"
HEADER = "班级,教师,课程,星期,开始节次,持续节次,教室,生效起始,生效结束,周次"


def _csv(*rows: str, header: str = HEADER) -> str:
    return "\n".join((header, *rows)) + "\n"


GOOD = f"高一1班,张老师,数学,周一,1,2,教室A,{MONDAY},2026-09-20,每周"


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class IdempotentCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "idem.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "幂等测试校")
        self.class_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.class_id)
        self.teacher_obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher_obj, "t_idem", "pw123456", role="teacher"
        )
        grant_role(self.conn, self.org_id, self.class_id, self.teacher_uid, "own")
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_idem", "pw123456", role="admin"
        )
        self.room_id = og.create_object(self.conn, self.org_id, "resource", "教室A")
        og.add_edge(self.conn, self.root_id, self.room_id)

        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "2026-2027 第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()

        self._prev_cfg = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))
        self.headers = {
            "authorization": "Bearer "
            + auth.issue_token(self.admin_uid, "adm_idem", "admin", self.admin_obj)
        }

    def tearDown(self):
        if self._prev_cfg is not None:
            config.set_current_config(self._prev_cfg)
        self.conn.close()
        self.tmp.cleanup()

    def post(self, csv_text: str, dry_run: bool = False):
        from server import api_import

        body = json.dumps({"csv": csv_text, "dry_run": dry_run}, ensure_ascii=False).encode("utf-8")
        return api_import.import_csv("POST", "/api/import/csv", {}, body, self.headers)

    def count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) AS c FROM schedules WHERE org_id = ?", (self.org_id,)
        ).fetchone()["c"]


class TestIdempotent(IdempotentCase):
    def test_second_import_is_noop(self):
        """🔴 P0-2 核心判据：同一文件连导两次，第二次 imported=0、总数不变。

        破坏法：删掉 validate_and_map 里的 `if key in existing` 分支 → 本测试必红
        （第二次 imported=1、总数 +1）。交付报告贴「红 → 还原 → 绿」两组输出。
        """
        first = self.post(_csv(GOOD))
        self.assertIsInstance(first, dict, first)
        self.assertEqual(first["imported"], 1)
        self.assertEqual(first["skipped"], 0)
        after_first = self.count()

        second = self.post(_csv(GOOD))
        self.assertIsInstance(second, dict, "第二次导入必须是 200，不是 400")
        self.assertEqual(second["imported"], 0, "第二次不应再写一条")
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(second["skips"][0]["line"], 2)
        self.assertIn("库中已有", second["skips"][0]["message"])
        self.assertEqual(self.count(), after_first, "日程总数必须不变（这就是双倍课表事故）")

    def test_duplicate_rows_in_file_are_skipped(self):
        """批内重复：跳过并给出「与第 N 行重复」，不再 400（P0-2 语义变更）。"""
        payload = self.post(_csv(GOOD, GOOD))
        self.assertIsInstance(payload, dict, payload)
        self.assertEqual(payload["imported"], 1)
        self.assertEqual(payload["skipped"], 1)
        self.assertIn("第 2 行", payload["skips"][0]["message"])

    def test_different_room_is_not_duplicate(self):
        """教室不同 → 两条不同的课，绝不能被当成重复跳过（误判 = 静默丢课）。"""
        og.create_object(self.conn, self.org_id, "resource", "教室B")
        self.conn.commit()   # 不提交的话另一条连接写入会 database is locked
        self.post(_csv(GOOD))
        other_room = f"高一1班,张老师,数学,周一,1,2,教室B,{MONDAY},2026-09-20,每周"
        payload = self.post(_csv(other_room))
        self.assertIsInstance(payload, dict, payload)
        self.assertEqual(payload["imported"], 1, "换了教室就是另一节课")
        self.assertEqual(payload["skipped"], 0)

    def test_different_duration_is_not_duplicate(self):
        """连上 2 节 vs 3 节 → 不同的课，不能算重复。"""
        self.post(_csv(GOOD))
        longer = f"高一1班,张老师,数学,周一,1,3,教室A,{MONDAY},2026-09-20,每周"
        payload = self.post(_csv(longer))
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["imported"], 1)

    def test_dry_run_does_not_write_and_still_reports_skips(self):
        self.post(_csv(GOOD))
        before = self.count()
        payload = self.post(_csv(GOOD), dry_run=True)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["imported"], 0)
        self.assertEqual(payload["skipped"], 1, "预演也要如实报「这条会跳过」")
        self.assertEqual(self.count(), before)


class TestBatching(IdempotentCase):
    def test_truncates_instead_of_400(self):
        """超上限：先写前 N 行 + truncated + 「还剩几行」，不是 400。"""
        from server import b_import_common as C

        old = C.MAX_ROWS
        C.MAX_ROWS = 2
        try:
            rows = [
                f"高一1班,张老师,课程{i},周一,{i + 1},1,,,,每周" for i in range(3)
            ]
            payload = self.post(_csv(*rows), dry_run=True)
        finally:
            C.MAX_ROWS = old
        self.assertIsInstance(payload, dict, "超上限不能是 400")
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["total_rows"], 3)
        self.assertIn("还剩 1 行", payload["next_hint"])

    def test_frontend_slices_by_rows(self):
        """前端必须按行切片（1500 行/批），且切片常量要能被断言到。"""
        src = _read("web/app.js")
        self.assertIn("const BATCH_ROWS = 1500", src, "缺少切片常量")
        self.assertIn("function csvBatches(", src, "缺少按行切片函数")
        # 必须按字节切（0x0A 切分），不能先 decode：先 decode 会烧掉 GB18030
        m = re.search(r"function csvBatches\([\s\S]{0,400}", src)
        self.assertIsNotNone(m)
        self.assertIn("10", m.group(0), "必须按 0x0A 字节切行")

    def test_frontend_loop_posts_each_batch(self):
        src = _read("web/app.js")
        self.assertIn("csvBatches(", src)
        self.assertIn("已导入", src, "必须给逐批进度文案")


if __name__ == "__main__":
    unittest.main(verbosity=2)
