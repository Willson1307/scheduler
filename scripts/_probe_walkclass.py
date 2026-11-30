"""A 组可行性探针：走班/分层能否用「班内分组」建模，判定引擎零改动。

临时库跑（禁止碰 data/demo.db、data/trial.db）：默认建到系统临时目录。

建法：
    年级
    ├── A班
    │    ├── A-1 组（学生甲、乙）
    │    └── A-2 组（学生丙、丁）
    └── B班
         ├── B-1 组
         └── B-2 组

同一时段（周一第 1 节）：A-1 排数学、A-2 排英语，参与者分别是分组、不带班。

回答三问（全部用产品代码路径，不是自己写 SQL 判）：
    Q1 域层 scan 冲突数（应为 0）
    Q2 b_export_kernels.collect_rows(class_id=A班) 是否含两条走班课
    Q3 api_schedules._detail(学生甲) 是否看到数学

用法：python scripts/_probe_walkclass.py [--keep]
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from scheduler import object_graph as og  # noqa: E402
from scheduler.db import connect, init_db  # noqa: E402
from scheduler.occupancy import scan  # noqa: E402
from scheduler.schedules import NewSchedule, create_periodic  # noqa: E402
from scheduler.slots import bit, load_slot_config  # noqa: E402
from server import b_export_kernels as EX  # noqa: E402
from server import b3_kernels as B3  # noqa: E402

TERM_FROM = "2026-09-07"
TERM_TO = "2027-01-17"
WEEK = date(2026, 9, 7)


def main() -> int:
    keep = "--keep" in sys.argv
    tmpdir = tempfile.mkdtemp(prefix="walkclass_")
    db_path = os.path.join(tmpdir, "probe.db")

    conn = connect(db_path)
    init_db(conn)

    org_id, root_id = og.create_organization(conn, "走班探针学校")

    def group(name: str, parent: str) -> str:
        oid = og.create_object(conn, org_id, "group", name)
        og.add_edge(conn, parent, oid)
        return oid

    def student(name: str, parent: str) -> str:
        oid = og.create_object(conn, org_id, "user", name)
        og.add_edge(conn, parent, oid)
        return oid

    grade = group("高一年级", root_id)
    a = group("A班", grade)
    b = group("B班", grade)
    a1 = group("A-1组", a)
    a2 = group("A-2组", a)
    b1 = group("B-1组", b)
    b2 = group("B-2组", b)
    s_jia = student("学生甲", a1)
    student("学生乙", a1)
    student("学生丙", a2)
    student("学生丁", a2)
    student("学生戊", b1)
    student("学生己", b2)

    t_math = og.create_object(conn, org_id, "user", "数学老师")
    t_eng = og.create_object(conn, org_id, "user", "英语老师")
    conn.commit()

    # 同一时段：A-1 数学、A-2 英语（参与者是分组，不带班）
    common = dict(
        slot_bitmap=bit(1, 1),
        week_parity=0,
        valid_from=TERM_FROM,
        valid_to=TERM_TO,
    )
    create_periodic(
        conn,
        NewSchedule(
            title="数学（A-1 走班）",
            org_id=org_id,
            participants={"target": [a1], "teacher": [t_math]},
        ),
        **common,
    )
    create_periodic(
        conn,
        NewSchedule(
            title="英语（A-2 走班）",
            org_id=org_id,
            participants={"target": [a2], "teacher": [t_eng]},
        ),
        **common,
    )

    # 没有学期 → 周期日程不展开；没有作息 → 掩码位不落到任何节次
    from scheduler.occupancy import create_term
    from scheduler.slots import setup_default_slots

    create_term(conn, org_id, "2026 秋季学期", TERM_FROM, TERM_TO)
    setup_default_slots(conn, org_id, periods_per_day=10, days=7)
    conn.commit()

    cfg = load_slot_config(conn, org_id)
    report = scan(conn, org_id, WEEK, date(2026, 9, 13), cfg=cfg)

    print("=" * 66)
    print("Q1 冲突数（域层 scan，期望 0）")
    print("=" * 66)
    print(f"  conflicts = {len(report.conflicts)}")
    print(f"  issues    = {len(report.issues)}")
    for iss in report.issues[:5]:
        print(f"    ~ {iss.to_payload()}")
    for c in report.conflicts[:5]:
        print(f"    ! {c.date} mask={c.mask:#x} {c.role} {c.object_id} a={c.schedule_a} b={c.schedule_b}")

    print()
    print("=" * 66)
    print("Q2 导出（collect_rows，class_id=A班，期望含 2 条走班课）")
    print("=" * 66)
    rows_a = EX.collect_rows(conn, org_id, WEEK, a)
    print(f"  rows(A班) = {len(rows_a)}")
    for r in rows_a:
        print(f"    {r['date']} 第{r['idx']}节 {r['class_name']} {r['title']} / {r['teacher']}")
    rows_grade = EX.collect_rows(conn, org_id, WEEK, grade)
    print(f"  rows(高一年级) = {len(rows_grade)}")
    rows_all = EX.collect_rows(conn, org_id, WEEK, None)
    print(f"  rows(不带 class_id，组织口径) = {len(rows_all)}")
    for r in rows_all:
        print(f"    {r['date']} 第{r['idx']}节 班级列={r['class_name']} {r['title']}")

    print()
    print("=" * 66)
    print("Q3 学生视角（_detail(学生甲, 2026-09-07)，期望看到数学）")
    print("=" * 66)
    detail = B3_or_detail(conn, org_id, s_jia, WEEK)
    print(f"  cells = {len(detail.get('cells') or [])}")
    for cell in detail.get("cells") or []:
        titles = [s.get("title") for s in cell.get("schedules") or []]
        print(f"    第{cell['idx']}节 mask={cell['mask']} -> {titles}")

    # 补充：分组是否出现在 /api/groups 的可见集合里
    print()
    print("=" * 66)
    print("附 分组可见性（该组织根组闭包里 kind='group' 的对象）")
    print("=" * 66)
    names = {}
    for name, oid in (("年级", grade), ("A班", a), ("A-1", a1), ("A-2", a2), ("B班", b)):
        names[oid] = name
    print(f"  {names}")

    conn.close()
    if keep:
        print(f"\n库保留在：{db_path}")
    else:
        try:
            os.remove(db_path)
            os.rmdir(tmpdir)
        except OSError:
            pass
    return 0


def B3_or_detail(conn, org_id, object_id, day):
    """走 api_schedules 的内部实现（与 HTTP 同一函数），避免为探针起服务。"""
    from server import api_schedules

    return api_schedules._detail(conn, org_id, object_id, day)


if __name__ == "__main__":
    raise SystemExit(main())
