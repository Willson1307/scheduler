"""D1c：审批扩展第三类 —— 取消某次（once + delete + date）。

运行：python -m unittest discover -s tests -p "test_approval_cancel_once.py" -v

判据：
  1. 批准后该日**不再占用**（occupancy 里没有这条日程），且落了 `mode='cancel'` 例外；
  2. 日期不在有效期内 / 当天本来没课 / 当天已有例外 → **409**，零写入；
  3. 🔴 原子性：apply 之后抛异常 → 请求回 `pending`，`schedule_exceptions` **零新增**
     （靠 `b9_kernels.create(commit=False)`；原来它无条件 commit，例外会残留）；
  4. 自批 403 不变。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.authz import grant_role  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.occupancy import build_occupancy, create_term  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402
from server import auth, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402
from server.http_api import ApiError  # noqa: E402

TODAY = date(2026, 9, 22)
#: 2026-09-21 是周一；取消 09-28（下周一）
CANCEL_DATE = "2026-09-28"


class CancelCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "cancel.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "取消测试校")
        self.c1 = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.c1)
        self.teacher = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.t_uid = og.create_user(self.conn, self.teacher, "t_cc", "init1234", role="teacher")
        grant_role(self.conn, self.org_id, self.c1, self.t_uid, "own")
        self.admin = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.a_uid = og.create_user(self.conn, self.admin, "adm_cc", "init1234", role="admin")
        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.sch = create_periodic(
            self.conn,
            NewSchedule(title="数学", org_id=self.org_id, created_by=None,
                        participants={"target": [self.c1], "teacher": [self.teacher]},
                        resources=[]),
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

    def teacher_h(self):
        return {"authorization": "Bearer " + auth.issue_token(self.t_uid, "t_cc", "teacher", self.teacher)}

    def admin_h(self):
        return {"authorization": "Bearer " + auth.issue_token(self.a_uid, "adm_cc", "admin", self.admin)}

    def submit(self, iso=CANCEL_DATE):
        from server import api_approvals

        body = json.dumps({
            "scope": "once", "op": "delete", "target_type": "schedule",
            "target_id": self.sch, "payload": {"after": {"date": iso}},
            "reason": "这天停课",
        }, ensure_ascii=False).encode("utf-8")
        return api_approvals.submit_request("POST", "/api/approvals", {}, body, self.teacher_h())

    def approve(self, rid, headers=None):
        from server import api_approvals

        return api_approvals.approve_request(
            "POST", "/api/approvals/approve", {"id": [rid]}, b"", headers or self.admin_h()
        )

    def exceptions(self):
        return self.conn.execute(
            "SELECT id, date, mode FROM schedule_exceptions WHERE org_id = ?", (self.org_id,)
        ).fetchall()

    def occupied_on(self, iso: str) -> int:
        cfg = load_slot_config(self.conn, self.org_id)
        d = date.fromisoformat(iso)
        return len([
            e for e in build_occupancy(self.conn, self.org_id, d, d, cfg=cfg)
            if e.schedule_id == self.sch
        ])


class TestCancelOnce(CancelCase):
    def test_approve_cancels_that_day(self):
        self.assertGreater(self.occupied_on(CANCEL_DATE), 0, "取消前当天有课")
        rid = self.submit()["request_id"]
        self.approve(rid)
        self.assertEqual(self.occupied_on(CANCEL_DATE), 0, "批准后当天不该再占用")
        rows = self.exceptions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mode"], "cancel")
        status = self.conn.execute(
            "SELECT status FROM change_requests WHERE id = ?", (rid,)
        ).fetchone()[0]
        self.assertEqual(status, "applied")

    def test_out_of_range_409(self):
        rid = self.submit("2026-09-01")["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve(rid)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.exceptions(), [])

    def test_existing_exception_409(self):
        rid1 = self.submit()["request_id"]
        self.approve(rid1)
        rid2 = self.submit()["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve(rid2)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(len(self.exceptions()), 1, "重复取消不许堆行")

    def test_rollback_leaves_no_exception_row(self):
        """🔴 原子性：apply 之后失败 → 例外必须回滚掉（靠 b9.create(commit=False)）。"""
        rid = self.submit()["request_id"]
        boom = RuntimeError("模拟写事件失败")
        with mock.patch("server.b8_kernels.record_event", side_effect=boom):
            with self.assertRaises(Exception):
                self.approve(rid)
        self.assertEqual(self.exceptions(), [], "回滚后不得残留例外行")
        status = self.conn.execute(
            "SELECT status FROM change_requests WHERE id = ?", (rid,)
        ).fetchone()[0]
        self.assertEqual(status, "pending", "失败后请求必须回 pending")

    def test_self_approval_403(self):
        rid = self.submit()["request_id"]
        with self.assertRaises(ApiError) as ctx:
            self.approve(rid, headers=self.teacher_h())
        self.assertEqual(ctx.exception.status, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
