"""D1a：审批扩展第一类 —— 改节次（slot_bitmap）。

运行：python -m unittest discover -s tests -p "test_approval_slot_change.py" -v

钉死的：
  1. 提交 `{"after":{"slot_bitmap":"0x10000"}}` → pending，**不改任何业务数据**；
  2. 批准后 `schedule_periodic.slot_bitmap` 真的变了，且 `status='applied'`；
  3. 改成会撞车的节次 → 批准 409 且**零写入**（业务表逐字段不变）；
  4. 混填键（valid_from + slot_bitmap）/ 非法掩码 / 空掩码 → 400；
  5. 自批仍 403（沿用既有口径，不因扩展而放松）。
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
from server import auth, b8_kernels as K, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402
from server.http_api import ApiError  # noqa: E402

TODAY = date(2026, 9, 22)
MON1 = format(bit(1, 1), "x")          # 周一第 1 节
MON2 = format(bit(1, 2), "x")          # 周一第 2 节
TUE1 = format(bit(2, 1), "x")          # 周二第 1 节


class ApprovalSlotCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "slot.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "改节次测试校")
        self.c1 = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.c1)
        self.t1 = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.t1_uid = og.create_user(self.conn, self.t1, "t_ap", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.c1, self.t1_uid, "own")   # 有效档 propose
        self.a1 = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.a1_uid = og.create_user(self.conn, self.a1, "adm_ap", "init1234", role="admin")
        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")

        # 目标：周一第 2 节；占位：周一第 1 节（同班同老师）→ 改成周二安全、改成周一1撞车
        self.sch_x = create_periodic(
            self.conn,
            NewSchedule(title="数学", org_id=self.org_id, created_by=None,
                        participants={"target": [self.c1], "teacher": [self.t1]}, resources=[]),
            slot_bitmap=bit(1, 2), week_parity=0,
            valid_from="2026-09-21", valid_to="2026-12-31",
        )
        self.sch_y = create_periodic(
            self.conn,
            NewSchedule(title="语文", org_id=self.org_id, created_by=None,
                        participants={"target": [self.c1], "teacher": [self.t1]}, resources=[]),
            slot_bitmap=bit(1, 1), week_parity=0,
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

    # -- 调用辅助 ---------------------------------------------------------

    def h(self, uid, obj, login, role) -> dict:
        return {"authorization": "Bearer " + auth.issue_token(uid, login, role, obj)}

    def teacher_h(self):
        return self.h(self.t1_uid, self.t1, "t_ap", "teacher")

    def admin_h(self):
        return self.h(self.a1_uid, self.a1, "adm_ap", "admin")

    def submit(self, after, headers=None):
        from server import api_approvals

        body = json.dumps({
            "scope": "permanent", "op": "update", "target_type": "schedule",
            "target_id": self.sch_x, "payload": {"after": after}, "reason": "换节次",
        }, ensure_ascii=False).encode("utf-8")
        return api_approvals.submit_request(
            "POST", "/api/approvals", {}, body, headers or self.teacher_h()
        )

    def approve(self, request_id, headers=None):
        from server import api_approvals

        return api_approvals.approve_request(
            "POST", "/api/approvals/approve", {"id": [request_id]}, b"", headers or self.admin_h()
        )

    def bitmap(self, sid) -> str:
        return self.conn.execute(
            "SELECT slot_bitmap FROM schedule_periodic WHERE schedule_id = ?", (sid,)
        ).fetchone()[0]

    def dump(self) -> list:
        return [tuple(r) for r in self.conn.execute(
            "SELECT schedule_id, slot_bitmap, valid_from, valid_to"
            " FROM schedule_periodic ORDER BY schedule_id"
        ).fetchall()]


class TestSubmit(ApprovalSlotCase):
    def test_submit_only_registers(self):
        before = self.dump()
        res = self.submit({"slot_bitmap": TUE1})
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "pending")
        self.assertEqual(self.dump(), before, "提交阶段绝不能改业务表")

    def test_mixed_keys_400(self):
        with self.assertRaises(ApiError) as ctx:
            self.submit({"slot_bitmap": TUE1, "valid_from": "2026-09-28"})
        self.assertEqual(ctx.exception.status, 400)

    def test_bad_mask_400(self):
        for bad in ("", "zzz", "0", "1" * 40):
            with self.assertRaises(ApiError) as ctx:
                self.submit({"slot_bitmap": bad})
            self.assertEqual(ctx.exception.status, 400, bad)


class TestApprove(ApprovalSlotCase):
    def test_approve_changes_slot(self):
        req = self.submit({"slot_bitmap": "0x" + TUE1})["request_id"]
        res = self.approve(req)
        self.assertTrue(res.get("ok", True))
        self.assertEqual(self.bitmap(self.sch_x), TUE1, "批准后 slot_bitmap 必须真的变了")
        status = self.conn.execute(
            "SELECT status FROM change_requests WHERE id = ?", (req,)
        ).fetchone()[0]
        self.assertEqual(status, "applied")

    def test_conflict_409_zero_write(self):
        before = self.dump()
        req = self.submit({"slot_bitmap": MON1})["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve(req)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.dump(), before, "撞车必须零写入")
        status = self.conn.execute(
            "SELECT status FROM change_requests WHERE id = ?", (req,)
        ).fetchone()[0]
        self.assertEqual(status, "pending", "失败后请求应回到 pending")

    def test_self_approval_403(self):
        req = self.submit({"slot_bitmap": TUE1})["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve(req, headers=self.teacher_h())
        self.assertEqual(ctx.exception.status, 403)


class TestKindHelper(unittest.TestCase):
    def test_change_kind(self):
        self.assertEqual(K.change_kind("permanent", "update", {"valid_from": "x"}), "valid_from")
        self.assertEqual(K.change_kind("permanent", "update", {"slot_bitmap": "1"}), "slot_bitmap")
        self.assertIsNone(K.change_kind("once", "update", {"slot_bitmap": "1"}))
        self.assertIsNone(K.change_kind("permanent", "update", {}))

    def test_parse_week_mask(self):
        self.assertEqual(K.parse_week_mask("0x06"), "6")
        self.assertEqual(K.parse_week_mask("6"), "6")


if __name__ == "__main__":
    unittest.main(verbosity=2)
