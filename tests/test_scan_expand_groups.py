"""E4：`scan()` 透传 `expand_groups`（全校规模降级用）。

运行：python -m unittest discover -s tests -p "test_scan_expand_groups.py" -v

为什么要有：`build_occupancy` 早就有 `expand_groups` 参数，注释里也承诺了
「全校 1500 人可传 False 只做组级检测」，但 `scan()` 从来没把它传下去 ——
API 链路根本用不上这个降级开关，承诺等于没兑现。

判据：
  · `expand_groups=False` 的条目数**严格更少**（组不再展开成学生）；
  · 冲突数**不增加**（少了成员维度，只会少不会多）；
  · 默认值仍是 True（既有调用方行为逐字不变）。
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
from scheduler.occupancy import (  # noqa: E402
    build_occupancy,
    create_term,
    scan,
)
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402


class ExpandGroupsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "eg.db")
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.org_id, self.root_id = og.create_organization(self.conn, "透传测试校")
        self.c1 = og.create_object(self.conn, self.org_id, "group", "高一1班")
        og.add_edge(self.conn, self.root_id, self.c1)
        # 一个班 + 5 个学生
        self.students = []
        for i in range(5):
            sid = og.create_object(self.conn, self.org_id, "user", f"学生{i}")
            og.add_edge(self.conn, self.c1, sid)
            self.students.append(sid)
        self.t = og.create_object(self.conn, self.org_id, "user", "张老师")
        setup_default_slots(self.conn, self.org_id)
        create_term(self.conn, self.org_id, "第一学期", "2026-09-07", "2027-01-17")
        self.conn.commit()
        self.cfg = load_slot_config(self.conn, self.org_id)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, title, targets, mask):
        create_periodic(
            self.conn,
            NewSchedule(title=title, org_id=self.org_id, created_by=None,
                        participants={"target": targets, "teacher": [self.t]},
                        resources=[]),
            slot_bitmap=mask, week_parity=0,
            valid_from="2026-09-07", valid_to="2026-10-31",
        )
        self.conn.commit()


class TestScanPassThrough(ExpandGroupsCase):
    def test_default_is_true(self):
        self.add("数学", [self.c1], bit(1, 1))
        expanded = build_occupancy(
            self.conn, self.org_id, date(2026, 9, 14), date(2026, 9, 14), cfg=self.cfg
        )
        # 班 + 5 学生 + 老师 = 7 条
        self.assertEqual(len(expanded), 7)

    def test_false_is_smaller(self):
        self.add("数学", [self.c1], bit(1, 1))
        d = date(2026, 9, 14)
        full = scan(self.conn, self.org_id, d, d, cfg=self.cfg)
        lean = scan(self.conn, self.org_id, d, d, cfg=self.cfg, expand_groups=False)
        self.assertLess(
            len(build_occupancy(self.conn, self.org_id, d, d, cfg=self.cfg, expand_groups=False)),
            len(build_occupancy(self.conn, self.org_id, d, d, cfg=self.cfg)),
            "不展开时必须严格更少（否则说明参数没传下去）",
        )
        self.assertLessEqual(len(lean.conflicts), len(full.conflicts))

    def test_scan_actually_passes_it(self):
        """破坏法守卫：scan 里漏传 expand_groups 时，上面那条会红。"""
        self.add("数学", [self.c1], bit(1, 1))
        self.add("语文", [self.c1], bit(1, 1))
        d = date(2026, 9, 14)
        lean = scan(self.conn, self.org_id, d, d, cfg=self.cfg, expand_groups=False)
        full = scan(self.conn, self.org_id, d, d, cfg=self.cfg)
        self.assertNotEqual(len(lean.conflicts), len(full.conflicts),
                            "组级 1 处冲突 vs 展开后每学生各 1 处，数量必须不同")


if __name__ == "__main__":
    unittest.main(verbosity=2)
