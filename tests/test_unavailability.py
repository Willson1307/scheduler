"""对象不可用时段（教师请假 / 教室维修）：卡 B。

钉死的六条（每条都有会红的断言）：
  1. 教师请假一天 → 冲突清单新增 N 条（N = 他当天课数），每条带 `reason="unavailable"`
     → TestLeave.test_leave_adds_conflicts_with_reason
  2. 撤销不可用 → 冲突数回到原值（不残留）
     → TestLeave.test_delete_restores_count
  3. 一键消解后不可用冲突归零，且**没有动与该教师无关的日程**
     → TestResolve.test_resolve_moves_only_related
  4. 跨组织 / 无 own 档 → 403（不是空列表）
     → TestPermission.*
  5. 硬约束：把课改到「不可用」时段 → 409，且数据没被改
     → TestHardConstraint.test_move_into_unavailable_is_rejected
  6. 审计写 `ops_events`（不写 event_log —— 那是试用采集表）
     → TestAudit.*

⛔ 不打网络：直接调 handler / 内核，断网也能跑。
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
from server import auth, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 8)
TERM_FROM, TERM_TO = "2026-09-07", "2027-01-17"
MONDAY = "2026-09-07"
#: 周一到周五第 1..8 节全部不可用（0x1FE = 位 1..8）
MASK_FULL = "0x1FE"


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class UnavailCase(unittest.TestCase):
    """底座：1 班 + 1 位老师 + 6 节课（周一 1~6 节）；管理员 own。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "unavail.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "不可用测试校")
        self.cls = og.create_object(self.conn, self.org_id, "group", "高一(1)班")
        og.add_edge(self.conn, self.root_id, self.cls)
        for i in range(1, 4):
            s = og.create_object(self.conn, self.org_id, "user", f"学生{i}")
            og.add_edge(self.conn, self.cls, s)

        self.teacher = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher, "t_un", "pw123456", role="teacher"
        )
        grant_role(self.conn, self.org_id, self.cls, self.teacher_uid, "own")

        self.other = og.create_object(self.conn, self.org_id, "user", "李老师")
        self.other_uid = og.create_user(
            self.conn, self.other, "t_un2", "pw123456", role="teacher"
        )
        grant_role(self.conn, self.org_id, self.cls, self.other_uid, "own")

        self.admin = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin, "adm_un", "pw123456", role="admin"
        )
        conn = self.conn
        conn.commit()

        self._prev = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))

        create_term(conn, self.org_id, "2026 秋季", TERM_FROM, TERM_TO)
        setup_default_slots(conn, self.org_id, periods_per_day=8, days=7)
        conn.commit()

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    # -- 工具 --------------------------------------------------------------

    def headers(self, uid, login, role, obj) -> dict:
        return {"authorization": "Bearer " + auth.issue_token(uid, login, role, obj)}

    def admin_headers(self) -> dict:
        return self.headers(self.admin_uid, "adm_un", "admin", self.admin)

    def teacher_headers(self) -> dict:
        return self.headers(self.teacher_uid, "t_un", "teacher", self.teacher)

    def add_course(self, title: str, idx: int, teacher: str | None = None) -> str:
        return create_periodic(
            self.conn,
            NewSchedule(
                title=title,
                org_id=self.org_id,
                participants={"target": [self.cls], "teacher": [teacher or self.teacher]},
            ),
            slot_bitmap=bit(1, idx),
            week_parity=0,
            valid_from=TERM_FROM,
            valid_to=TERM_TO,
        )

    def post_unavail(self, body: dict, headers: dict | None = None, group: str | None = None):
        from server import api_unavailability

        query = {"group": [group or self.cls]}
        import json

        return api_unavailability.create_unavailability(
            "POST", "/api/unavailability", query,
            json.dumps(body).encode("utf-8"),
            headers if headers is not None else self.admin_headers(),
        )

    def delete_unavail(self, uid: str, headers: dict | None = None):
        from server import api_unavailability

        return api_unavailability.delete_unavailability(
            "DELETE", "/api/unavailability", {"group": [self.cls], "id": [uid]},
            b"", headers if headers is not None else self.admin_headers(),
        )

    def conflicts(self, group: str | None = None) -> dict:
        from server import b3_kernels as K

        cfg = config.get_current_config()
        return K.conflict_payload(self.conn, self.org_id, cfg, group)

    def unavail_conflicts(self, group: str | None = None) -> list[dict]:
        return [i for i in self.conflicts(group)["items"] if i.get("reason") == "unavailable"]


# ---------------------------------------------------------------------------
# 1 / 2 / 6：冲突侧与审计
# ---------------------------------------------------------------------------


class TestLeave(UnavailCase):
    def test_leave_adds_conflicts_with_reason(self):
        """老师周一 1~6 节有 6 节课 → 请假一天 = 6 条不可用冲突。"""
        for i in range(1, 7):
            self.add_course(f"课{i}", i)
        self.assertEqual(len(self.unavail_conflicts()), 0, "还没登记不可用，不该有这类冲突")

        payload = self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "家中有事",
        })
        item = payload["item"]
        self.assertEqual(item["reason"], "家中有事")
        self.assertEqual(item["periods"], list(range(1, 9)), "0x1FE = 第 1~8 节")

        items = self.unavail_conflicts()
        self.assertEqual(len(items), 6, f"当天 6 节课 = 6 条，实际 {len(items)}")
        for it in items:
            self.assertEqual(it["reason"], "unavailable")
            self.assertEqual(it["unavailability"]["reason"], "家中有事")
            self.assertEqual(it["b"]["schedule_id"], "", "第二条不存在，必须留空而不是编一个 id")
            self.assertTrue(it["a"]["schedule_id"])

    def test_only_overlapping_periods_count(self):
        """不可用只填第 1~2 节（0x6）→ 只有第 1、2 节的课算冲突。"""
        self.add_course("课1", 1)
        self.add_course("课2", 2)
        self.add_course("课3", 3)
        self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": "0x6", "reason": "上午外出",
        })
        items = self.unavail_conflicts()
        self.assertEqual(len(items), 2)
        self.assertEqual(sorted(it["readable"][0]["period"] for it in items), [1, 2])

    def test_delete_restores_count(self):
        """撤销不可用 → 冲突数回到原值（精确相等，不是「变少了」）。"""
        for i in range(1, 4):
            self.add_course(f"课{i}", i)
        before = self.conflicts()["count"]
        uid = self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "请假",
        })["item"]["id"]
        self.assertEqual(self.conflicts()["count"], before + 3)
        self.delete_unavail(uid)
        self.assertEqual(self.conflicts()["count"], before, "撤销后必须精确回到原值")


    def test_periods_alias(self):
        """也接受 periods 数组（前端不做位运算，掩码由服务端拼）。"""
        payload = self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "periods": [1, 2, 3], "reason": "教研",
        })
        self.assertEqual(payload["item"]["mask"], "0xe")
        self.assertEqual(payload["item"]["periods"], [1, 2, 3])

    def test_duplicate_is_409(self):
        body = {
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "请假",
        }
        self.post_unavail(body)
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post_unavail(body)
        self.assertEqual(ctx.exception.status, 409)

    def test_bad_mask_is_400(self):
        from server.http_api import ApiError

        for bad in ("0", "0x0", "0x1", "zzz", "0x20000"):
            with self.assertRaises(ApiError, msg=bad) as ctx:
                self.post_unavail({
                    "object_id": self.teacher, "date_from": MONDAY,
                    "date_to": MONDAY, "mask": bad,
                })
            self.assertEqual(ctx.exception.status, 400, bad)


class TestAudit(UnavailCase):
    def test_ops_event_written_not_event_log(self):
        """审计写 ops_events；event_log 是试用采集表，⛔ 一条都不能有。"""
        uid = self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "请假",
        })["item"]["id"]
        rows = self.conn.execute(
            "SELECT action, target_id FROM ops_events ORDER BY created_at"
        ).fetchall()
        self.assertEqual(rows[0]["action"], "unavailability.create")
        self.assertEqual(rows[0]["target_id"], uid)

        self.delete_unavail(uid)
        actions = [r["action"] for r in self.conn.execute("SELECT action FROM ops_events").fetchall()]
        self.assertIn("unavailability.delete", actions)

        log = self.conn.execute("SELECT COUNT(*) AS c FROM event_log").fetchone()["c"]
        self.assertEqual(log, 0, "event_log 是试用采集表，业务审计不许写进去")


# ---------------------------------------------------------------------------
# 3：消解只动相关日程
# ---------------------------------------------------------------------------


class TestResolve(UnavailCase):
    def test_resolve_moves_only_related(self):
        """一键消解：不可用冲突归零，且无关老师的课一格不动。"""
        # 张老师周一第 1 节（会被请假挤走）
        mine = self.add_course("张老师的课", 1)
        # 李老师周一第 1 节 + 第 2 节（与张老师无关，必须一动不动）
        other_a = self.add_course("李老师的课A", 3, teacher=self.other)
        other_b = self.add_course("李老师的课B", 4, teacher=self.other)
        before_bitmaps = {
            r["schedule_id"]: r["slot_bitmap"]
            for r in self.conn.execute(
                "SELECT schedule_id, slot_bitmap FROM schedule_periodic"
            ).fetchall()
        }
        self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "请假",
        })
        self.assertEqual(len(self.unavail_conflicts()), 1)

        from server import api_resolve

        out = api_resolve.resolve_post(
            "POST", "/api/resolve", {}, b"{}", self.admin_headers(), context=None
        )
        self.assertGreaterEqual(out["unavailable_moved"], 1, out)
        self.assertEqual(out["unavailable_remaining"], 0, f"必须归零：{out}")
        self.assertEqual(out["remaining_after"], 0)

        after_bitmaps = {
            r["schedule_id"]: r["slot_bitmap"]
            for r in self.conn.execute(
                "SELECT schedule_id, slot_bitmap FROM schedule_periodic"
            ).fetchall()
        }
        for sid in (other_a, other_b):
            self.assertEqual(
                after_bitmaps[sid], before_bitmaps[sid],
                "与该教师无关的日程被动了 —— 这正是本卡要修的老毛病",
            )
        # 只有张老师那条被改期（通过 schedule_exceptions，不是改周掩码）
        self.assertEqual(
            [r["target_id"] for r in self.conn.execute(
                "SELECT target_id FROM schedule_exceptions"
            ).fetchall()],
            [mine],
        )

    def test_resolve_then_conflicts_zero(self):
        """消解后 /api/conflicts 里不再有 unavailable 条目（真的生效，不是只报数）。"""
        self.add_course("课1", 1)
        self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "请假",
        })
        from server import api_resolve

        api_resolve.resolve_post(
            "POST", "/api/resolve", {}, b"{}", self.admin_headers(), context=None
        )
        self.assertEqual(self.unavail_conflicts(), [])


# ---------------------------------------------------------------------------
# 5：硬约束
# ---------------------------------------------------------------------------


class TestHardConstraint(UnavailCase):
    def test_move_into_unavailable_is_rejected(self):
        """把课改到「不可用」的时段 → 409，且库里没有任何改动。"""
        sid = self.add_course("课1", 1)
        self.post_unavail({
            "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
            "mask": MASK_FULL, "reason": "请假",
        })
        from server import b9_kernels as B9
        from server.http_api import ApiError

        before = self.conn.execute("SELECT COUNT(*) AS c FROM schedule_exceptions").fetchone()["c"]
        with self.assertRaises(ApiError) as ctx:
            B9.create(
                self.conn, self.org_id, sid, MONDAY, "move",
                bit(1, 3), "挪到第 3 节", commit=False,
            )
        self.assertEqual(ctx.exception.status, 409)
        after = self.conn.execute("SELECT COUNT(*) AS c FROM schedule_exceptions").fetchone()["c"]
        self.assertEqual(after, before, "拒绝之后不许留下半条例外")


# ---------------------------------------------------------------------------
# 4：权限
# ---------------------------------------------------------------------------


class TestPermission(UnavailCase):
    def test_outside_org_is_403(self):
        """别组织的对象 → 403（不是 404、更不是空列表）。"""
        other_org, other_root = og.create_organization(self.conn, "别校")
        foreign = og.create_object(self.conn, other_org, "user", "外校老师")
        self.conn.commit()
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post_unavail({
                "object_id": foreign, "date_from": MONDAY, "date_to": MONDAY,
                "mask": MASK_FULL,
            })
        self.assertEqual(ctx.exception.status, 403)

    def test_read_requires_group_authz(self):
        """未授权的组 → 403（不是空列表）。"""
        other_org, other_root = og.create_organization(self.conn, "别校2")
        foreign_cls = og.create_object(self.conn, other_org, "group", "外校1班")
        og.add_edge(self.conn, other_root, foreign_cls)
        self.conn.commit()
        from server import api_unavailability
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            api_unavailability.list_unavailability(
                "GET", "/api/unavailability", {"group": [foreign_cls]}, b"",
                self.admin_headers(),
            )
        self.assertEqual(ctx.exception.status, 403)

    def test_teacher_is_403_by_ceiling(self):
        """教师记请假 → 403（不是不能给老师记，而是教师的 own 封顶成 propose）。

        本接口要求 own 档（改组织可用性比改一节课更敏感，一登记就影响一批课）。
        教师天花板 propose（docs/06 §4）→ 授 own 也等价 propose → 一律 403。
        ⛔ 不要为了让老师能操作而把这条放宽：那等于给教师开「停掉别人教室」的口子。
        """
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post_unavail(
                {
                    "object_id": self.teacher, "date_from": MONDAY, "date_to": MONDAY,
                    "mask": MASK_FULL, "reason": "病假",
                },
                headers=self.teacher_headers(),
            )
        self.assertEqual(ctx.exception.status, 403)


# ---------------------------------------------------------------------------
# 文档 / 路由三件套
# ---------------------------------------------------------------------------


class TestTrinity(unittest.TestCase):
    def test_routes(self):
        from server import api_unavailability

        self.assertEqual(
            set(api_unavailability.ROUTES),
            {
                ("GET", "/api/unavailability"),
                ("POST", "/api/unavailability"),
                ("DELETE", "/api/unavailability"),
            },
        )

    def test_doctor_registered(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        try:
            import doctor
        finally:
            sys.path.pop()
        for key in (
            ("GET", "/api/unavailability"),
            ("POST", "/api/unavailability"),
            ("DELETE", "/api/unavailability"),
        ):
            self.assertIn(key, doctor.EXPECTED_ROUTES)

    def test_docs(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("/api/unavailability", doc)
        self.assertIn("object_unavailability", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
