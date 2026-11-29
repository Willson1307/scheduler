"""按组收窄冲突清单（卡 P1-3）。

运行：python -m unittest discover -s tests -p "test_conflict_group_scope.py" -v

为什么要有（真实抱怨）：
  切组只做了授权校验，扫描仍是「组织 + 一周」口径 —— 跨组任课教师切到 1 班，
  屏幕上还挂着一堆 2 班、3 班的冲突，且没有任何提示说明那是别人的。
  这不算「数据错」，但会让老师以为「我的课也有问题」，从而不信任整个页面。

本文件钉死三件事：
  1. 切到某组后，只剩与该组有关的冲突（按**日程侧**判定，不只看冲突的 object_id）
     → TestGroupScope.test_group_scope_keeps_related_only
  2. 🔴 只发生在教师身上的冲突不能漏（教师不挂 object_edges）
     → TestGroupScope.test_teacher_only_conflict_is_kept_for_the_class
  3. 不传 group → 行为与改动前逐字一致（组织口径）
     → TestGroupScope.test_org_scope_unchanged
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
MONDAY = "2026-09-14"


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _pairs(items) -> set[tuple[str, str]]:
    """把冲突条目归一成「无序日程对」集合，便于逐字比对。"""
    out = set()
    for it in items:
        a = it["a"]["schedule_id"]
        b = it["b"]["schedule_id"]
        out.add(tuple(sorted((a, b))))
    return out


class GroupScopeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "scope.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "收窄测试校")
        self.a_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        self.b_id = og.create_object(self.conn, self.org_id, "group", "高一2班")
        self.c_id = og.create_object(self.conn, self.org_id, "group", "高一3班")
        for gid in (self.a_id, self.b_id, self.c_id):
            og.add_edge(self.conn, self.root_id, gid)

        # 教师 T 跨班任教（1 班与 2 班）；教师 U 只在 1 班；教师 V 只在 3 班
        self.t_obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.u_obj = og.create_object(self.conn, self.org_id, "user", "李老师")
        self.v_obj = og.create_object(self.conn, self.org_id, "user", "王老师")
        for obj in (self.t_obj, self.u_obj, self.v_obj):
            og.create_user(self.conn, obj, "login_" + obj[-6:], "pw123456", role="teacher")

        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_scope", "pw123456", role="admin"
        )
        grant_role(self.conn, self.org_id, self.a_id, self.admin_uid, "own")

        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")

        def add(title, target, teacher, mask):
            sid = create_periodic(
                self.conn,
                NewSchedule(title=title, org_id=self.org_id, created_by=None,
                            participants={"target": [target], "teacher": [teacher]},
                            resources=[]),
                slot_bitmap=mask, week_parity=0,
                valid_from="2026-09-07", valid_to="2026-10-31",
            )
            return sid

        # 1 班内部撞车（周一第 2 节）：S1 与 S2
        self.s1 = add("数学", self.a_id, self.t_obj, bit(1, 1) | bit(1, 2))
        self.s2 = add("语文", self.a_id, self.u_obj, bit(1, 2) | bit(1, 3))
        # 教师 T 被 2 班占用（周一第 2 节）：与 S1 在**教师**身上撞
        self.s3 = add("物理", self.b_id, self.t_obj, bit(1, 2) | bit(1, 3))
        # 3 班自成一对，与 1 班毫无关系
        self.s4 = add("化学", self.c_id, self.v_obj, bit(2, 1))
        self.s5 = add("生物", self.c_id, self.v_obj, bit(2, 1))

        self.conn.commit()
        self._prev_cfg = config._current
        self.cfg = ServerConfig(today=TODAY, db_path=self.db_path)
        config.set_current_config(self.cfg)

    def tearDown(self):
        if self._prev_cfg is not None:
            config.set_current_config(self._prev_cfg)
        self.conn.close()
        self.tmp.cleanup()

    def payload(self, group_id=None):
        return K.conflict_payload(self.conn, self.org_id, self.cfg, group_id=group_id)


class TestGroupScope(GroupScopeCase):
    def test_org_scope_unchanged(self):
        """不传 group → 组织口径：三对冲突全在，响应键与改动前逐字一致。"""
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
        self.assertEqual(payload["count"], 3, "三对日程各聚合成一条")
        # 3 班那一对同时撞在「班级 C」与「教师 V」两个对象上 → 原始 4 条
        self.assertEqual(payload["raw_count"], 4)

    def test_group_scope_keeps_related_only(self):
        payload = self.payload(self.a_id)
        self.assertEqual(payload["scope"], "group")
        self.assertEqual(payload["group_id"], self.a_id)
        self.assertEqual(
            _pairs(payload["items"]),
            {tuple(sorted((self.s1, self.s2))), tuple(sorted((self.s1, self.s3)))},
            "1 班要看到自己的冲突，也要看到「本班老师被 2 班占用」，但看不到 3 班的",
        )
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["raw_count"], 2)

    def test_group_scope_b_only_teacher_conflict(self):
        """2 班：只有「张老师被 1 班占用」这一对，看不到 1 班内部与 3 班的。"""
        payload = self.payload(self.b_id)
        self.assertEqual(_pairs(payload["items"]),
                         {tuple(sorted((self.s1, self.s3)))})

    def test_group_scope_c_only_own(self):
        payload = self.payload(self.c_id)
        self.assertEqual(_pairs(payload["items"]),
                         {tuple(sorted((self.s4, self.s5)))})

    def test_teacher_only_conflict_is_kept_for_the_class(self):
        """🔴 教师不挂 object_edges：只看冲突的 object_id 会把这一对滤掉。"""
        payload = self.payload(self.b_id)
        pairs = _pairs(payload["items"])
        self.assertIn(tuple(sorted((self.s1, self.s3))), pairs,
                      "教师冲突必须按「日程相关」保留，不能因为教师不在班级下就丢掉")


class TestHandlerAndContract(GroupScopeCase):
    def test_handler_uses_raw_group(self):
        """/api/conflicts 传 group → 收窄；不传 → 组织口径（逐字兼容）。"""
        from server import api_conflicts

        headers = {"authorization": "Bearer "
                   + auth.issue_token(self.admin_uid, "adm_scope", "admin", self.admin_obj)}
        narrow = api_conflicts.list_conflicts(
            "GET", "/api/conflicts", {"group": [self.a_id]}, b"", headers
        )
        self.assertEqual(narrow["scope"], "group")
        wide = api_conflicts.list_conflicts("GET", "/api/conflicts", {}, b"", headers)
        self.assertNotIn("scope", wide, "不带 group 不附口径标记")
        self.assertGreater(wide["count"], narrow["count"])

    def test_cross_org_group_is_403(self):
        from server import api_conflicts
        from server.http_api import ApiError

        org2, root2 = og.create_organization(self.conn, "别的学校")
        other = og.create_object(self.conn, org2, "group", "高二1班")
        og.add_edge(self.conn, root2, other)
        self.conn.commit()
        headers = {"authorization": "Bearer "
                   + auth.issue_token(self.admin_uid, "adm_scope", "admin", self.admin_obj)}
        with self.assertRaises(ApiError) as ctx:
            api_conflicts.list_conflicts(
                "GET", "/api/conflicts", {"group": [other]}, b"", headers
            )
        self.assertEqual(ctx.exception.status, 403, "跨组织是 403，不是空列表")

    def test_contract_doc_mentions_scope(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("按组收窄", doc)
        self.assertIn('"scope"', doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
