"""对象与名单导入接口（卡 P0-1）+ 导入模板下载（卡 P0-4）。

契约（docs/07 §16）：
    POST /api/import/objects?type=classes|teachers|students|resources&dry_run=false&group=<gid>
        请求体 = CSV 原文（原始字节，不是 JSON）：
            UTF-8（带不带 BOM 都行）优先，解不开退 GB18030。
            🔴 必须按**原始字节**收：先 decode 再传会把 GB18030 直接烧掉，
            Excel「另存为 CSV」默认就是 GB18030。
        权限：该组 own 档（teacher 天花板 propose ⇒ 永远 403）。
        响应 200：{ok,dry_run,type,created,skipped,grants,truncated,total_rows,
                  encoding,errors,warnings,credentials,next_hint}
        响应 400：(400, {ok:false,...,errors:[{line,message}]}) —— 任一行错，
            库内 **0 条新增**，错误列**全部**行号。

    GET /api/import/template?type=schedules|classes|teachers|students|resources
        响应 200：{ok,type,filename,encoding,content} —— content 是 CSV 全文。
        为什么用 JSON 回传而不是直出 text/csv：http_api 只有 `_send_json` 一条
        出口，新增响应类型要改分发层（R5.3 签名固定，不为此动）。前端拿到
        content 后用 Blob 触发下载，浏览器侧体验与直出附件一致。

签名约定（写死，不得改）：handle(method, path, query, body, headers, context=None)。
只用 Python 标准库。
"""

from __future__ import annotations

from . import auth
from . import b3_kernels as K
from . import b_import_common as C
from . import b_import_kernels as B
from . import b_import_objects_kernels as O
from . import config

from .http_api import ApiError


def _one(query: dict, key: str) -> str:
    """query 取值（parse_qs 的值是列表）；缺省/空串 → ""。"""
    return (query.get(key) or [""])[0].strip()


@auth.require_auth
def import_objects(method, path, query, body, headers, context=None):
    """POST /api/import/objects → 200 / 400 / 401 / 403（见模块 docstring）。"""
    object_type = _one(query, "type")
    if not object_type:
        raise ApiError(
            400,
            "缺少参数 type（classes / teachers / students / resources）——"
            "一条路由用 query 区分类型，不做路径参数（R6.2）",
        )
    # dry_run 与 /api/import/csv 同一口径：缺省 true，写库必须显式要求
    dry_run = B.parse_dry_run_query(query)
    csv_text, encoding = C.decode_csv(body)

    conn = config.open_db()
    try:
        # 越权校验 + group → org_id：跨组织 / 无授权一律 403（与 B3/B4 同一出口）
        effective_group, org_id = K.resolve_authorized_org(
            conn, context["user_id"], K.parse_group(query)
        )
        C.require_own(conn, context["user_id"], effective_group, "批量导入对象")
        return O.run_import_objects(
            conn,
            org_id,
            # 审计里的 actor 记 objects.id（与 /api/import/csv 的 created_by 同口径）
            context.get("object_id"),
            object_type,
            csv_text,
            encoding,
            dry_run,
        )
    finally:
        conn.close()


@auth.require_auth
def download_template(method, path, query, body, headers, context=None):
    """GET /api/import/template → 模板 CSV 全文（含表头、示例行、# 取值说明）。"""
    kind = _one(query, "type")
    if not kind:
        raise ApiError(
            400,
            f"缺少参数 type（{'/'.join(C.TEMPLATES)}）",
        )
    content = C.build_template(kind)
    return {
        "ok": True,
        "type": kind,
        "filename": f"导入模板-{kind}.csv",
        # 编码写在响应里：前端要用 utf-8-sig（带 BOM）写 Blob，
        # 否则 Excel 双击打开中文全是乱码，老师会以为模板是坏的。
        "encoding": "utf-8-sig",
        "content": content,
    }


ROUTES = {
    ("POST", "/api/import/objects"): import_objects,
    ("GET", "/api/import/template"): download_template,
}
