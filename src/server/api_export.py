"""课表导出接口：GET /api/export/schedules（卡 B3）。

契约（docs/07 §18）：
    GET /api/export/schedules?group=<gid>&week=YYYY-MM-DD&object_id=<gid>&format=csv|print

    format=csv（缺省）→ 200 {"ok":true,"filename":"课表-高一(1)班-2026-09-14.csv",
                            "encoding":"utf-8-sig","content":"<CSV 全文>","count":N}
    format=print      → 200 print_payload（一页一班：days/periods/classes[].rows）

    CSV 列：日期、星期、节次、班级、课程、教师、教室。
    **一行 = 一个 (日期, 节次, 班级)** —— 见 b_export_kernels 模块头（队长 2026-11-29 裁定）。

权限：读也走组授权。`view` 档就能导自己可见的组；跨组织 / 未授权组 → 403（不是空表）。
      `object_id` 给了时必须属于该 org，否则 404 —— 不能拿别班 id 导出未授权数据。

为什么 CSV 用 JSON 回 content：`http_api` 只有 `_send_json` 一条出口（R5.3 签名固定），
不为下载改分发层；前端用 Blob 触发下载，体验与直出附件一致（同 §16 模板）。
"""

from __future__ import annotations

from . import auth
from . import b3_kernels as K
from . import b_export_kernels as E
from . import config
from .http_api import ApiError


def _one(query: dict, key: str) -> str:
    return (query.get(key) or [""])[0].strip()


@auth.require_auth
def export_schedules(method, path, query, body, headers, context=None):
    """GET /api/export/schedules → 200（见模块 docstring）。"""
    fmt = _one(query, "format") or "csv"
    if fmt not in ("csv", "print"):
        raise ApiError(400, f"format 只能是 csv 或 print，收到 {fmt!r}")

    conn = config.open_db()
    try:
        _group, org_id = K.resolve_authorized_org(conn, context["user_id"], K.parse_group(query))

        class_id = _one(query, "object_id") or None
        if class_id:
            row = conn.execute(
                "SELECT kind FROM objects WHERE id = ? AND org_id = ?", (class_id, org_id)
            ).fetchone()
            if row is None:
                # 不存在与不属于本组织同样处理：不泄露「别处存在这个 id」
                raise ApiError(404, "对象不存在或不属于当前组织")
            if row["kind"] != "group":
                raise ApiError(400, "object_id 必须是班级（group）—— 导出按班成行")

        cfg = config.get_current_config()
        monday = E.parse_week(_one(query, "week"), cfg)
        rows = E.collect_rows(conn, org_id, monday, class_id)

        if fmt == "print":
            return E.print_payload(conn, org_id, monday, rows)

        label = class_id and "单班" or "全组"
        filename = f"课表-{label}-{monday.isoformat()}.csv"
        return {
            "ok": True,
            "filename": filename,
            "encoding": "utf-8-sig",
            "content": E.rows_to_csv(rows),
            "count": len(rows),
        }
    finally:
        conn.close()


ROUTES = {
    ("GET", "/api/export/schedules"): export_schedules,
}
