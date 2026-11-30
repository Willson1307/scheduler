"""导入共用内核：编码探测 / 表头解析 / 行数截断 / 幂等计数 / 导入审计。

本文件**不导出 ROUTES**，所以绝不能叫 `api_*.py`（会被 routes.scan() 扫到并拒载）。

为什么单独一个文件（2026-11-29，卡 P0-1）：
  1. `b_import_kernels.py` 已 653 行，再塞对象导入必然破 R6.4 的「超 800 行先拆」。
  2. 三条语义必须**两条导入路径同一套**，各写一遍必然漂移：
       · 同名/同键已存在 → 跳过并计数（不是报错拦死，也不是静默不计数）
       · 超过单次上限 → 截断并告知还剩多少（不是 400 拦死）
       · `#` 开头行 = 说明行，导入时跳过（模板里要能放取值说明）
     漂移的后果：一条路径悄悄跳过、另一条报错，用户无法判断到底发生了什么。
  3. 导入是**批量直接写库**，必须留审计：谁导的、导了多少条、跳过多少条。
     ⛔ 不写 event_log —— 那是试用采集表（`org_kind` 只认 trial/demo、
     `event` 只认 task_*），混进去会污染章程第八条(六)的资格项数据。

隐私红线（R11.3 / R10.8）：审计只记**数量与类型**，不记姓名、班级名、登录名。

只用 Python 标准库。
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3

from .http_api import ApiError

from scheduler.authz import effective_level
from scheduler.db import new_id

#: 单次请求最多处理的数据行数（防一次误传整校把一个请求拖死）
MAX_ROWS = 2000

#: 前端切片块大小。必须 < MAX_ROWS：留出表头与行号偏移的余量，
#: 且一块失败时用户只需重放这一块（配合幂等，重放不会翻倍）。
BATCH_ROWS = 1500

#: 说明行前缀：整行以它开头 → 导入时跳过（模板里的「取值说明」靠这条生效）
COMMENT_PREFIX = "#"

#: 单个名称/登录名的长度上限（防御性，防一行超长文本撑爆列表渲染）
MAX_NAME_LEN = 64


# ---------------------------------------------------------------------------
# 1. 请求体 → 文本（编码探测）
# ---------------------------------------------------------------------------


def decode_csv(body: bytes) -> tuple[str, str]:
    """原始请求体 → (CSV 文本, 编码名)。

    先 utf-8-sig（Excel「CSV UTF-8」带 BOM），失败退 gb18030（Excel 中文默认）。
    两者都失败 → 400，且**必须**提一句 .xlsx：老师最常见的错是把 xlsx 直接上传，
    而 xlsx 是 zip 二进制，任何编码都解不开。原文案只说「编码不对」，
    用户会去改编码，改十次也不会对。
    """
    if not body or not body.strip():
        raise ApiError(400, "缺少请求体：请把 CSV 文件的内容作为请求体直接发送")
    # .xlsx / .xlsm 是 zip 包（魔数 PK\x03\x04）：按编码去试只会得到
    # 「编码不对」，用户改十次编码也不会对。魔数判定是可靠的，先拦在这里。
    if body[:4] == b"PK\x03\x04":
        raise ApiError(
            400,
            "这是 Excel 工作簿（.xlsx），不是文本 CSV，无法直接读取。"
            "请在 Excel 里「另存为 → CSV UTF-8」后再导入",
        )
    try:
        return body.decode("utf-8-sig"), "utf-8-sig"
    except UnicodeDecodeError:
        pass
    try:
        return body.decode("gb18030"), "gb18030"
    except UnicodeDecodeError as exc:
        raise ApiError(
            400,
            "CSV 编码既不是 UTF-8 也不是 GB18030，无法解析。"
            "如果这是 .xlsx 文件，请在 Excel 里「另存为 → CSV UTF-8」后再导入"
            "（xlsx 是压缩包，不是文本，无法直接读取）",
        ) from exc


# ---------------------------------------------------------------------------
# 2. 文本 → 表头 + 数据行
# ---------------------------------------------------------------------------


def parse_table(text: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """CSV 文本 → (表头, [(物理行号, 单元格列表), ...])。

    - 表头 = 第一条非空且非说明行；
    - 空行、整行以 `#` 开头的说明行 → 跳过（行号仍按物理行计）；
    - 行号是**物理行号**：错误提示里报的必须是用户在 Excel 里看到的行号，
      否则用户改错行、越改越乱。
    """
    reader = csv.reader(io.StringIO(text, newline=""))
    rows: list[tuple[int, list[str]]] = []
    for cells in reader:
        line_no = reader.line_num
        if not cells or all(not (c or "").strip() for c in cells):
            continue
        if (cells[0] or "").strip().startswith(COMMENT_PREFIX):
            continue
        rows.append((line_no, [(c or "").strip() for c in cells]))
    if not rows:
        return [], []
    return rows[0][1], rows[1:]


def take_batch(rows: list[tuple[int, list[str]]]) -> tuple[list[tuple[int, list[str]]], bool, int]:
    """按 MAX_ROWS 截断。返回 (保留的行, 是否被截断, 总行数)。

    🔴 超限不是错误：整学期 30 班 × 9 科 × 5 天 ≈ 1350 行已贴边，
    一次导整校必爆 2000。拦成 400 等于「永远导不进去」，
    正确做法是**先写前 2000 行并明确告知还剩多少**，由前端继续推进。
    """
    total = len(rows)
    if total <= MAX_ROWS:
        return rows, False, total
    return rows[:MAX_ROWS], True, total


def next_hint(truncated: bool, total_rows: int, done_rows: int) -> str | None:
    """截断时给前端一句可执行的话（不是「出错了」，而是「接着导多少」）。"""
    if not truncated:
        return None
    rest = total_rows - done_rows
    return (
        f"本次已处理前 {done_rows} 行（单次上限 {MAX_ROWS} 行），"
        f"还剩 {rest} 行：请把第 {done_rows + 1} 行起的内容另存为新文件继续导入"
    )


# ---------------------------------------------------------------------------
# 3. 权限（对象导入比日程导入更敏感：改的是组织树）
# ---------------------------------------------------------------------------


def require_own(conn: sqlite3.Connection, user_id: str, group_id: str, what: str) -> None:
    """该组有效档必须是 own，否则 403。

    只调 authz.effective_level，不自己实现档位比较——口径必须与全站同源
    （admin 本组织短路 own；teacher 天花板 propose，永远到不了 own）。
    为什么对象导入也要 own：改组织树比改课表更敏感——一条错误的学生导入
    会让后续所有按名字解析的课表导入指向错的人，且没有审批流兜底。
    """
    eff = effective_level(conn, user_id, group_id)
    if eff != "own":
        raise ApiError(
            403,
            f"{what}需要该组的 own 档权限（当前 {eff or '无授权'}）。"
            "批量导入是直接写库，不走审批流，仅限管理员执行。",
        )


# ---------------------------------------------------------------------------
# 4. 表结构（幂等，可重入）
# ---------------------------------------------------------------------------


def ensure_import_tables(conn: sqlite3.Connection) -> None:
    """建导入审计表，并给旧库补 `objects.resource_type` 列（幂等）。

    - `import_events` 的 DDL **只在本文件**（不与 schema.sql 各写一遍——
      两处 DDL 必然漂移，漂移后旧库新建出来的表少列、写入直接 500）。
    - `objects.resource_type` 是 ADD COLUMN（R7.3 只准追加）：
      新库由 schema.sql 带出，旧库 / trial 库靠这里的 PRAGMA 探测补齐；
      连跑两次结果一致（第二次探测到列已存在即跳过）。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS import_events ("
        "  id          TEXT PRIMARY KEY,"
        "  org_id      TEXT NOT NULL,"
        "  actor_id    TEXT,"                     # 谁导的（users.id；缺省 NULL）
        "  kind        TEXT NOT NULL,"            # classes/teachers/students/resources/schedules
        "  created     INTEGER NOT NULL DEFAULT 0,"
        "  skipped     INTEGER NOT NULL DEFAULT 0,"
        "  failed      INTEGER NOT NULL DEFAULT 0,"
        "  detail_json TEXT NOT NULL DEFAULT '{}',"
        "  created_at  TEXT NOT NULL DEFAULT (datetime('now'))"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_import_events_org ON import_events(org_id, kind)"
    )
    cols = {row[1] for row in conn.execute("PRAGMA table_info(objects)").fetchall()}
    if "resource_type" not in cols:
        conn.execute("ALTER TABLE objects ADD COLUMN resource_type TEXT")
    conn.commit()


def record_import_event(
    conn: sqlite3.Connection,
    org_id: str,
    actor_id: str | None,
    kind: str,
    created: int,
    skipped: int,
    failed: int,
    detail: dict | None = None,
) -> str:
    """记一条导入审计（只记数量，不记姓名/班级名/登录名：R10.8）。"""
    event_id = new_id("imp")
    conn.execute(
        "INSERT INTO import_events"
        " (id, org_id, actor_id, kind, created, skipped, failed, detail_json)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (
            event_id,
            org_id,
            actor_id,
            kind,
            created,
            skipped,
            failed,
            json.dumps(detail or {}, ensure_ascii=False, sort_keys=True),
        ),
    )
    conn.commit()
    return event_id


# ---------------------------------------------------------------------------
# 5. 模板（带表头 + 取值说明；说明行以 # 开头，导入时自动跳过）
# ---------------------------------------------------------------------------

#: 模板正文。🔴 说明行必须能被 parse_table 跳过，否则用户「照模板填」会全错。
TEMPLATES: dict[str, str] = {
    "schedules": (
        "班级,教师,课程,星期,开始节次,持续节次,教室,生效起始,生效结束,周次\n"
        "高一(1)班,张老师,语文,周五,3,2,教学楼-101,2026-09-01,2027-01-15,每周\n"
        "# 【取值说明】整行以 # 开头 = 说明行，导入时跳过；可以整段保留，不要删本段\n"
        "# 星期：写「周五」或写「5」都行 —— 1=周一 2=周二 3=周三 4=周四 5=周五 6=周六 7=周日\n"
        "# 开始节次：1–16 的整数；持续节次：从开始节次起连上几节，不填默认 1\n"
        "# 周次：每周 / 单周 / 双周，不填默认 每周\n"
        "# 生效起始 / 生效结束：YYYY-MM-DD，不填默认取当前学期首末日\n"
        "# 教室：可不填；填了必须与系统里已有的场地名称完全一致\n"
        "# 表头列名不要改；多出「备注」这类列会被拒绝并回显列名（不静默丢弃）\n"
    ),
    "classes": (
        "名称,上级\n"
        "高一(1)班,高一年级\n"
        "# 【取值说明】\n"
        "# 名称：班级名，必填。同名同上级视为已存在 → 跳过并计数，不会重复建\n"
        "# 上级：可选。填已存在的年级/部门名称；不填则直接挂在「全校」下\n"
        "# 上级不会自动创建：必须是系统里已有的，或出现在本文件更靠前的行\n"
    ),
    "teachers": (
        "姓名,登录名,所属组\n"
        "张老师,zhang_laoshi,高一(1)班\n"
        "# 【取值说明】三列都必填\n"
        "# 姓名：教师姓名\n"
        "# 登录名：唯一，登录用。该登录名已存在 → 跳过该行；同一人教多个组请写多行\n"
        "# 所属组：必须是已存在的班级/年级名称（不会自动创建）\n"
        "# 初始口令由系统随机生成，只在导入结果里出现一次，请当场保存并转告本人\n"
    ),
    "students": (
        "姓名,班级\n"
        "李小明,高一(1)班\n"
        "# 【取值说明】两列都必填\n"
        "# 姓名：学生姓名。同一班级内同名视为已存在 → 跳过并计数，并给出提示\n"
        "# 班级：必须已在系统里（先导班级、再导学生）；不会自动创建班级\n"
        "# 学生默认不开登录账号\n"
    ),
    "resources": (
        "名称,资源类型,容量\n"
        "教学楼-101,普通教室,50\n"
        "# 【取值说明】\n"
        "# 名称：必填。同一组织内同名视为已存在 → 跳过并计数\n"
        "# 资源类型：可选，如 普通教室 / 实验室 / 操场 / 机房\n"
        "# 容量：可选，0–100000 的整数\n"
    ),
}

#: 导入顺序（契约里写清，前端按此引导）：上级先于下级
IMPORT_ORDER = ("classes", "teachers", "students", "resources")


def build_template(kind: str) -> str:
    """按类型取模板正文；未知类型 → 400 并列出合法值。"""
    text = TEMPLATES.get(kind)
    if text is None:
        raise ApiError(
            400,
            f"type 必须是 {'/'.join(TEMPLATES)} 之一，收到 {kind!r}",
        )
    return text


# ---------------------------------------------------------------------------
# 6. 出错行回传（B1，2026-11-29）
# ---------------------------------------------------------------------------

#: 出错行 CSV 的行数上限（与单次导入上限一致；超了这个量本来就得整份重做）
ERRORS_CSV_MAX_ROWS = MAX_ROWS

#: 出错行 CSV 的列名（固定两列在最前，后面接原表头）
ERRORS_CSV_HEAD = ("原文件行号", "错误说明")


def build_errors_csv(
    header: list[str],
    rows: list[tuple[int, list[str]]],
    errors: list[dict],
    line_offset: int = 0,
) -> str:
    """把出错行原样导出成 CSV（原表头 + 一列「错误说明」），供老师下载后直接改。

    为什么要有（而不是只回 `[{line, message}]`）：
      老师在 Excel 里靠行号一行行找，改完再导一次；中间若删了行，行号全变，
      又得重找。直接给一份「只含出错行、带原列值、带原因」的 CSV，
      改完存回去就能重导，行号与内容永远对得上。

    列顺序：`原文件行号`、`错误说明`，然后是**原表头**各列（原值不动）。
    `line_offset`：分批导入时前端传的批偏移，把批内行号换算成原文件行号
      （不传就是批内行号；单批导入时两者相同）。

    ⚠️ 只回给本次请求的已登录会话：**不落库、不进日志、不进 import_events**
    （隐私红线，见本模块头）。
    """
    if not errors:
        return ""
    reasons: dict[int, list[str]] = {}
    for item in errors:
        line = item.get("line")
        if not isinstance(line, int):
            continue
        reasons.setdefault(line, []).append(str(item.get("message") or "").strip())

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")   # CRLF：Excel 双击不乱行
    writer.writerow([*ERRORS_CSV_HEAD, *header])
    emitted = 0
    for line_no, cells in rows:
        if line_no not in reasons:
            continue
        if emitted >= ERRORS_CSV_MAX_ROWS:
            break
        padded = list(cells) + [""] * (len(header) - len(cells))
        writer.writerow(
            [line_no + line_offset, "；".join(reasons[line_no]), *padded[: len(header)]]
        )
        emitted += 1
    return buf.getvalue()


def errors_filename(prefix: str = "导入错误行") -> str:
    """下载用的文件名（前端直接拿它当 a.download；带 .csv 才不会被浏览器改名）。"""
    return f"{prefix}.csv"
