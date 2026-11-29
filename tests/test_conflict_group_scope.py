"""按组收窄冲突清单 v2（卡 P1-3 返工，2026-11-29）。

运行：python -m unittest discover -s tests -p "test_conflict_group_scope.py" -v

为什么返工（v1 的实测缺陷）：
  v1 的判据是「冲突任一侧日程与该组有关」。而「全年级大会」的参与者就是 3 个班，
  对每个班都成立 → 切到 1 班看到的数字与全校一模一样（raw 23 / 聚合 3），
  条目里还混着「学生2-04」这种别班对象。数字对、内容是错的，比不筛更糟。

v2 判据（本文件钉死）：
  1. 只保留「冲突的**对象侧**（a/b 的 object_id）落在该组闭包内」的原始冲突；
  2. 教师冲突单列保留（教师不挂 object_edges，只走 group_roles），不许直接丢；
  3. 代表对象优先从闭包里选（否则全年级大会那条会抽到别班学生）；
  4. 跨组条目附 `scope_hint`，不许默默保留；
  5. 不带 group → 响应键与改动前逐字一致（test_server_api 冻结了那四个键）。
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
from scheduler.occupancy import create_term  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, setup_default_slots  # noqa: E402
from server import auth, b3_kernels as K, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 15)          # 周二 → 本周窗口 2026-09-14 ~ 2026-09-20


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _pairs(items) -> set[tuple[str, str]]:
    return {tuple(sorted((it["a"]["schedule_id"], it["b"]["schedule_id"]))) for it in items}


class ScopeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "scope2.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "收窄测试校")
        self.a_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        self.b_id = og.create_object(self.conn, self.org_id, "group", "高一2班")
        self.c_id = og.create_object(self.conn, self.org_id, "group", "高一3班")
        for gid in (self.a_id, self.b_id, self.c_id):
            og.add_edge(self.conn, self.root_id, gid)

        self.t_obj = og.create_object(self.conn, self.org_id, "user", "张老师")   # 1 班 + 2 班
        self.u_obj = og.create_object(self.conn, self.org_id, "user", "李老师")   # 只 1 班
        self.v_obj = og.create_object(self.conn, self.org_id, "user", "王老师")   # 只 3 班
        for obj in (self.t_obj, self.u_obj, self.v_obj):
            og.create_user(self.conn, obj, "login_" + obj[-6:], "pw123456", role="teacher")

        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_scope2", "pw123456", role="admin"
        )
        grant_role(self.conn, self.org_id, self.a_id, self.admin_uid, "own")

        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()

        self._prev_cfg = config._current
        self.cfg = ServerConfig(today=TODAY, db_path=self.db_path)
        config.set_current_config(self.cfg)

    def tearDown(self):
        if self._prev_cfg is not None:
            config.set_current_config(self._prev_cfg)
        self.conn.close()
        self.tmp.cleanup()

    def add(self, title, targets, teacher, mask, resources=None):
        sid = create_periodic(
            self.conn,
            NewSchedule(title=title, org_id=self.org_id, created_by=None,
                        participants={"target": targets,
                                      **({"teacher": [teacher]} if teacher else {})},
                        resources=resources or []),
            slot_bitmap=mask, week_parity=0,
            valid_from="2026-09-07", valid_to="2026-10-31",
        )
        self.conn.commit()
        return sid

    def payload(self, group_id=None):
        return K.conflict_payload(self.conn, self.org_id, self.cfg, group_id=group_id)


class TestGroupScope(ScopeCase):
    """基础场景：1 班内部撞车、教师跨班被占、3 班自成一对。"""

    def setUp(self):
        super().setUp()
        self.s1 = self.add("数学", [self.a_id], self.t_obj, bit(1, 1) | bit(1, 2))
        self.s2 = self.add("语文", [self.a_id], self.u_obj, bit(1, 2) | bit(1, 3))
        self.s3 = self.add("物理", [self.b_id], self.t_obj, bit(1, 2) | bit(1, 3))
        self.s4 = self.add("化学", [self.c_id], self.v_obj, bit(2, 1))
        self.s5 = self.add("生物", [self.c_id], self.v_obj, bit(2, 1))

    def test_org_scope_unchanged(self):
        payload = self.payload(None)
        self.assertEqual(
            set(payload.keys()), {"count", "raw_count", "window", "items"},
            "不传 group 时不得新增字段（test_server_api 冻结了这四个键）",
        )
        self.assertEqual(
            _pairs(payload["items"]),
            {tuple(sorted((self.s1, self.s2))),
             tuple(sorted((self.s1, self.s3))),
             tuple(sorted((self.s4, self.s5)))},
        )
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["raw_count"], 4, "3 班那一对撞在班级与教师两个对象上")

    def test_group_a_excludes_other_classes(self):
        payload = self.payload(self.a_id)
        self.assertEqual(payload["scope"], "group")
        self.assertEqual(
            _pairs(payload["items"]),
            {tuple(sorted((self.s1, self.s2))), tuple(sorted((self.s1, self.s3)))},
            "1 班要看到自己的冲突与「老师被 2 班占用」，看不到 3 班的",
        )
        # 🔴 本条是 v1 的实测缺陷：代表对象绝不能抽到别班
        for item in payload["items"]:
            self.assertIn(item["a"]["object_id"], self._closure_of_a() | {self.t_obj}, item)
            self.assertIn(item["b"]["object_id"], self._closure_of_a() | {self.t_obj}, item)

    def _closure_of_a(self) -> set[str]:
        rows = self.conn.execute(
            "SELECT descendant_id FROM object_edges WHERE ancestor_id = ?", (self.a_id,)
        ).fetchall()
        return {r["descendant_id"] for r in rows} | {self.a_id}

    def test_teacher_conflict_kept_with_hint(self):
        payload = self.payload(self.a_id)
        teacher_items = [
            it for it in payload["items"] if it["object_id"] == self.t_obj
        ]
        self.assertEqual(len(teacher_items), 1, "教师冲突必须单列保留，不许直接丢")
        hint = teacher_items[0].get("scope_hint")
        self.assertIsNotNone(hint, "跨组条目必须写明原因，不许默默保留")
        self.assertTrue(hint["cross_group"])
        self.assertIn("教师", hint["reason"])

    def test_group_c_only_own(self):
        payload = self.payload(self.c_id)
        self.assertEqual(_pairs(payload["items"]), {tuple(sorted((self.s4, self.s5)))})
        for item in payload["items"]:
            self.assertEqual(item["object_id"], self.c_id)

    def test_no_hint_for_pure_intra_group_conflict(self):
        """完全在本组内的冲突不该挂 scope_hint（否则提示变噪声）。"""
        payload = self.payload(self.a_id)
        intra = [it for it in payload["items"] if it["object_id"] == self.a_id]
        self.assertTrue(intra)
        for item in intra:
            self.assertNotIn("scope_hint", item)


class TestOrgLevelActivity(ScopeCase):
    """全年级大会：三个班都是参与者 —— v1 在这一场景下完全失效。"""

    def setUp(self):
        super().setUp()
        # 年级大会：参与者 = 3 个班（不指定教师），周一第 2 节
        self.meeting = self.add("年级大会", [self.a_id, self.b_id, self.c_id], None, bit(1, 2))
        # 三个班各自在同一节都有自己的课 → 每个班都与大会撞一次
        self.lesson_a = self.add("数学", [self.a_id], self.t_obj, bit(1, 2))
        self.lesson_b = self.add("语文", [self.b_id], self.u_obj, bit(1, 2))
        self.lesson_c = self.add("物理", [self.c_id], self.v_obj, bit(1, 2))

    def test_each_group_sees_its_own_object(self):
        for gid, name in ((self.a_id, "高一1班"), (self.b_id, "高一2班"), (self.c_id, "高一3班")):
            payload = self.payload(gid)
            self.assertEqual(payload["count"], 1, f"{name} 应看到 1 组冲突")
            item = payload["items"][0]
            self.assertEqual(
                item["object_id"], gid,
                f"{name} 的代表对象必须是本组自己，不能抽到别班",
            )
            hint = item.get("scope_hint")
            self.assertIsNotNone(hint, f"{name} 这条来自含其他组的日程，必须带原因")
            self.assertTrue(hint["cross_group"])

    def test_group_counts_differ_from_org(self):
        org = self.payload(None)
        a = self.payload(self.a_id)
        self.assertEqual(org["raw_count"], 3, "组织口径：3 个班各一条原始冲突")
        self.assertEqual(a["raw_count"], 1, "1 班口径：只有本班那一条")


class TestHandlerAndContract(ScopeCase):
    def test_handler_passes_raw_group(self):
        from server import api_conflicts

        self.add("数学", [self.a_id], self.t_obj, bit(1, 1))
        self.add("语文", [self.a_id], self.u_obj, bit(1, 1))
        headers = {"authorization": "Bearer "
                   + auth.issue_token(self.admin_uid, "adm_scope2", "admin", self.admin_obj)}
        narrow = api_conflicts.list_conflicts(
            "GET", "/api/conflicts", {"group": [self.a_id]}, b"", headers
        )
        self.assertEqual(narrow["scope"], "group")
        wide = api_conflicts.list_conflicts("GET", "/api/conflicts", {}, b"", headers)
        self.assertNotIn("scope", wide, "不带 group 不附口径标记")
        self.assertGreaterEqual(wide["count"], narrow["count"])

    def test_cross_org_group_is_403(self):
        from server import api_conflicts
        from server.http_api import ApiError

        org2, root2 = og.create_organization(self.conn, "别的学校")
        other = og.create_object(self.conn, org2, "group", "高二1班")
        og.add_edge(self.conn, root2, other)
        self.conn.commit()
        headers = {"authorization": "Bearer "
                   + auth.issue_token(self.admin_uid, "adm_scope2", "admin", self.admin_obj)}
        with self.assertRaises(ApiError) as ctx:
            api_conflicts.list_conflicts(
                "GET", "/api/conflicts", {"group": [other]}, b"", headers
            )
        self.assertEqual(ctx.exception.status, 403, "跨组织是 403，不是空列表")

    def test_contract_doc_documents_numbers(self):
        """A2：文档里要能查到三个典型输入的期望值。"""
        doc = _read("docs/07-API契约.md")
        for token in ("scope_hint", "raw_count", "按组收窄", "年级大会"):
            self.assertIn(token, doc, f"契约 §5 缺少 {token} 的口径说明")


if __name__ == "__main__":
    unittest.main(verbosity=2)
