"""走班/分层用「班内分组」建模（卡 A1）：导入 → 判定 → 导出 → 学生视角。

核心结论（本文件把它钉死）：**判定引擎一行都不用改。**
    走班课把参与者写成分组（A-1/A-2），两条课同在第 1 节也不冲突 ——
    因为占用是按对象算的，两个分组是不同对象。
    ⛔ 反过来也钉住：全班课与走班课**同节**时必须在学生级报出冲突，不能为了
    「走班不冲突」而漏判 —— 漏判比误判更贵（学生的课表真的撞了，系统说没事）。

本文件钉死的五条（每条都有会红的断言）：
  1. 导入：classes 的「上级」可以写本文件里更靠前的班 → 生成分组；students 的
     「班级」可以填分组名 → 学生挂到分组下
     → TestImport.test_group_nesting
  2. 冲突：两条走班课同节 = 0；全班课与走班课同节 > 0
     → TestEngine.test_walking_no_conflict / test_class_level_overlap_is_caught
  3. 导出：按班导出**含全部下级分组**，班级列写被请求的那个班（不是「A-1组」）
     → TestExport.test_class_export_includes_subgroups
  4. 导出组织口径：不替用户猜哪层是「班」，分组名字原样出现（不静默并入）
     → TestExport.test_org_scope_keeps_group_name
  5. 学生视角：学生只看到自己那节课
     → TestStudentView.test_student_sees_own_course

⛔ 不打网络：直接调 handler / 内核（与 test_import_objects 同范式），断网也能跑。
"""

from __future__ import annotations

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
from scheduler.occupancy import create_term, scan  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402
from server import auth, b_export_kernels as EX, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 15)
TERM_FROM, TERM_TO = "2026-09-07", "2027-01-17"
WEEK_MONDAY = date(2026, 9, 7)
WEEK_END = date(2026, 9, 13)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class WalkClassCase(unittest.TestCase):
    """底座：临时库 + 年级/两班/四个分组 + 学生 + 学期 + 作息。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "walkclass.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "走班测试校")
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_wc", "pw123456", role="admin"
        )
        self._prev_cfg = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))
        self.headers = {
            "authorization": "Bearer "
            + auth.issue_token(self.admin_uid, "adm_wk", "admin", self.admin_obj)
        }

    def tearDown(self):
        if self._prev_cfg is not None:
            config.set_current_config(self._prev_cfg)
        self.conn.close()
        self.tmp.cleanup()

    # -- 工具 --------------------------------------------------------------

    def import_objects(self, object_type: str, csv_text: str):
        from server import api_import_objects

        query = {"type": [object_type], "dry_run": ["false"], "group": [self.root_id]}
        return api_import_objects.import_objects(
            "POST", "/api/import/objects", query, csv_text.encode("utf-8"), self.headers
        )

    def setup_term_and_slots(self):
        create_term(self.conn, self.org_id, "2026 秋季学期", TERM_FROM, TERM_TO)
        setup_default_slots(self.conn, self.org_id, periods_per_day=10, days=7)
        self.conn.commit()

    def gid(self, name: str) -> str:
        rows = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND kind = 'group' AND name = ?",
            (self.org_id, name),
        ).fetchall()
        self.assertEqual(len(rows), 1, f"组「{name}」应恰好一个，实际 {len(rows)}")
        return rows[0]["id"]

    def add_course(self, title: str, targets: list[str], mask: int, teacher_name: str) -> str:
        row = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND kind = 'user' AND name = ?",
            (self.org_id, teacher_name),
        ).fetchone()
        self.assertIsNotNone(row, f"教师「{teacher_name}」应先存在")
        return create_periodic(
            self.conn,
            NewSchedule(
                title=title,
                org_id=self.org_id,
                participants={"target": targets, "teacher": [row["id"]]},
            ),
            slot_bitmap=mask,
            week_parity=0,
            valid_from=TERM_FROM,
            valid_to=TERM_TO,
        )

    def conflicts(self) -> int:
        cfg = load_slot_config(self.conn, self.org_id)
        return len(scan(self.conn, self.org_id, WEEK_MONDAY, WEEK_END, cfg=cfg).conflicts)

    def build_school(self):
        """年级 → A班/B班 → 各两个分组；学生挂分组；两位老师。"""
        self.setup_term_and_slots()
        payload = self.import_objects(
            "classes",
            "名称,上级\n"
            "高一年级,\n"
            "A班,高一年级\n"
            "A-1组,A班\n"
            "A-2组,A班\n"
            "B班,高一年级\n"
            "B-1组,B班\n",
        )
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["created"], 6)

        students = self.import_objects(
            "students",
            "姓名,班级\n"
            "学生甲,A-1组\n"
            "学生乙,A-1组\n"
            "学生丙,A-2组\n"
            "学生丁,A-2组\n"
            "学生戊,B-1组\n",
        )
        self.assertTrue(students["ok"], students)
        self.assertEqual(students["created"], 5)

        for name in ("数学老师", "英语老师", "语文老师", "化学老师"):
            og.create_object(self.conn, self.org_id, "user", name)
        self.conn.commit()


# ---------------------------------------------------------------------------
# 1. 导入：班内分组
# ---------------------------------------------------------------------------


class TestImport(WalkClassCase):
    def test_group_nesting(self):
        """classes 的「上级」能写本文件的班；students 的「班级」能填分组名。"""
        self.build_school()
        grade, a, a1, a2 = self.gid("高一年级"), self.gid("A班"), self.gid("A-1组"), self.gid("A-2组")
        self.assertTrue(self.is_parent(grade, a), "A班 应挂在 高一年级 下")
        self.assertTrue(self.is_parent(a, a1), "A-1组 应挂在 A班 下（分组的上级是班）")
        self.assertTrue(self.is_parent(a, a2))

        # 学生必须挂在分组下（不是班）
        rows = self.conn.execute(
            "SELECT o.name AS name FROM object_edges e JOIN objects o ON o.id = e.descendant_id"
            " WHERE e.ancestor_id = ? AND o.kind = 'user' ORDER BY o.name",
            (a1,),
        ).fetchall()
        self.assertEqual({r["name"] for r in rows}, {"学生甲", "学生乙"})

    def is_parent(self, parent_id: str, child_id: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM object_edges WHERE ancestor_id = ? AND descendant_id = ?"
                " AND depth = 1",
                (parent_id, child_id),
            ).fetchone()
            is not None
        )


# ---------------------------------------------------------------------------
# 2. 判定引擎：走班不冲突，但同节的全班课必须报
# ---------------------------------------------------------------------------


class TestEngine(WalkClassCase):
    def test_walking_no_conflict(self):
        """A-1 数学 + A-2 英语同在第 1 节 → 0 冲突（判定引擎零改动）。"""
        self.build_school()
        self.add_course("数学", [self.gid("A-1组")], bit(1, 1), "数学老师")
        self.add_course("英语", [self.gid("A-2组")], bit(1, 1), "英语老师")
        self.assertEqual(self.conflicts(), 0, "两个分组是不同对象，同节不该算冲突")

    def test_class_level_overlap_is_caught(self):
        """全班课与走班课同节 → 必须在学生级报出冲突（漏判比误判更贵）。"""
        self.build_school()
        self.add_course("数学", [self.gid("A-1组")], bit(1, 1), "数学老师")
        self.add_course("英语", [self.gid("A-2组")], bit(1, 1), "英语老师")
        self.add_course("化学", [self.gid("A班")], bit(1, 1), "化学老师")
        self.assertGreater(self.conflicts(), 0, "全班课占满 A班，A-1/A-2 的学生真的撞车了")

    def test_class_level_other_period_no_conflict(self):
        """全班课在别的节次 → 仍 0 冲突（不误判）。"""
        self.build_school()
        self.add_course("数学", [self.gid("A-1组")], bit(1, 1), "数学老师")
        self.add_course("英语", [self.gid("A-2组")], bit(1, 1), "英语老师")
        self.add_course("语文", [self.gid("A班")], bit(1, 2), "语文老师")
        self.assertEqual(self.conflicts(), 0)


# ---------------------------------------------------------------------------
# 3. 导出：按班含下级分组
# ---------------------------------------------------------------------------


class TestExport(WalkClassCase):
    def setUp(self):
        super().setUp()
        self.build_school()
        self.add_course("数学", [self.gid("A-1组")], bit(1, 1), "数学老师")
        self.add_course("英语", [self.gid("A-2组")], bit(1, 1), "英语老师")

    def test_class_export_includes_subgroups(self):
        """按班导出必须含走班课，且班级列写「A班」而不是「A-1组」。"""
        rows = EX.collect_rows(self.conn, self.org_id, WEEK_MONDAY, self.gid("A班"))
        self.assertEqual(len(rows), 2, f"两条走班课都要在 A班 的导出里，实际 {len(rows)}")
        self.assertEqual({r["title"] for r in rows}, {"数学", "英语"})
        self.assertEqual(
            {r["class_name"] for r in rows}, {"A班"}, "班级列只允许一个班名（可排序/可透视）"
        )

    def test_grade_export_includes_both_classes(self):
        """按年级导出 = 全下级（两班都在）。"""
        self.add_course("语文", [self.gid("B班")], bit(1, 3), "语文老师")
        rows = EX.collect_rows(self.conn, self.org_id, WEEK_MONDAY, self.gid("高一年级"))
        self.assertEqual(len(rows), 3)

    def test_org_scope_keeps_group_name(self):
        """组织口径不替用户猜哪层是「班」：分组名原样出现，不静默并入某个班。"""
        rows = EX.collect_rows(self.conn, self.org_id, WEEK_MONDAY, None)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["class_name"] for r in rows}, {"A-1组", "A-2组"})

    def test_other_class_not_polluted(self):
        """🔴 导出 A班 不能把 B班 的课带出来（闭包边界）。"""
        self.add_course("语文", [self.gid("B班")], bit(1, 3), "语文老师")
        rows = EX.collect_rows(self.conn, self.org_id, WEEK_MONDAY, self.gid("A班"))
        self.assertEqual({r["title"] for r in rows}, {"数学", "英语"})

    def test_csv_class_column_is_class_name(self):
        """CSV 落盘后班级列同样是班名（不是分组名）。"""
        rows = EX.collect_rows(self.conn, self.org_id, WEEK_MONDAY, self.gid("A班"))
        text = EX.rows_to_csv(rows)
        self.assertIn("A班", text)
        self.assertNotIn("A-1组", text)


# ---------------------------------------------------------------------------
# 4. 学生视角
# ---------------------------------------------------------------------------


class TestStudentView(WalkClassCase):
    def test_student_sees_own_course(self):
        """学生甲（A-1组）只看得到数学，看不到 A-2 的英语。"""
        self.build_school()
        self.add_course("数学", [self.gid("A-1组")], bit(1, 1), "数学老师")
        self.add_course("英语", [self.gid("A-2组")], bit(1, 1), "英语老师")
        stu = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND kind = 'user' AND name = '学生甲'",
            (self.org_id,),
        ).fetchone()["id"]

        from server import api_schedules

        detail = api_schedules._detail(self.conn, self.org_id, stu, WEEK_MONDAY)
        titles = [
            s["title"] for cell in detail["cells"] for s in cell["schedules"]
        ]
        self.assertEqual(titles, ["数学"], f"学生甲只该看到自己那节，实际 {titles}")

    def test_group_visible_to_class_teacher(self):
        """班教师（非管理员）的组列表里能看到分组 —— 否则切组下拉选不到走班组。"""
        self.build_school()
        t = self.conn.execute(
            "SELECT id FROM objects WHERE org_id = ? AND kind = 'user' AND name = '数学老师'",
            (self.org_id,),
        ).fetchone()["id"]
        tid = og.create_user(self.conn, t, "t_math_wc", "pw123456", role="teacher")
        grant_role(self.conn, self.org_id, self.gid("A班"), tid, "own")
        self.conn.commit()

        headers = {
            "authorization": "Bearer "
            + auth.issue_token(tid, "t_math_wc", "teacher", t)
        }
        from server import api_groups

        groups = api_groups.list_groups(
            "GET", "/api/groups", {}, b"", headers, context=None
        )
        names = {g["name"] for g in groups}
        self.assertIn("A-1组", names, "授权的班之下的分组必须可见（授权沿祖先链继承）")
        self.assertIn("A-2组", names)


# ---------------------------------------------------------------------------
# 5. 契约文档（三件套里的第三件）
# ---------------------------------------------------------------------------


class TestDocs(unittest.TestCase):
    def test_contract_mentions_subgroup(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("分组的上级是班", doc)
        self.assertIn("全部下级", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
