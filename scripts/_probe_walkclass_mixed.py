"""A 组补充探针：全班课与走班课混排时，判定是否「不误判也不漏判」。

场景（同一班 A，班下有 A-1/A-2 两个分组）：
    方案 1  走班 A-1 数学 + 走班 A-2 英语，同在第 1 节        → 期望 0 冲突
    方案 2  全班语文在第 2 节（与走班不同节）                 → 期望仍 0 冲突
    方案 3  全班化学也在第 1 节（与走班同节，学生真的撞车）   → 期望出现冲突（不能漏判）

用法：python scripts/_probe_walkclass_mixed.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.occupancy import create_term, scan  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config, setup_default_slots  # noqa: E402

TERM_FROM, TERM_TO = "2026-09-07", "2027-01-17"
WEEK_FROM, WEEK_TO = date(2026, 9, 7), date(2026, 9, 13)


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="walkclass_mixed_")
    db_path = os.path.join(tmpdir, "probe.db")
    conn = connect(db_path)
    init_db(conn)

    org_id, root_id = og.create_organization(conn, "混排探针学校")
    grade = og.create_object(conn, org_id, "group", "高一年级")
    og.add_edge(conn, root_id, grade)
    a = og.create_object(conn, org_id, "group", "A班")
    og.add_edge(conn, grade, a)
    a1 = og.create_object(conn, org_id, "group", "A-1组")
    og.add_edge(conn, a, a1)
    a2 = og.create_object(conn, org_id, "group", "A-2组")
    og.add_edge(conn, a, a2)
    for name, parent in (("学生甲", a1), ("学生乙", a1), ("学生丙", a2), ("学生丁", a2)):
        s = og.create_object(conn, org_id, "user", name)
        og.add_edge(conn, parent, s)
    t = og.create_object(conn, org_id, "user", "张老师")
    t2 = og.create_object(conn, org_id, "user", "李老师")
    t3 = og.create_object(conn, org_id, "user", "王老师")
    conn.commit()

    create_term(conn, org_id, "2026 秋季学期", TERM_FROM, TERM_TO)
    setup_default_slots(conn, org_id, periods_per_day=10, days=7)
    conn.commit()
    cfg = load_slot_config(conn, org_id)

    def add(title: str, targets: list[str], mask: int, teacher: str = t) -> None:
        create_periodic(
            conn,
            NewSchedule(
                title=title,
                org_id=org_id,
                participants={"target": targets, "teacher": [teacher]},
            ),
            slot_bitmap=mask,
            week_parity=0,
            valid_from=TERM_FROM,
            valid_to=TERM_TO,
        )

    def conflicts(label: str) -> int:
        r = scan(conn, org_id, WEEK_FROM, WEEK_TO, cfg=cfg)
        print(f"  {label}: conflicts={len(r.conflicts)}")
        for c in r.conflicts[:4]:
            print(f"      {c.date} mask={c.mask:#x} role={c.role}")
        return len(r.conflicts)

    print("方案 1：走班 A-1 数学 + A-2 英语（同上第 1 节）")
    add("数学（A-1 走班）", [a1], bit(1, 1))
    add("英语（A-2 走班）", [a2], bit(1, 1), teacher=t2)
    n1 = conflicts("期望 0")

    print("方案 2：追加全班语文（第 2 节，与走班不同节）")
    add("语文（全班）", [a], bit(1, 2), teacher=t3)
    n2 = conflicts("期望仍 0")

    print("方案 3：再加全班化学（第 1 节，与走班同节 → 学生真撞车）")
    add("化学（全班）", [a], bit(1, 1))
    n3 = conflicts("期望 > 0（不能漏判）")

    print()
    print(f"结论：{n1=} {n2=} {n3=}")
    ok = (n1 == 0 and n2 == 0 and n3 > 0)
    print("判定：", "通过 ✅" if ok else "不通过 ❌")

    conn.close()
    try:
        os.remove(db_path)
        os.rmdir(tmpdir)
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
