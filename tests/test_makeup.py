"""补课（makeup）：卡 C。

口径（docs/07 §23）：补课 = **一条一次性活动 + `schedules.makeup_of` 指向被补的原日程**。
    不新建表（R7.3 只准追加），冲突检测、导出、周视图天然生效 —— 它本来就是一条日程。

钉死的五条（每条都有会红的断言）：
  1. 补课与原课同一时段 → 冲突（它就是一条日程，不需要专门逻辑）
     → TestMakeup.test_same_slot_conflicts
  2. 错开时段 → 0 冲突
     → TestMakeup.test_other_slot_no_conflict
  3. 导出能区分正课与补课（同一周里一条带「（补课）」、一条不带）
     → TestExport.test_export_marks_makeup
  4. `makeup_of` 指向不存在的日程 / 别的组织 → 404 / 403
     → TestValidation.*
  5. 补课必须是一次性活动（periodic + makeup_of → 400）
     → TestValidation.test_periodic_makeup_rejected

⛔ 不打网络：直接调 handler / 内核。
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
from scheduler.occupancy import create_term, scan  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402
from server import auth, b_export_kernels as EX, config  # noqa: E402
from server.config import ServerConfig  # noqa: E402

TODAY = date(2026, 9, 8)
TERM_FROM, TERM_TO = "2026-09-07", "2027-01-17"
MONDAY = date(2026, 9, 7)
WEEK_END = date(2026, 9, 13)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class MakeupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "makeup.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)

        self.org_id, self.root_id = og.create_organization(self.conn, "补课测试校")
        self.cls = og.create_object(self.conn, self.org_id, "group", "高一(1)班")
        og.add_edge(self.conn, self.root_id, self.cls)
        s = og.create_object(self.conn, self.org_id, "user", "学生甲")
        og.add_edge(self.conn, self.cls, s)
        self.teacher = og.create_object(self.conn, self.org_id, "user", "张老师")
        self.admin = og.create_object(self.conn, self.org_id, "user", "管理员甲")
        self.admin_uid = og.create_user(
            self.conn, self.admin, "adm_mk", "pw123456", role="admin"
        )
        self.conn.commit()

        self._prev = config._current
        config.set_current_config(ServerConfig(today=TODAY, db_path=self.db_path))
        create_term(self.conn, self.org_id, "2026 秋季", TERM_FROM, TERM_TO)
        setup_default_slots(self.conn, self.org_id, periods_per_day=8, days=7)
        self.conn.commit()

    def tearDown(self):
        if self._prev is not None:
            config.set_current_config(self._prev)
        self.conn.close()
        self.tmp.cleanup()

    @property
    def headers(self) -> dict:
        return {
            "authorization": "Bearer "
            + auth.issue_token(self.admin_uid, "adm_mk", "admin", self.admin)
        }

    def add_periodic(self, title: str = "数学", idx: int = 1) -> str:
        return create_periodic(
            self.conn,
            NewSchedule(
                title=title,
                org_id=self.org_id,
                participants={"target": [self.cls], "teacher": [self.teacher]},
            ),
            slot_bitmap=bit(1, idx),
            week_parity=0,
            valid_from=TERM_FROM,
            valid_to=TERM_TO,
        )

    def post_once(self, *, day: str, periods: list[int], makeup_of: str | None = None,
                  title: str = "数学（补）", kind: str = "once"):
        from server import api_schedules

        body = {
            "kind": kind,
            "title": title,
            "date": day,
            "periods": periods,
            "targets": [self.cls],
            "teachers": [self.teacher],
            "group": self.cls,
        }
        if makeup_of is not None:
            body["makeup_of"] = makeup_of
        return api_schedules.create_schedule(
            "POST", "/api/schedules", {"group": [self.cls]},
            json.dumps(body).encode("utf-8"), self.headers, context=None,
        )

    def conflicts(self) -> int:
        cfg = load_slot_config(self.conn, self.org_id)
        return len(scan(self.conn, self.org_id, MONDAY, WEEK_END, cfg=cfg).conflicts)


class TestMakeup(MakeupCase):
    def test_same_slot_conflicts(self):
        """补课排到原课同一时段 → 冲突（它就是一条日程，不需要专门逻辑）。"""
        src = self.add_periodic(idx=1)
        status, payload = self.post_once(day=MONDAY.isoformat(), periods=[1], makeup_of=src)
        self.assertEqual(status, 201)
        self.assertEqual(payload["makeup_of"], src)
        self.assertGreater(self.conflicts(), 0, "同一班同一节两条课，必须报冲突")

    def test_other_slot_no_conflict(self):
        """错开时段 → 0 冲突。"""
        src = self.add_periodic(idx=1)
        self.post_once(day=MONDAY.isoformat(), periods=[3], makeup_of=src)
        self.assertEqual(self.conflicts(), 0)

    def test_makeup_is_a_real_schedule(self):
        """补课在周视图/详情里就是一条普通日程（复用 schedule_once，不新增表）。"""
        src = self.add_periodic(idx=1)
        status, payload = self.post_once(day="2026-09-08", periods=[2], makeup_of=src)
        self.assertEqual(status, 201)
        row = self.conn.execute(
            "SELECT kind, makeup_of FROM schedules WHERE id = ?", (payload["id"],)
        ).fetchone()
        self.assertEqual(row["kind"], "once")
        self.assertEqual(row["makeup_of"], src)


class TestValidation(MakeupCase):
    def test_unknown_source_is_404(self):
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post_once(day=MONDAY.isoformat(), periods=[1], makeup_of="sch_nope")
        self.assertEqual(ctx.exception.status, 404)

    def test_other_org_source_is_403(self):
        other_org, other_root = og.create_organization(self.conn, "别校")
        foreign = og.create_object(self.conn, other_org, "group", "外校班")
        og.add_edge(self.conn, other_root, foreign)
        sid = create_periodic(
            self.conn,
            NewSchedule(title="外校课", org_id=other_org, participants={"target": [foreign]}),
            slot_bitmap=bit(1, 1), week_parity=0, valid_from=TERM_FROM, valid_to=TERM_TO,
        )
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post_once(day=MONDAY.isoformat(), periods=[1], makeup_of=sid)
        self.assertEqual(ctx.exception.status, 403)

    def test_periodic_makeup_rejected(self):
        src = self.add_periodic(idx=1)
        from server.http_api import ApiError

        with self.assertRaises(ApiError) as ctx:
            self.post_once(day=MONDAY.isoformat(), periods=[2], makeup_of=src, kind="periodic")
        self.assertEqual(ctx.exception.status, 400)


class TestExport(MakeupCase):
    def test_export_marks_makeup(self):
        """导出能区分：补课行带「（补课）」，正课行不带。"""
        src = self.add_periodic(idx=1)
        self.post_once(day=MONDAY.isoformat(), periods=[3], makeup_of=src, title="数学")
        rows = EX.collect_rows(self.conn, self.org_id, MONDAY, self.cls)
        titles = sorted(r["title"] for r in rows)
        self.assertEqual(len(titles), 2, titles)
        self.assertIn("数学", titles)
        self.assertIn("数学（补课）", titles, f"补课必须能在导出里看出来：{titles}")

        text = EX.rows_to_csv(rows)
        self.assertIn("数学（补课）", text)
        # 表头不变（CSV_HEADER 冻结）
        self.assertTrue(text.startswith("日期,星期,节次,班级,课程,教师,教室"))

    def test_print_payload_carries_marker(self):
        src = self.add_periodic(idx=1)
        self.post_once(day=MONDAY.isoformat(), periods=[3], makeup_of=src, title="数学")
        rows = EX.collect_rows(self.conn, self.org_id, MONDAY, self.cls)
        payload = EX.print_payload(self.conn, self.org_id, MONDAY, rows)
        titles = [r["title"] for c in payload["classes"] for r in c["rows"]]
        self.assertIn("数学（补课）", titles)


class TestMigration(unittest.TestCase):
    def test_old_db_gets_column(self):
        """旧库（schedules 没有 makeup_of）连跑两次迁移结果一致、行数不变。"""
        tmp = tempfile.TemporaryDirectory()
        db = os.path.join(tmp.name, "old.db")
        import sqlite3

        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE schedules (id TEXT PRIMARY KEY, org_id TEXT, kind TEXT,"
            " title TEXT, created_by TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute("INSERT INTO schedules VALUES ('s1','o','once','t',NULL,'x','x')")
        conn.commit()

        from server.config import ensure_schedule_columns

        first = ensure_schedule_columns(conn)
        second = ensure_schedule_columns(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(schedules)").fetchall()}
        count = conn.execute("SELECT COUNT(*) AS c FROM schedules").fetchone()["c"]
        conn.close()
        tmp.cleanup()

        self.assertEqual(first, 1)
        self.assertEqual(second, 0, "第二次必须什么都不做（幂等）")
        self.assertIn("makeup_of", cols)
        self.assertEqual(count, 1, "补列不许动数据")


class TestDocs(unittest.TestCase):
    def test_contract_section(self):
        doc = _read("docs/07-API契约.md")
        self.assertIn("makeup_of", doc)
        self.assertIn("（补课）", doc)

    def test_readme_no_longer_lists_it_as_limit(self):
        readme = _read("README.md")
        self.assertNotIn("补课（makeup）语义未实现", readme)


if __name__ == "__main__":
    unittest.main(verbosity=2)
