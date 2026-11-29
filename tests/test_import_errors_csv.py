"""B1：导入失败行回传（errors_csv）。

运行：python -m unittest discover -s tests -p "test_import_errors_csv.py" -v

钉死四件事：
  1. 400 响应带 `errors_csv`，内容是**出错行原文 + 一列错误说明**，可直接用 Excel 打开；
  2. 只含出错行（成功行不出现），行号按 `line_offset` 换回原文件口径；
  3. 200 响应**不带** `errors_csv`（不给成功路径塞无用的体积）；
  4. 前端「下载错误行」按钮在两条导入路径上都接上了，且 BOM 只在一处补。
"""

from __future__ import annotations

import csv
import io
import json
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
from scheduler.slots import setup_default_slots  # noqa: E402
from server import auth, b_import_common as C, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 15)
HEADER = "班级,教师,课程,星期,开始节次,持续节次,教室,生效起始,生效结束,周次"


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _csv(*rows: str, header: str = HEADER) -> str:
    return "\n".join((header, *rows)) + "\n"


class TestBuildErrorsCsv(unittest.TestCase):
    """纯函数层：列顺序、只含出错行、偏移换算。"""

    HEADER = ["班级", "教师"]
    ROWS = [(2, ["高一1班", "张老师"]), (3, ["高一1班", "李老师"]), (4, ["高一2班", "王老师"])]
    ERRORS = [{"line": 3, "message": "「教师」找不到"}, {"line": 4, "message": "班级不存在"}]

    def parse(self, text: str) -> list[list[str]]:
        return list(csv.reader(io.StringIO(text, newline="")))

    def test_header_and_columns(self):
        rows = self.parse(C.build_errors_csv(self.HEADER, self.ROWS, self.ERRORS))
        self.assertEqual(rows[0], ["原文件行号", "错误说明", "班级", "教师"])
        self.assertEqual(len(rows), 3, "表头 + 两条出错行")

    def test_only_failed_rows_and_reason(self):
        rows = self.parse(C.build_errors_csv(self.HEADER, self.ROWS, self.ERRORS))
        self.assertEqual(rows[1], ["3", "「教师」找不到", "高一1班", "李老师"])
        self.assertEqual(rows[2][0], "4")
        self.assertNotIn("张老师", "".join(rows[1] + rows[2]), "成功行不得出现在错误行文件里")

    def test_line_offset_maps_back_to_original_file(self):
        rows = self.parse(C.build_errors_csv(self.HEADER, self.ROWS, self.ERRORS, line_offset=1500))
        self.assertEqual(rows[1][0], "1503", "批内第 3 行 + 偏移 1500 = 原文件第 1503 行")

    def test_empty_errors_returns_empty(self):
        self.assertEqual(C.build_errors_csv(self.HEADER, self.ROWS, []), "")

    def test_crlf_for_excel(self):
        text = C.build_errors_csv(self.HEADER, self.ROWS, self.ERRORS)
        self.assertIn("\r\n", text, "用 CRLF，Excel 双击才不会把两行并成一行")


class ImportCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "err.csv.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "错误行测试校")
        self.class_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.class_id)
        self.teacher_obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher_obj, "t_err", "pw123456", role="teacher"
        )
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_err", "pw123456", role="admin"
        )
        grant_role(self.conn, self.org_id, self.class_id, self.admin_uid, "own")
        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()
        self._prev = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))
        self.headers = {
            "authorization": "Bearer "
            + auth.issue_token(self.admin_uid, "adm_err", "admin", self.admin_obj)
        }

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()


class TestScheduleImport400(ImportCase):
    def test_400_carries_errors_csv(self):
        from server import api_import

        body = json.dumps({
            "csv": _csv(
                "高一1班,张老师,数学,周一,1",
                "高一1班,不存在的老师,语文,周二,2",
                "不存在的班,张老师,物理,周三,3",
            ),
            "dry_run": True,
        }, ensure_ascii=False).encode("utf-8")
        res = api_import.import_csv("POST", "/api/import/csv", {}, body, self.headers)
        status, payload = res
        self.assertEqual(status, 400)
        self.assertIn("errors_csv", payload, "400 必须带出错行文件")
        self.assertTrue(payload["errors_filename"].endswith(".csv"))

        rows = list(csv.reader(io.StringIO(payload["errors_csv"], newline="")))
        self.assertEqual(rows[0][:2], ["原文件行号", "错误说明"])
        self.assertEqual(len(rows) - 1, len(payload["errors"]), "出错行数 == errors 条数")
        self.assertIn("不存在的老师", rows[1][3], "原列值必须原样保留")
        self.assertTrue(rows[1][1], "错误说明列不能为空")

    def test_line_offset_applied(self):
        from server import api_import

        body = json.dumps({
            "csv": _csv("高一1班,不存在的老师,语文,周二,2"),
            "dry_run": True,
        }, ensure_ascii=False).encode("utf-8")
        status, payload = api_import.import_csv(
            "POST", "/api/import/csv", {"line_offset": ["1500"]}, body, self.headers
        )
        self.assertEqual(status, 400)
        rows = list(csv.reader(io.StringIO(payload["errors_csv"], newline="")))
        self.assertEqual(rows[1][0], "1502")

    def test_200_has_no_errors_csv(self):
        from server import api_import

        body = json.dumps({
            "csv": _csv("高一1班,张老师,数学,周一,1"),
            "dry_run": True,
        }, ensure_ascii=False).encode("utf-8")
        res = api_import.import_csv("POST", "/api/import/csv", {}, body, self.headers)
        self.assertIsInstance(res, dict, res)
        self.assertNotIn("errors_csv", res, "成功路径不该背这个体积")


class TestObjectImport400(ImportCase):
    def test_400_carries_errors_csv(self):
        from server import api_import_objects

        res = api_import_objects.import_objects(
            "POST", "/api/import/objects",
            {"type": ["students"], "dry_run": ["true"], "group": [self.class_id]},
            "姓名,班级\n李小明,不存在的班\n".encode("utf-8"),
            self.headers,
        )
        status, payload = res
        self.assertEqual(status, 400)
        self.assertIn("errors_csv", payload)
        rows = list(csv.reader(io.StringIO(payload["errors_csv"], newline="")))
        self.assertEqual(rows[0], ["原文件行号", "错误说明", "姓名", "班级"])
        self.assertEqual(rows[1][0], "2")
        self.assertIn("不存在的班", rows[1][3])


class TestFrontendWiring(unittest.TestCase):
    def test_single_download_helper(self):
        src = _read("web/app.js")
        self.assertEqual(src.count("function downloadCsv("), 1, "BOM 只能在一处补")
        self.assertEqual(src.count("function appendErrorsCsvButton("), 1)

    def test_both_imports_offer_download(self):
        src = _read("web/app.js")
        self.assertEqual(
            src.count("appendErrorsCsvButton(box, e);"), 2,
            "课表导入与对象导入都要能下载错误行",
        )

    def test_line_offset_sent(self):
        src = _read("web/app.js")
        self.assertIn("url.searchParams.set('line_offset'", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
