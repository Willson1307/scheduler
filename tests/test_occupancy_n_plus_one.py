"""E3：`build_occupancy` 不能有 N+1（查询次数不随日程数增长）。

运行：python -m unittest discover -s tests -p "test_occupancy_n_plus_one.py" -v

判据（可执行、不依赖墙上时间）：
  同一规模下，**1 条日程**与**50 条日程**的 SELECT 次数必须相同。
  原来每条日程要 2 次（participants / resources）、每个对象 1 次（kind）、
  每个组 1 次（成员），日程一多就线性上涨 —— 一学期扫描 3.75s 的主因之一。

墙钟时间另有 scripts/_bench_scale.py 负责（属验收报告，不作单元断言：
CI 机器快慢不同，秒数断言会变成 flaky）。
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
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.occupancy import build_occupancy, create_term  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402

#: SELECT 次数上限（固定查询：日程视图 / 参与者 / 资源 / 对象类型 / 成员 /
#: 学期 / 例外 / 作息 等，实测 14 次且与日程数无关）
MAX_SELECTS = 20


class NPlusOneCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "n1.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "N+1 测试校")
        self.classes = []
        for c in range(5):
            gid = og.create_object(self.conn, self.org_id, "group", f"高一({c + 1})班")
            og.add_edge(self.conn, self.root_id, gid)
            self.classes.append(gid)
            for s in range(4):
                sid = og.create_object(self.conn, self.org_id, "user", f"学生{c}-{s}")
                og.add_edge(self.conn, gid, sid)
        self.teachers = [
            og.create_object(self.conn, self.org_id, "user", f"教师{i}") for i in range(3)
        ]
        self.room = og.create_object(self.conn, self.org_id, "resource", "教室A")
        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()
        self.cfg = load_slot_config(self.conn, self.org_id)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add_schedules(self, n: int) -> None:
        for i in range(n):
            create_periodic(
                self.conn,
                NewSchedule(
                    title=f"课{i}", org_id=self.org_id, created_by=None,
                    participants={"target": [self.classes[i % 5]],
                                  "teacher": [self.teachers[i % 3]]},
                    resources=[self.room],
                ),
                slot_bitmap=bit((i % 5) + 1, (i // 5) % 8 + 1), week_parity=0,
                valid_from="2026-09-07", valid_to="2026-10-31",
            )
        self.conn.commit()

    def count_selects(self) -> int:
        counter = {"n": 0}

        def _hook(sql):
            if sql.lstrip().upper().startswith("SELECT"):
                counter["n"] += 1

        self.conn.set_trace_callback(_hook)
        try:
            build_occupancy(
                self.conn, self.org_id, date(2026, 9, 14), date(2026, 9, 14), cfg=self.cfg
            )
        finally:
            self.conn.set_trace_callback(None)
        return counter["n"]


class TestNoNPlusOne(NPlusOneCase):
    def test_select_count_constant(self):
        self.add_schedules(1)
        one = self.count_selects()

        for _ in range(49):
            self.add_schedules(1)
        fifty = self.count_selects()

        self.assertEqual(
            one, fifty,
            f"SELECT 次数随日程数增长（1 条 {one} 次 vs 50 条 {fifty} 次）→ N+1 又回来了",
        )
        self.assertLessEqual(fifty, MAX_SELECTS, f"固定查询也有 {fifty} 次，超了 {MAX_SELECTS}")

    def test_expand_groups_false_skips_member_query(self):
        self.add_schedules(5)
        full = self.count_selects()

        counter = {"n": 0}

        def _hook(sql):
            if sql.lstrip().upper().startswith("SELECT"):
                counter["n"] += 1

        self.conn.set_trace_callback(_hook)
        try:
            build_occupancy(
                self.conn, self.org_id, date(2026, 9, 14), date(2026, 9, 14),
                cfg=self.cfg, expand_groups=False,
            )
        finally:
            self.conn.set_trace_callback(None)
        self.assertLessEqual(counter["n"], full, "不展开时不应比展开时查得更多")


if __name__ == "__main__":
    unittest.main(verbosity=2)
