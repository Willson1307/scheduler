"""E3 基准脚本：造全校规模的数据，量 `scan()` 的真实耗时。

为什么要留这个脚本：E3 的验收是**相对下降**（一周 0.55s→≤0.30s，一学期 3.75s→≤1.80s）。
没有可复现的造数与计时，"达标了"就只能靠嘴说；下次谁改了 `build_occupancy`，
也没法判断是变快还是变慢。

用法（全部在临时库副本上跑，**不碰 data/demo.db、data/trial.db**）：

    python scripts/_bench_scale.py --db /tmp/bench.db --build --classes 50 --students 30 --schedules 1440
    python scripts/_bench_scale.py --db /tmp/bench.db --week --repeat 3
    python scripts/_bench_scale.py --db /tmp/bench.db --term --repeat 3

输出（最后三行固定格式，便于外部抓取）：
    WEEK  <中位数秒>
    TERM  <中位数秒>
    ROWS  <条目数>
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.occupancy import build_occupancy, create_term, scan  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402

TERM_START = "2026-09-07"
TERM_END = "2027-01-17"
WEEK_MONDAY = date(2026, 9, 14)
TERM_FIRST = date(2026, 9, 7)
TERM_LAST = date(2026, 12, 31)


def build(db_path: str, classes: int, students: int, schedules: int) -> None:
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = connect(db_path)
    try:
        init_db(conn)
        org_id, root_id = og.create_organization(conn, "基准校")
        setup_default_slots(conn, org_id)
        create_term(conn, org_id, "第一学期", TERM_START, TERM_END)
        teachers = []
        for t in range(30):
            oid = og.create_object(conn, org_id, "user", f"教师{t:02d}")
            teachers.append(oid)
        room = og.create_object(conn, org_id, "resource", "教室01")

        class_ids = []
        for c in range(classes):
            gid = og.create_object(conn, org_id, "group", f"高一({c + 1})班")
            og.add_edge(conn, root_id, gid)
            class_ids.append(gid)
            for s in range(students):
                sid = og.create_object(conn, org_id, "user", f"学生{c:02d}-{s:02d}")
                og.add_edge(conn, gid, sid)
        conn.commit()

        # 1440 条日程：按班轮转，节次与星期轮转，保证铺满一整周
        for i in range(schedules):
            target = class_ids[i % len(class_ids)]
            teacher = teachers[i % len(teachers)]
            dow = (i % 5) + 1
            idx = (i // 5) % 8 + 1
            create_periodic(
                conn,
                NewSchedule(
                    title=f"课{i:04d}", org_id=org_id, created_by=None,
                    participants={"target": [target], "teacher": [teacher]},
                    resources=[room],
                ),
                slot_bitmap=bit(dow, idx), week_parity=0,
                valid_from=TERM_START, valid_to=TERM_END,
            )
        total_objects = conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
        print(f"BUILD org={org_id} objects={total_objects} schedules={schedules}")
    finally:
        conn.close()


def measure(db_path: str, term: bool, repeat: int) -> None:
    conn = connect(db_path)
    try:
        org_id = conn.execute("SELECT id FROM organizations ORDER BY id LIMIT 1").fetchone()[0]
        cfg = load_slot_config(conn, org_id)
        if term:
            d_from, d_to = TERM_FIRST, TERM_LAST
            label = "TERM"
        else:
            d_from, d_to = WEEK_MONDAY, WEEK_MONDAY + timedelta(days=4)
            label = "WEEK"

        times = []
        rows = 0
        for _ in range(max(1, repeat)):
            start = time.perf_counter()
            entries = build_occupancy(conn, org_id, d_from, d_to, cfg=cfg)
            times.append(time.perf_counter() - start)
            rows = len(entries)
        # 顺带跑一次 scan（含冲突检测），确认口径一致
        start = time.perf_counter()
        scan(conn, org_id, d_from, d_to, cfg=cfg)
        scan_s = time.perf_counter() - start

        print(f"{label} 窗口 {d_from} ~ {d_to}")
        print(f"{label}  build_occupancy 中位 {statistics.median(times):.3f}s（{times}）")
        print(f"{label}  scan（含冲突检测） {scan_s:.3f}s")
        print(f"{label}  {statistics.median(times):.3f}")
        print(f"ROWS  {rows}")
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3 全校规模基准")
    parser.add_argument("--db", required=True)
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--classes", type=int, default=50)
    parser.add_argument("--students", type=int, default=30)
    parser.add_argument("--schedules", type=int, default=1440)
    parser.add_argument("--week", action="store_true")
    parser.add_argument("--term", action="store_true")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args(argv)

    if args.build:
        build(args.db, args.classes, args.students, args.schedules)
        return 0
    if not (args.week or args.term):
        print("要么 --build，要么 --week / --term", file=sys.stderr)
        return 2
    if not os.path.exists(args.db):
        print(f"库不存在：{args.db}", file=sys.stderr)
        return 2
    if args.week:
        measure(args.db, term=False, repeat=args.repeat)
    if args.term:
        measure(args.db, term=True, repeat=args.repeat)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
