"""课表导出内核（卡 B3）：一周 × 一个组 → 可打印/可排序的行。

为什么必须后端聚合，不能前端拿 `/api/schedules` 拼：
  那个接口返回的是**对象维度的格子**（`grid` 是 `对象|日期 → 掩码`，`titles` 是
  `对象|日期|节次 → 课程名数组`）。它没有班级名、没有教师、没有教室，
  而且 `titles` 组装时**去重把 schedule_id 丢了** —— 同名两门课会被合并成一条。
  用它拼导出，要么缺列，要么把两门课当成一门。所以这里直接读源表。

行粒度（2026-11-29 队长裁定）：**一个 (日期, 节次, 班级) 一行**。
  理由：学校拿到导出要「按班打印 / 按班筛选」。一行塞「1班/2班/3班」在 Excel 里
  既不能排序也不能透视，等于把问题丢给老师。
  推论：年级大会（参与者 = 3 个班）在 3 个班的文件里各出现 1 行，且「班级」列只有一个班名。

只用 Python 标准库。
"""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import date, timedelta

from .http_api import ApiError

from scheduler.occupancy import build_occupancy
from scheduler.slots import decode_mask, load_slot_config

#: 导出列（顺序固定，Excel 里直接可读）
CSV_HEADER = ("日期", "星期", "节次", "班级", "课程", "教师", "教室")

#: 一周导出几天（与周视图一致：周一到周五）
WEEK_DAYS = 5

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _names(conn: sqlite3.Connection, ids: set[str]) -> dict[str, str]:
    """id → name 批量取值（一次查询；逐个查会变成 N+1）。"""
    if not ids:
        return {}
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT id, name FROM objects WHERE id IN ({placeholders})", tuple(ids)
    ).fetchall()
    return {r["id"]: r["name"] for r in rows}


def collect_rows(
    conn: sqlite3.Connection,
    org_id: str,
    monday: date,
    class_id: str | None = None,
) -> list[dict]:
    """该组（或某个班）这一周的课，按 (日期, 节次, 班级) 展开成行。

    `class_id` 给定时只导出这一个班（前端「当前查看对象」是班级时用）。
    """
    days = [monday + timedelta(days=i) for i in range(WEEK_DAYS)]
    slot_cfg = load_slot_config(conn, org_id)
    # 🔴 expand_groups=False：展开会员会把「一个班的课」变成「每个学生一条」，
    #    导出一周就是几百行重复内容。导出要的是班级维度，不是学生维度。
    entries = build_occupancy(
        conn, org_id, days[0], days[-1], cfg=slot_cfg, expand_groups=False
    )

    # (schedule_id, date) → 掩码 + 目标班/教师/场地 集合
    grouped: dict[tuple[str, date], dict] = {}
    for e in entries:
        bucket = grouped.setdefault(
            (e.schedule_id, e.date),
            {"mask": 0, "targets": set(), "teachers": set(), "rooms": set()},
        )
        bucket["mask"] |= e.mask
        if e.role == "teacher":
            bucket["teachers"].add(e.object_id)
        elif e.role == "target":
            bucket["targets"].add(e.object_id)
        else:
            bucket["rooms"].add(e.object_id)

    if not grouped:
        return []

    titles = {
        r["id"]: r["title"]
        for r in conn.execute("SELECT id, title FROM schedules WHERE org_id = ?", (org_id,)).fetchall()
    }
    all_ids: set[str] = set()
    for b in grouped.values():
        all_ids |= b["targets"] | b["teachers"] | b["rooms"]
    names = _names(conn, all_ids)

    rows: list[dict] = []
    for (schedule_id, day), bucket in grouped.items():
        targets = sorted(bucket["targets"])
        if class_id is not None:
            targets = [t for t in targets if t == class_id]
        if not targets:
            continue
        teacher = "、".join(sorted(names.get(t, t) for t in bucket["teachers"]))
        room = "、".join(sorted(names.get(r, r) for r in bucket["rooms"]))
        title = titles.get(schedule_id, "")
        for target in targets:
            for _dow, idx in decode_mask(bucket["mask"]):
                rows.append(
                    {
                        "date": day.isoformat(),
                        "weekday": _WEEKDAY_CN[day.weekday()],
                        "idx": idx,
                        "class_id": target,
                        "class_name": names.get(target, target),
                        "title": title,
                        "teacher": teacher,
                        "room": room,
                    }
                )
    rows.sort(key=lambda r: (r["date"], r["idx"], r["class_name"], r["title"]))
    return rows


def rows_to_csv(rows: list[dict]) -> str:
    """行 → CSV 文本。CRLF；BOM 由前端 `downloadCsv` 统一补（三处下载共用一处）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(CSV_HEADER)
    for r in rows:
        writer.writerow(
            [
                r["date"],
                r["weekday"],
                str(r["idx"]),
                r["class_name"],
                r["title"],
                r["teacher"],
                r["room"],
            ]
        )
    return buf.getvalue()


def print_payload(
    conn: sqlite3.Connection, org_id: str, monday: date, rows: list[dict]
) -> dict:
    """打印视图：一页一班。返回按班分组的行 + 本周作息时段（表头显示几点到几点）。"""
    slot_cfg = load_slot_config(conn, org_id)
    by_idx: dict[int, dict] = {}
    for (_dow, idx), slot in slot_cfg.slots.items():
        if not slot.get("enabled"):
            continue
        by_idx.setdefault(
            idx,
            {
                "idx": idx,
                "name": slot.get("name") or "",
                "start": slot["start_time"],
                "end": slot["end_time"],
            },
        )
    periods = [by_idx[k] for k in sorted(by_idx)]

    by_class: dict[str, dict] = {}
    for r in rows:
        bucket = by_class.setdefault(
            r["class_id"], {"id": r["class_id"], "name": r["class_name"], "rows": []}
        )
        bucket["rows"].append(r)
    classes = sorted(by_class.values(), key=lambda c: c["name"])

    days = [
        {"date": (monday + timedelta(days=i)).isoformat(), "weekday": _WEEKDAY_CN[i]}
        for i in range(WEEK_DAYS)
    ]
    return {
        "ok": True,
        "week": {"from": days[0]["date"], "to": days[-1]["date"]},
        "days": days,
        "periods": periods,
        "classes": classes,
        "count": len(rows),
    }


def parse_week(raw: str | None, cfg) -> date:
    """周参数 → 该周周一。空 → 当前窗口周一。非法 → 400。"""
    from . import b3_kernels as K

    if not raw or not raw.strip():
        return K.resolve_window(cfg)[0]
    text = raw.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ApiError(400, f"week {text!r} 不是合法日期（要 YYYY-MM-DD，任何一天都行）")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ApiError(400, f"week {text!r} 不是合法日期") from exc
    return parsed - timedelta(days=parsed.weekday())
