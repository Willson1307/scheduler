"""D1b：审批扩展第二类 —— 换教师（teacher_id）。

运行：python -m unittest discover -s tests -p "test_approval_teacher_swap.py" -v

判据（队长 2026-11-29 定的两层硬校验）：
  ① 新教师 `org_id` 必须等于请求的 org → 外校 object_id **400**；
  ② 新教师必须在**该日程所属组的范围内** → 组外 **400**，文案「该教师不在本组，请先在该组授权」；
  ③ 组内教师 → 通过，批准后 `role='teacher'` **恰好一条**且是新教师；
  ④ 新教师自己在同一时段有课 → 批准 409 零写入（仍走 hard_violations）。
"""

from __future__ import annotations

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
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, setup_default_slots  # noqa: E402
from server import auth, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402
from server.http_api import ApiError  # noqa: E402

TODAY = date(2026, 9, 22)
MON1 = bit(1, 1)


class SwapCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "swap.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "换教师测试校")
        self.c1 = og.create_object(self.conn, self.org_id, "group", "高一1班")
        self.c2 = og.create_object(self.conn, self.org_id, "group", "高一2班")
        og.add_edge(self.conn, self.root_id, self.c1)
        og.add_edge(self.conn, self.root_id, self.c2)

        self.t_in = og.create_object(self.conn, self.org_id, "user", "组内李老师")
        self.t_in_uid = og.create_user(self.conn, self.t_in, "t_in", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.c1, self.t_in_uid, "own")   # 在 1 班有授权

        self.t_out = og.create_object(self.conn, self.org_id, "user", "组外王老师")
        self.t_out_uid = og.create_user(self.conn, self.t_out, "t_out", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.c2, self.t_out_uid, "own")  # 只在 2 班

        self.teacher = og.create_object(self.conn, self.org_id, "user", "原张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher, "t_orig", "init1234", role="teacher"
        )
        grant_role(self.conn, self.org_id, self.c1, self.teacher_uid, "own")

        self.admin = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin, "adm_sw", "init1234", role="admin"
        )
        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")

        self.sch = create_periodic(
            self.conn,
            NewSchedule(title="数学", org_id=self.org_id, created_by=None,
                        participants={"target": [self.c1], "teacher": [self.teacher]},
                        resources=[]),
            slot_bitmap=MON1, week_parity=0,
            valid_from="2026-09-21", valid_to="2026-12-31",
        )
        self.conn.commit()
        self._prev = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    def teacher_h(self):
        return {"authorization": "Bearer "
                + auth.issue_token(self.teacher_uid, "t_orig", "teacher", self.teacher)}

    def admin_h(self):
        return {"authorization": "Bearer "
                + auth.issue_token(self.admin_uid, "adm_sw", "admin", self.admin)}

    def submit(self, teacher_id, headers=None):
        from server import api_approvals

        body = json.dumps({
            "scope": "permanent", "op": "update", "target_type": "schedule",
            "target_id": self.sch, "payload": {"after": {"teacher_id": teacher_id}},
            "reason": "换老师",
        }, ensure_ascii=False).encode("utf-8")
        return api_approvals.submit_request(
            "POST", "/api/approvals", {}, body, headers or self.teacher_h()
        )

    def approve(self, rid):
        from server import api_approvals

        return api_approvals.approve_request(
            "POST", "/api/approvals/approve", {"id": [rid]}, b"", self.admin_h()
        )

    def teachers_of(self, sid):
        return [
            r["object_id"]
            for r in self.conn.execute(
                "SELECT object_id FROM schedule_participants"
                " WHERE schedule_id = ? AND role = 'teacher'",
                (sid,),
            ).fetchall()
        ]


class TestValidation(SwapCase):
    def test_other_org_400(self):
        org2, root2 = og.create_organization(self.conn, "别的学校")
        outsider = og.create_object(self.conn, org2, "user", "外校老师")
        og.create_user(self.conn, outsider, "x_out", "init1234", role="teacher")
        self.conn.commit()
        with self.assertRaises(ApiError) as ctx:
            self.submit(outsider)
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("不属于本组织", ctx.exception.message)

    def test_out_of_group_400(self):
        with self.assertRaises(ApiError) as ctx:
            self.submit(self.t_out)
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("不在本组", ctx.exception.message)

    def test_missing_teacher_400(self):
        with self.assertRaises(ApiError) as ctx:
            self.submit("")
        self.assertEqual(ctx.exception.status, 400)


class TestApprove(SwapCase):
    def test_swap_replaces_single_teacher(self):
        rid = self.submit(self.t_in)["request_id"]
        self.approve(rid)
        self.assertEqual(self.teachers_of(self.sch), [self.t_in], "恰好一条且是新教师")

    def test_conflict_409_zero_write(self):
        # 新教师在自己班同一节已有课 → 换过去必撞
        create_periodic(
            self.conn,
            NewSchedule(title="物理", org_id=self.org_id, created_by=None,
                        participants={"target": [self.c1], "teacher": [self.t_in]}, resources=[]),
            slot_bitmap=MON1, week_parity=0,
            valid_from="2026-09-21", valid_to="2026-12-31",
        )
        self.conn.commit()
        before = self.teachers_of(self.sch)
        rid = self.submit(self.t_in)["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve(rid)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.teachers_of(self.sch), before, "撞车必须零写入")

    def test_self_approval_403(self):
        rid = self.submit(self.t_in)["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve_with_teacher(rid)
        self.assertEqual(ctx.exception.status, 403)

    def approve_with_teacher(self, rid):
        from server import api_approvals

        return api_approvals.approve_request(
            "POST", "/api/approvals/approve", {"id": [rid]}, b"", self.teacher_h()
        )


class TestDoc(unittest.TestCase):
    def test_section_marks_implemented(self):
        with open(os.path.join(ROOT, "docs/07-API契约.md"), encoding="utf-8") as f:
            doc = f.read()
        self.assertIn("teacher_id", doc)
        self.assertIn("该教师不在本组", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
