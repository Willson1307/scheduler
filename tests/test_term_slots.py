"""学期 / 作息 / 日历（卡 P1-1）：三组接口的行为断言 + 三件套。

运行：python -m unittest discover -s tests -p "test_term_slots.py" -v

本文件钉死的五个「静默失效」高危点：
  1. 同名学期被静默覆盖（领域层 create_term 是 INSERT OR REPLACE）
     → TestTerms.test_duplicate_name_is_409_not_overwrite
  2. 区间重叠不报错 → 两个学期同时生效，周次算错
     → TestTerms.test_overlapping_term_is_409
  3. 调休写进 calendar_exceptions(kind='makeup')（代码里已无效果）
     → TestCalendar.test_makeup_actually_occupies_saturday
  4. 同日既放假又调休（load_exceptions 会在请求之外抛矛盾）
     → TestCalendar.test_holiday_and_makeup_conflict_409
  5. 三件套漏一条
     → TestTrinity.*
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
from scheduler.occupancy import scan  # noqa: E402
from scheduler.slots import load_slot_config, setup_default_slots  # noqa: E402
from server import auth, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 15)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class TermCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "term.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "作息测试校")
        self.class_id = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.class_id)
        self.teacher_obj = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.teacher_uid = og.create_user(
            self.conn, self.teacher_obj, "t_term", "pw123456", role="teacher"
        )
        grant_role(self.conn, self.org_id, self.class_id, self.teacher_uid, "own")
        self.admin_obj = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin_obj, "adm_term", "pw123456", role="admin"
        )
        setup_default_slots(self.conn, self.org_id)
        self.conn.commit()

        self._prev_cfg = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))
        self.admin_headers = self._headers(self.admin_uid, "adm_term", "admin", self.admin_obj)
        self.teacher_headers = self._headers(self.teacher_uid, "t_term", "teacher", self.teacher_obj)
        self.query = {"group": [self.class_id]}

    def tearDown(self):
        if self._prev_cfg is not None:
            config.set_current_config(self._prev_cfg)
        self.conn.close()
        self.tmp.cleanup()

    @staticmethod
    def _headers(user_id, login, role, object_id):
        return {"authorization": "Bearer " + auth.issue_token(user_id, login, role, object_id)}

    def post(self, path, payload, headers=None):
        from server import api_calendar, api_period_slots, api_terms
        from server.http_api import json_body  # noqa: F401  仅确认存在

        module = {'/api/terms': api_terms, '/api/period-slots': api_period_slots,
                  '/api/calendar/days': api_calendar}[path]
        handler = module.ROUTES[("POST", path)]
        import json as _json
        body = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return handler("POST", path, self.query, body, headers or self.admin_headers)

    def get(self, path, extra=None):
        from server import api_calendar, api_period_slots, api_terms

        module = {'/api/terms': api_terms, '/api/period-slots': api_period_slots,
                  '/api/calendar/days': api_calendar}[path]
        handler = module.ROUTES[("GET", path)]
        query = dict(self.query)
        query.update(extra or {})
        return handler("GET", path, query, b"", self.admin_headers)

    def delete(self, path, extra):
        from server import api_calendar

        handler = api_calendar.ROUTES[("DELETE", path)]
        query = dict(self.query)
        query.update(extra)
        return handler("DELETE", path, query, b"", self.admin_headers)

    def term_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) AS c FROM terms WHERE org_id = ?", (self.org_id,)
        ).fetchone()["c"]


class TestTerms(TermCase):
    def test_create_and_list(self):
        payload = self.post("/api/terms", {
            "name": "2026-2027 第一学期",
            "start_date": "2026-09-07",
            "end_date": "2027-01-17",
            "week1_parity": 1,
        })
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["term"]["name"], "2026-2027 第一学期")
        listed = self.get("/api/terms")["terms"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["end_date"], "2027-01-17")

    def test_duplicate_name_is_409_not_overwrite(self):
        body = {"name": "第一学期", "start_date": "2026-09-07", "end_date": "2027-01-17"}
        self.post("/api/terms", body)
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("/api/terms", {**body, "end_date": "2027-02-28"})
        self.assertEqual(ctx.exception.status, 409, "同名必须 409，绝不静默覆盖")
        self.assertIn("已存在", ctx.exception.message, "同名要自己的文案，不能被 id 冲突兜底掩盖")
        row = self.conn.execute(
            "SELECT end_date FROM terms WHERE org_id = ? AND name = '第一学期'", (self.org_id,)
        ).fetchone()
        self.assertEqual(row["end_date"], "2027-01-17", "原学期不能被改掉")
        self.assertEqual(self.term_count(), 1)

    def test_overlapping_term_is_409(self):
        self.post("/api/terms", {"name": "A", "start_date": "2026-09-07", "end_date": "2027-01-17"})
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("/api/terms", {"name": "B", "start_date": "2026-12-01", "end_date": "2027-03-01"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("重叠", ctx.exception.message)

    def test_bad_dates_are_400(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("/api/terms", {"name": "X", "start_date": "2026/09/07", "end_date": "2027-01-17"})
        self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(ApiError) as ctx:
            self.post("/api/terms", {"name": "X", "start_date": "2026-09-07", "end_date": "2026-09-01"})
        self.assertIn("早于", ctx.exception.message)

    def test_teacher_cannot_create(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post(
                "/api/terms",
                {"name": "T", "start_date": "2026-09-07", "end_date": "2027-01-17"},
                headers=self.teacher_headers,
            )
        self.assertEqual(ctx.exception.status, 403)


class TestPeriodSlots(TermCase):
    def test_upsert_slot(self):
        payload = self.post("/api/period-slots", {
            "slots": [{"day_of_week": 1, "idx": 1, "name": "早读",
                       "start_time": "07:40", "end_time": "08:10", "enabled": 1}]
        })
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["updated"], 1)
        rows = self.get("/api/period-slots")["slots"]
        row = [r for r in rows if r["day_of_week"] == 1 and r["idx"] == 1][0]
        self.assertEqual(row["start_time"], "07:40")
        self.assertEqual(row["name"], "早读")

    def test_upsert_is_idempotent(self):
        for _ in range(2):
            self.post("/api/period-slots", {
                "slots": [{"day_of_week": 1, "idx": 1, "start_time": "07:40", "end_time": "08:10"}]
            })
        rows = self.conn.execute(
            "SELECT COUNT(*) AS c FROM period_slots WHERE org_id = ? AND day_of_week = 1 AND idx = 1",
            (self.org_id,),
        ).fetchone()["c"]
        self.assertEqual(rows, 1, "同一 (周几, 节次) 只能有一行")

    def test_time_order_enforced(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("/api/period-slots", {
                "slots": [{"day_of_week": 1, "idx": 2, "start_time": "10:00", "end_time": "09:00"}]
            })
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("晚于", ctx.exception.message)

    def test_bad_format_enforced(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError):
            self.post("/api/period-slots", {
                "slots": [{"day_of_week": 8, "idx": 1, "start_time": "08:00", "end_time": "08:45"}]
            })
        with self.assertRaises(ApiError):
            self.post("/api/period-slots", {
                "slots": [{"day_of_week": 1, "idx": 1, "start_time": "8:00", "end_time": "08:45"}]
            })


class TestCalendar(TermCase):
    def test_holiday_round_trip(self):
        payload = self.post("/api/calendar/days", {
            "date": "2026-10-01", "kind": "holiday", "note": "国庆"
        })
        self.assertEqual(payload["day"]["kind"], "holiday")
        days = self.get("/api/calendar/days", {"from": ["2026-09-01"], "to": ["2026-10-31"]})["days"]
        self.assertEqual(len(days), 1)
        self.assertEqual(days[0]["date"], "2026-10-01")
        deleted = self.delete("/api/calendar/days", {"date": ["2026-10-01"]})
        self.assertEqual(deleted["deleted"], 1)
        days = self.get("/api/calendar/days", {"from": ["2026-09-01"], "to": ["2026-10-31"]})["days"]
        self.assertEqual(days, [])

    def test_makeup_actually_occupies_saturday(self):
        """🔴 调休必须真的让周六被占用：写错表（calendar_exceptions.makeup）会毫无效果。"""
        from scheduler.occupancy import build_occupancy, create_term
        from scheduler.schedules import NewSchedule, create_periodic
        from scheduler.slots import bit

        # 周六也要有第 1 节的作息，否则调休那天「没有第 1 节」，占用为空是正常的
        self.post("/api/period-slots", {
            "slots": [{"day_of_week": 6, "idx": 1, "start_time": "08:00", "end_time": "08:45"}]
        })
        create_periodic(
            self.conn,
            NewSchedule(title="数学", org_id=self.org_id, created_by=None,
                        participants={"target": [self.class_id], "teacher": [self.teacher_obj]},
                        resources=[]),
            slot_bitmap=bit(1, 1), week_parity=0,
            valid_from="2026-09-07", valid_to="2026-10-31",
        )
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()

        cfg = load_slot_config(self.conn, self.org_id)
        saturday = date(2026, 9, 12)   # 2026-09-07 是周一 → 09-12 是周六
        before = build_occupancy(self.conn, self.org_id, saturday, saturday, cfg=cfg)
        self.assertEqual(len(before), 0, "调休前周六没有课")

        self.post("/api/calendar/days", {"date": "2026-09-12", "kind": "makeup", "as_of_dow": 1})

        after = build_occupancy(self.conn, self.org_id, saturday, saturday, cfg=cfg)
        self.assertTrue(after, "调休日后周六应按周一课表上课（必须真的占用）")
        self.assertEqual({e.date for e in after}, {saturday})
        self.assertIn(
            self.class_id, [e.object_id for e in after],
            "班级必须出现在占用里（每放一条课，班级与教师各一条占用）",
        )

    def test_holiday_and_makeup_conflict_409(self):
        self.post("/api/calendar/days", {"date": "2026-10-01", "kind": "holiday"})
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("/api/calendar/days", {
                "date": "2026-10-01", "kind": "makeup", "as_of_dow": 1
            })
        self.assertEqual(ctx.exception.status, 409)

    def test_makeup_requires_dow(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post("/api/calendar/days", {"date": "2026-10-11", "kind": "makeup"})
        self.assertEqual(ctx.exception.status, 400)

    def test_resubmit_makeup_is_idempotent(self):
        for _ in range(2):
            self.post("/api/calendar/days", {"date": "2026-10-11", "kind": "makeup", "as_of_dow": 1})
        rows = self.conn.execute(
            "SELECT COUNT(*) AS c FROM schedule_exceptions"
            " WHERE org_id = ? AND scope = 'day' AND mode = 'as_of' AND date = '2026-10-11'",
            (self.org_id,),
        ).fetchone()["c"]
        self.assertEqual(rows, 1, "同一天不能堆出多条 as_of（否则 load_exceptions 抛矛盾）")


class TestTrinity(unittest.TestCase):
    KEYS = [
        ("GET", "/api/terms"), ("POST", "/api/terms"),
        ("GET", "/api/period-slots"), ("POST", "/api/period-slots"),
        ("GET", "/api/calendar/days"), ("POST", "/api/calendar/days"),
        ("DELETE", "/api/calendar/days"),
    ]

    def test_routes_registered(self):
        sys.path.insert(0, os.path.join(ROOT, "src"))
        try:
            from server import api_calendar, api_period_slots, api_terms, routes
        finally:
            sys.path.pop()
        exported = set(api_terms.ROUTES) | set(api_period_slots.ROUTES) | set(api_calendar.ROUTES)
        routes.reset_cache()
        try:
            scanned = routes.scan()
        finally:
            routes.reset_cache()
        for key in self.KEYS:
            self.assertIn(key, exported)
            self.assertIn(key, scanned, "约定式扫描必须能发现该路由")

    def test_doctor_whitelist(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        try:
            import doctor
        finally:
            sys.path.pop()
        for key in self.KEYS:
            self.assertIn(key, doctor.EXPECTED_ROUTES)

    def test_contract_doc(self):
        doc = _read("docs/07-API契约.md")
        for path in ("/api/terms", "/api/period-slots", "/api/calendar/days"):
            self.assertIn(path, doc)
        self.assertIn("## 17.", doc)

    def test_not_using_api_slots(self):
        """作息写接口不能叫 /api/slots：那条路已被「查空位」占用。"""
        src = _read("src/server/api_period_slots.py")
        self.assertIn("/api/period-slots", src)
        self.assertNotIn('("POST", "/api/slots")', src)

    def test_frontend_entry(self):
        html = _read("web/index.html")
        for node in ('id="secTerm"', 'id="termBtn"', 'id="psBtn"', 'id="calBtn"'):
            self.assertIn(node, html)
        src = _read("web/app.js")
        self.assertIn("function loadTermConfig(", src)
        self.assertIn("'/api/period-slots'", src)
        self.assertIn("'/api/calendar/days'", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
