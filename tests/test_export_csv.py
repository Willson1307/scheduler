"""B3：课表导出 CSV + 打印视图。

运行：python -m unittest discover -s tests -p "test_export_csv.py" -v

钉死的（都是队长 2026-11-29 的裁定）：
  1. **一行 = 一个 (日期, 节次, 班级)**；`班级` 列只允许一个班名；
  2. 年级大会（参与者 3 个班）→ 3 个班各出现 1 行，不是一行塞三个班；
  3. 每个班导出的行数 = 该班本周课时数；
  4. 教师 / 教室列不能空（空说明走了 grid/titles 那条错路）；
  5. 权限：跨组织 403；`object_id` 不许指向别组织的班（404）、不许指向非班级（400）。
"""

from __future__ import annotations

import csv
import io
import os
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
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, setup_default_slots  # noqa: E402
from server import auth, b_export_kernels as E, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 15)
MONDAY = date(2026, 9, 14)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class ExportCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "export.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "导出测试校")
        self.a = og.create_object(self.conn, self.org_id, "group", "高一1班")
        self.b = og.create_object(self.conn, self.org_id, "group", "高一2班")
        self.c = og.create_object(self.conn, self.org_id, "group", "高一3班")
        for gid in (self.a, self.b, self.c):
            og.add_edge(self.conn, self.root_id, gid)
        self.teacher = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher, "t_exp", "pw123456", role="teacher"
        )
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_exp", "pw123456", role="admin"
        )
        grant_role(self.conn, self.org_id, self.a, self.teacher_uid, "own")
        self.room = og.create_object(self.conn, self.org_id, "resource", "教室A")
        og.add_edge(self.conn, self.root_id, self.room)

        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()

        self._prev = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))
        self.headers = {
            "authorization": "Bearer "
            + auth.issue_token(self.admin_uid, "adm_exp", "admin", self.admin_obj)
        }

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    def add(self, title, targets, teacher, mask):
        sid = create_periodic(
            self.conn,
            NewSchedule(title=title, org_id=self.org_id, created_by=None,
                        participants={"target": targets, "teacher": [teacher]},
                        resources=[self.room]),
            slot_bitmap=mask, week_parity=0,
            valid_from="2026-09-07", valid_to="2026-10-31",
        )
        self.conn.commit()
        return sid

    def get(self, query):
        from server import api_export

        return api_export.export_schedules("GET", "/api/export/schedules", query, b"", self.headers)


class TestRows(ExportCase):
    def test_one_row_per_class_per_period(self):
        self.add("数学", [self.a], self.teacher, bit(1, 1) | bit(1, 2))
        rows = E.collect_rows(self.conn, self.org_id, MONDAY)
        self.assertEqual(len(rows), 2, "一个班 × 两个节次 = 两行")
        self.assertEqual({r["class_name"] for r in rows}, {"高一1班"})
        self.assertEqual(sorted(r["idx"] for r in rows), [1, 2])

    def test_teacher_and_room_never_empty(self):
        """空说明走了 grid/titles 那条错路（那里没有教师/教室）。"""
        self.add("数学", [self.a], self.teacher, bit(1, 1))
        rows = E.collect_rows(self.conn, self.org_id, MONDAY)
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r["teacher"], "张老师")
            self.assertEqual(r["room"], "教室A")

    def test_org_wide_activity_splits_per_class(self):
        """年级大会：3 个班各一行，班级列只有一个班名。"""
        sid = self.add("年级大会", [self.a, self.b, self.c], self.teacher, bit(1, 3))
        rows = [r for r in E.collect_rows(self.conn, self.org_id, MONDAY) if r["title"] == "年级大会"]
        self.assertEqual(len(rows), 3, "三个班 → 三行")
        self.assertEqual(sorted(r["class_name"] for r in rows), ["高一1班", "高一2班", "高一3班"])
        for r in rows:
            self.assertNotIn("、", r["class_name"], "班级列只允许一个班名")
        self.assertTrue(sid)

    def test_class_filter(self):
        self.add("数学", [self.a], self.teacher, bit(1, 1))
        self.add("语文", [self.b], self.teacher, bit(1, 2))
        rows = E.collect_rows(self.conn, self.org_id, MONDAY, class_id=self.a)
        self.assertEqual({r["class_name"] for r in rows}, {"高一1班"})

    def test_row_count_equals_periods(self):
        """判据：每个班导出的行数 = 该班本周课时数。"""
        self.add("数学", [self.a], self.teacher, bit(1, 1) | bit(1, 2) | bit(2, 1))
        rows = E.collect_rows(self.conn, self.org_id, MONDAY)
        self.assertEqual(len(rows), 3)


class TestCsv(ExportCase):
    def test_header_and_values(self):
        self.add("数学", [self.a], self.teacher, bit(1, 1))
        text = E.rows_to_csv(E.collect_rows(self.conn, self.org_id, MONDAY))
        rows = list(csv.reader(io.StringIO(text, newline="")))
        self.assertEqual(rows[0], list(E.CSV_HEADER))
        self.assertEqual(rows[1][0], "2026-09-14")
        self.assertEqual(rows[1][1], "周一")
        self.assertEqual(rows[1][2], "1")
        self.assertEqual(rows[1][3], "高一1班")
        self.assertEqual(rows[1][4], "数学")
        self.assertIn("\r\n", text, "CRLF：Excel 双击不乱行")


class TestEndpoint(ExportCase):
    def test_csv_payload(self):
        self.add("数学", [self.a], self.teacher, bit(1, 1))
        res = self.get({"group": [self.a], "format": ["csv"], "week": ["2026-09-16"]})
        self.assertTrue(res["ok"])
        self.assertTrue(res["filename"].endswith(".csv"))
        self.assertEqual(res["encoding"], "utf-8-sig")
        self.assertEqual(res["count"], 1)
        self.assertIn("高一1班", res["content"])

    def test_print_payload_groups_by_class(self):
        self.add("数学", [self.a], self.teacher, bit(1, 1))
        self.add("语文", [self.b], self.teacher, bit(1, 2))
        res = self.get({"group": [self.root_id], "format": ["print"]})
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["classes"]), 2, "一页一班")
        self.assertTrue(res["periods"], "打印表头要有时段")
        self.assertEqual(res["week"]["from"], "2026-09-14")

    def test_bad_format_400(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.get({"group": [self.a], "format": ["pdf"]})
        self.assertEqual(ctx.exception.status, 400)

    def test_bad_week_400(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.get({"group": [self.a], "week": ["20260914"]})
        self.assertEqual(ctx.exception.status, 400)

    def test_object_id_must_be_class(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.get({"group": [self.a], "object_id": [self.teacher]})
        self.assertEqual(ctx.exception.status, 400)

    def test_object_id_from_other_org_404(self):
        from server.http_api import ApiError

        org2, root2 = og.create_organization(self.conn, "别的学校")
        other = og.create_object(self.conn, org2, "group", "高二1班")
        og.add_edge(self.conn, root2, other)
        self.conn.commit()
        with self.assertRaises(ApiError) as ctx:
            self.get({"group": [self.a], "object_id": [other]})
        self.assertEqual(ctx.exception.status, 404)

    def test_cross_org_group_403(self):
        from server.http_api import ApiError

        org2, root2 = og.create_organization(self.conn, "别的学校")
        other = og.create_object(self.conn, org2, "group", "高二1班")
        og.add_edge(self.conn, root2, other)
        self.conn.commit()
        with self.assertRaises(ApiError) as ctx:
            self.get({"group": [other]})
        self.assertEqual(ctx.exception.status, 403)


class TestFrontendAndDocs(unittest.TestCase):
    def test_buttons_and_print_root(self):
        html = _read("web/index.html")
        for node in ('id="exportBtn"', 'id="printBtn"', 'id="printRoot"'):
            self.assertIn(node, html)

    def test_print_css_is_offline(self):
        html = _read("web/index.html")
        start = html.index("@media print")
        block = html[start:start + 1400]
        self.assertIn("@page", block, "A4 打印必须声明 page")
        self.assertNotIn("http", block, "打印样式禁止外链（断网也要能打）")
        self.assertNotIn("@import", block)

    def test_js_uses_textcontent_only(self):
        src = _read("web/app.js")
        self.assertIn("function exportSchedules(", src)
        self.assertIn("function printSchedules(", src)
        self.assertIn("function renderPrintRoot(", src)
        self.assertNotIn("innerHTML", src[src.index("function renderPrintRoot("):src.index("function printSchedules(")])

    def test_doc_section(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("## 18. GET /api/export/schedules", doc)
        self.assertIn("一行 = 一个 (日期, 节次, 班级)", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
