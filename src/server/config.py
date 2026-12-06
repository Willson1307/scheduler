"""S2 运行配置与环境准备（B1）。

用途与设计意图（答辩口径）：
  1. 「演示日期可注入」是 B1 的红线验收之一：现场演示必须能指定固定日期
     复现同一结果（不能只认"今天"）。因此 Config 的 today 在构造时冻结，
     来源优先级 = 命令行参数 > 环境变量 SCHEDULER_TODAY > 系统当前日期。
     凡是需要"今天"的地方一律读 cfg.today，禁止直接调 date.today()。
  2. seed 的学期起点锚定 cfg.today 所在周的周一（领域层只读，锚定逻辑
     只能放在调用方）——指定任意日期重启服务，库的学期起点与冲突数
     逐字一致，这就是"可复现"的实现方式。
  3. 周六周日槽位：领域层 seed_demo 内部固定 days=5（周一~周五），
     周末缺行会让 mask_for_range() 对周末活动映射出空掩码——等于把
     本项目要解决的核心缺陷在周末场景复发（AGENTS §9b）。领域层不能改，
     因此 ensure_database() 在 seed 之后为每个组织补周末槽位行
     （复制周一作息，enabled=1），属数据行操作，不碰领域代码。
  4. 静态资源版本号由本模块统一导出（AGENTS §8：app.js?v=20261003，
     避免"改了 JS 但浏览器还在用旧版"的现场事故）。

只用 Python 标准库。
"""

from __future__ import annotations

import os
import sqlite3
import sys
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))

from scheduler.db import connect, new_id  # noqa: E402
from scheduler.seeds import seed_demo  # noqa: E402

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 静态资源版本号（AGENTS §8）：前端引用形如 app.js?v=<ASSET_VERSION>。
#: 发版时改这一处即可让所有浏览器拿到新文件（配合 no-cache + ETag）。
#: 🔴 2026-10-10修正：F3b 改了 app.js 后 index.html 侧已递增到 20261011，
#:    但本值漏改→两侧不一致。该不同步**不报错**，只会「改了前端偶尔不生效」，
#:    属静默失效，现场 10/23 演示时最难排查。
#:    改动此值时必须同步核对：grep -n 'app.js?v=' web/index.html
#:
#: 🔴 2026-11-10 第 10+ 个观测日：两侧仍不同（本值 20261011 / index.html 20261012）。
#:    现场前统一到演示准备日 20261110 —— 值变化本身即可强制所有浏览器丢弃旧缓存。
#:    自检命令（两处必须输出同一串）：
#:      grep -n 'ASSET_VERSION = ' src/server/config.py
#:      grep -n 'app.js?v=' web/index.html
#:
#: 2026-11-11 第 11 个观测日：本次接 logo（favicon 也吃同一个版本号），
#:    两侧一起递增到 20261113。
#: 2026-11-12：新增「查空位」面板（secSlots，消费 GET /api/slots）改了 app.js，
#:    两侧再一起递增到 20261114（卡面写的 20261112→20261113 已过期，
#:    基线当时已是 20261113；值一变即强制丢旧缓存，这才是卡面要的效果）。
#: 2026-11-11：新增「问一下」面板（secChat，消费 POST /api/chat）改了 app.js + index.html，
#:    两侧一起递增到 20261115。
#: 2026-11-12：界面上把开发期自证（接口名 / 契约编号）挤出去、技术说明收进底部折叠区，
#:    改了 app.js 与 index.html，两侧一起递增到 20261116。
#: 2026-11-12（卡 runQn7）：对外改名「时之交响 TimeSymphony」+ 首屏状态条 / 卡片对比 /
#:    折叠 / 预设问题芯片，改了 app.js 与 index.html，三处（本值 + app.js?v= + favicon?v=）
#:    一起递增到 20261117。
#: 2026-11-12（队评反馈）：页面改三栏布局 + 字体分层（衬线标题 / 黑体正文 / 等宽数字），
#:    又改了 index.html，三处一起递增到 20261118。
#: 2026-11-12：页头改用「时之交响」图标本体，新增静态资源 web/brand-icon.js，
#:    引用从三处变四处（新增 brand-icon.js?v=），四处一起递增到 20261120。
#:    🔴 那时 main 已经是 20261119（别的 PR 用掉了这个号），沿用同值等于没改 ——
#:    浏览器缓存的 app.js 不会重拉，mountBrandIcon 不存在，页头只剩深色托盘。
#: 2026-11-13（卡 rrr4vM）：周视图格子加「⋯ / 双击」临时微调面板（消费
#:    GET /api/schedules/detail + POST/DELETE /api/exceptions），四处一起到 20261121。
#: 2026-11-13（卡 rrr4vM 追加）：409 带结构化 exception_id + periods 补 new_mask，
#:    前端改用服务端给的掩码（删掉自算），四处一起递增到 20261122。
#:    🔴 本次是合并收口：#29 当时 base 指向 feat/schedule-detail 而非 main，
#:    合完只在分支上，main 缺整块临时微调功能。合并后重新取号，别沿用 20261121。
#: 2026-11-13（卡 r4kJEe）：登录态改 localStorage（12h 滑动 / 24h 上限）+ 退出登录按钮，
#:    改了 app.js 与 index.html，四处一起递增到 20261123。
#:    🔴 20261114 在 11-12 已被 secSlots 用掉 —— 复用旧号等于没改，浏览器不会重拉。
#: 2026-11-15（卡 rHrY9D，v1.1）：消解结果区加「一句人话解释」（async 拉
#:    POST /api/resolve/explain），改了 app.js 与 index.html（新增 .banner.why 样式）。
#:    🔴 20261207 已被 rEz9Ms（冲突列表节次改读 readable）占用 —— 两条分支各自取了
#:    同一个号，合并后前端内容与任何一版都不同，必须重新取号，否则浏览器不重拉。
#:    三处 ?v= 一起递增到 20261208。
#: 2026-11-14（卡 rY3Bpn，F-12）：六个功能区块标题各加「ⓘ 介绍浮层」（悬停 / 聚焦 /
#:    触屏点开），改了 app.js（新增 FEATURE_TIPS + mountFeatureTips）与 index.html（.tip-* 样式）。
#:    🔴 取号时基线是 20261208，我取 20261209；开发期间 main 前进并用掉了 20261209
#:    （#56–#58 那批），合并前重新取号到 **20261210** —— 复用旧号等于没改，浏览器不重拉。
#:    四处 ?v= 一起改。
#: 2026-11-15（卡 chat-fab）：问一下从二级区折叠挪成「常驻 FAB + 右下抽屉」，
#:    改了 app.js 与 index.html。
#:    🔴 20261210 已被 F-12（rY3Bpn）用掉 —— 两条分支各自取到同一个号，合并后前端内容
#:    与任何一版都不同，复用等于没改。重新取号到 **20261211**，四处 ?v= 一起改。
#: 2026-11-15（卡 LOGIN-EASY）：试用反馈「口令看不见 / 每次都要重敲登录名」，
#:    登录框加「显示密码」开关 + 回填上次登录名（只存名，不存口令），
#:    改了 app.js（pwdEye 绑定 + LAST_LOGIN_KEY）与 index.html（.login-eye 样式）。
#:    三处 ?v= 一起递增到 **20261213**。
#: 2026-11-15（卡 CHAT-VS-REQUEST）：队长指出「问一下」和「提要求」是同一个入口、没有解释。
#:    抽屉顶部加常驻提示条「这里只答怎么做，不会改课表」+「去提变更请求 →」直达；
#:    变更请求区标题与说明写清「真改课走这里 / 提新请求的两个入口」；
#:    顺带修掉 id="chatSum" 重复（同一 id 出现两次，抽屉里那份永远不更新）。
#:    又按队长要求**删掉「工具与记录」里那张问一下入口卡**（与 FAB 同一个抽屉 → 多一个入口
#:    就要多解释一遍），二级区剩三块、变更请求跨满整行。
#:    三处 ?v= 一起递增到 **20261214**。
#: 2026-11-15（卡 rw5IzQ）：ⓘ 说明浮层到处乱飘 —— 根因是合并残留的 `=======` 把
#:    `.tip-wrap { position: relative }` 整条规则吞掉，浮层的包含块退化到视口。
#:    删除标记 + app.js 加 placeTip()（下方不足向上翻 / 左右越界夹取 / 不留横向滚动）。
#:    三处 ?v= 一起递增到 **20261215**。
#: 2026-11-15（结果文案口径，三处一起改）：消解结果卡片的数字曾自相矛盾 ——
#:    结果条「已消解 4 处（30 → 0）」把**方案数**当成了**冲突处数**；
#:    明细里「迭代轮数」与「已应用方案数」同屏并列而且是同一个数（后端 `rounds = applied`）；
#:    跳过数 `filtered_out_count` 是**候选方案数**却被写成「30 处」。
#:    改法：① 删掉「迭代轮数」一行（字段仍返回）；② 撤销条改「已应用 N 个调整方案（冲突 30 → 0 处）」；
#:    ③ 跳过数与明细行统一用「个候选方案」。求解器与后端响应一行未动。
#:    三处 ?v= 一起递增到 **20261216**。
#: 2026-11-15（结果区版式收成四行）：键值明细行整块删掉，改成一句「已应用 N 个调整方案」；
#:    跳过数只在下方权限边界提示里说一次；撤销条只留按钮、不再重复数字。
#:    ⚠️ 20261216 已随 PR #63 合入 main 了 —— **同一个版本号不能给两份不同的 app.js**，
#:    否则浏览器拿着缓存里的旧 JS 继续渲染旧版式（项目第 9 次静默失效那类）。
#:    所以这次必须取新号：三处 ?v= 一起递增到 **20261217**。
#: 2026-11-15（卡 rrMot2 · 审批按钮权限口径）：只有「审批」档才出「同意/拒绝」，
#:    没按钮时补一行原因说明。改的是 web/app.js + web/index.html，三处 ?v= 一起递增到 **20261218**。
#: 2026-11-15（卡 NL-ENTRY）：周视图头部加「一句话改课」入口 + 新增 POST /api/nl
#:    （模型可用走模型，不可用走本地规则解析）。三处 ?v= 一起到 **20261220**。
#: 2026-11-15（卡 rH36le）：登录密码错的 401 被当成「会话过期」→ 前端改成
#:    「带 token 的 401 才算过期」，三个 api* 共用一个错误出口。改了 app.js，
#:    三处 ?v= 一起到 **20261221**。
#: 2026-11-28（卡 import-ui）：后端 /api/import/csv 早已可用，但页面上没有入口
#:    ——「学校用不起来」的真因是这一条。新增「批量导入」区块（默认只预检），
#:    改了 app.js 与 index.html，三处 ?v= 一起到 **20261222**。
ASSET_VERSION = "20270106"

#: 产品版本（**给人看**：关于弹层 / 材料 / 答辩口径）。
#:
#: 🔴 与 `ASSET_VERSION` 是两件事，别再混：
#:    · `ASSET_VERSION` 是**缓存键**，只用于 `app.js?v=`；它单调递增即可，
#:      **不是发布日期**（实测 20261201 对应真实日期 2026-11-13，已经超前 ——
#:      把它当日期显示会当场说错话）。
#:    · `APP_VERSION` 是语义版本，回答「这是第几版」；`RELEASE_DATE` 是真日期。
#: 发版时两处一起手改（本文件内相邻，避免漂移）；界面只显示这两个。
#: 2026-11-15（卡 rHrY9D）：AI 只做翻译 —— 入向「话 → 规则 IR」+ 出向「事实 → 人话」，
#: 1.0.1 → 1.1.0（次版本号：新增能力，旧接口与旧字段全部兼容）。
#: 2026-11-29：本轮上线 16 项能力（对象导入 / 导入幂等与截断 / 学期作息 / 导出打印 /
#:    改密与首登闸门 / 令牌期限与吊销 / 账号管理 / 审批三类扩展 / 审计界面 / 性能与文档）。
#:    全部为新增能力且旧接口旧字段兼容 → 次版本号 1.1.0 → 1.2.0。
#:    ⚠️ `ASSET_VERSION` 由各前端提交自行递增（现为 20270104），发版不再统一改它。
#: 2026-12-01：本轮上线三项校园闭环能力（走班分组建模 / 对象不可用时段 / 补课），
#:    均为新增能力、旧接口旧字段兼容 → 次版本号 1.2.0 → 1.3.0。
APP_VERSION = "1.3.0"
RELEASE_DATE = "2026-12-01"

#: 默认数据库：与队长 L8 沙盒演示库同路径，现场「删 data/ → 一条命令 →
#: 30 秒可演示」的闭环由本模块的自动初始化兜底（CP-G）。
DEFAULT_DB_NAME = "demo.db"

#: 演示种子规模：🔴 students_per_class 必须显式传 10（30 名学生 → 23 处冲突，
#: 该数字已写进 README / docs/01 / 报名材料；用默认值 8 会得到 19，对不上）。
SEED_STUDENTS_PER_CLASS = 10


def repo_root() -> str:
    """仓库根（src/server/ 的上两级），路径锚定不受当前工作目录影响。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def monday_of(d: date) -> date:
    """d 所在周的周一。"""
    return d - timedelta(days=d.weekday())


# ---------------------------------------------------------------------------
# 配置对象
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ServerConfig:
    """服务端运行配置。

    today 是冻结字段：进程内构造后不再变化，保证同一日期下
    任何输出（/api/health、学期锚点等）都可复现。
    """

    host: str = "127.0.0.1"
    port: int = 8000
    db_path: str = field(default_factory=lambda: os.path.join(repo_root(), "data", DEFAULT_DB_NAME))
    today: date = field(default_factory=date.today)
    web_root: str = field(default_factory=lambda: os.path.join(repo_root(), "web"))
    asset_version: str = ASSET_VERSION
    #: 展示用版本与发布日期（关于弹层读它）。⛔ 与 asset_version 不互换：
    #: 前者是缓存键（不是日期），后者才是给人看的东西。
    version: str = APP_VERSION
    release_date: str = RELEASE_DATE
    seed_if_missing: bool = True  # 库文件不存在时自动初始化演示数据
    #: 🔴 2026-12-06（卡 fix/today-follows-clock）：today 是否**钉死**。
    #:
    #:   True（默认）—— 进程内不跟随系统日期。这是**向后兼容的默认**：
    #:            直接 `ServerConfig(today=…)` 构造的场景（单测、演示脚本）语义不变。
    #:   False      —— 生产路径：`load_config()` 在**没有**显式 `--today` /
    #:            `SCHEDULER_TODAY` 时把它设成 False，`get_current_config()`
    #:            每次取用都会对齐系统日期。
    #:
    #: 为什么必须有这个开关：2026-12-06 线上实测 `server_date=2026-12-06` ——
    #: 时钟瞬间错乱时服务正好启动，`today` 被冻结成非法日期；即使时钟恢复，
    #: 不重启也永远不改。补这一个开关即可同时满足「生产跟表走、演示可复现」。
    today_pinned: bool = True
    #: 演示模式（docs/17 §1 事故一加固）：True 时 run_server 把 today 固定到
    #: 学期第 1 周（读库 terms.start_date），避免消解窗口随系统日期漂移、
    #: 现场扫不到冲突还不报错。
    demo: bool = False


def _system_today() -> date:
    """系统日期。单独一层是为了可测：测试注入这个函数即可模拟「跨天」。

    ⛔ 不要在各业务模块里直接调 `date.today()`（AGENTS：一律读 cfg.today），
       否则「未钉死时跟随系统日期」这一条就管不住那些调用点。
    """
    return date.today()


def _parse_today(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"--today / SCHEDULER_TODAY 需要 YYYY-MM-DD，收到 {value!r}") from exc


def load_config(argv: list[str] | None = None) -> ServerConfig:
    """解析配置：命令行参数 > 环境变量 > 默认值。

    命令行：--host --port --db --today --web --no-seed
    环境变量：SCHEDULER_HOST / SCHEDULER_PORT / SCHEDULER_DB /
              SCHEDULER_TODAY / SCHEDULER_WEB / SCHEDULER_NO_SEED
    """
    import argparse

    parser = argparse.ArgumentParser(description="时之交响 TimeSymphony · 服务端（本地运行，断网可用）")
    parser.add_argument("--host", default=None, help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=None, help="监听端口，默认 8000；0 = 随机分配")
    parser.add_argument("--db", default=None, help="SQLite 数据库路径，默认 <仓库根>/data/demo.db")
    parser.add_argument(
        "--today",
        default=None,
        help="演示日期注入（YYYY-MM-DD）：固定服务端的『今天』，"
        "现场演示用固定日期复现同一结果；不传则用系统当前日期",
    )
    parser.add_argument("--web", default=None, help="前端静态资源目录，默认 <仓库根>/web")
    parser.add_argument(
        "--no-seed",
        action="store_true",
        default=None,
        help="库文件不存在时也不自动初始化（报错退出，用于连已有库）",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        default=None,
        help="演示模式：把『今天』固定到学期第 1 周（读库 terms.start_date，"
        "不硬编码日期），并打印当前窗口与本窗口冲突数——"
        "根治『不带 --today 窗口漂移、冲突扫不到还不报错』的静默事故（docs/17 §1）",
    )
    args = parser.parse_args(argv)

    env = os.environ
    host = args.host or env.get("SCHEDULER_HOST") or "127.0.0.1"

    port_raw = args.port if args.port is not None else env.get("SCHEDULER_PORT")
    port = int(port_raw) if port_raw not in (None, "") else 8000

    db_path = args.db or env.get("SCHEDULER_DB") or os.path.join(repo_root(), "data", DEFAULT_DB_NAME)

    today_raw = args.today or env.get("SCHEDULER_TODAY")
    today = _parse_today(today_raw) if today_raw else _system_today()

    web_root = args.web or env.get("SCHEDULER_WEB") or os.path.join(repo_root(), "web")

    no_seed = args.no_seed if args.no_seed is not None else bool(env.get("SCHEDULER_NO_SEED"))
    demo = args.demo if args.demo is not None else bool(env.get("SCHEDULER_DEMO"))

    return ServerConfig(
        host=host,
        port=port,
        db_path=os.path.abspath(db_path),
        today=today,
        web_root=os.path.abspath(web_root),
        seed_if_missing=not no_seed,
        today_pinned=bool(today_raw),
        demo=demo,
    )


# ---------------------------------------------------------------------------
# 进程内当前配置（供 api_*.py 读取，避免把资源塞进 handle 的固定签名）
# ---------------------------------------------------------------------------

_current: ServerConfig | None = None


def set_current_config(cfg: ServerConfig) -> None:
    global _current
    _current = cfg


def get_current_config() -> ServerConfig:
    """取当前配置。**未钉死 today 时跟随系统日期**（2026-12-06 修）。

    常驻服务不能把「今天」停在启动那天：2026-12-06 线上实测时钟瞬间错乱，
    服务正好在那时启动，`server_date` 被冻结成 `2026-12-06`；时钟恢复后
    不重启也永远不改，且不报任何错 —— 用户只会看到错误的周。

    钉死条件（`today_pinned=True`）：显式 `--today` / `SCHEDULER_TODAY`，或 `--demo`。
    那些场景要的是**可复现**，不能跟着系统日期走。
    """
    global _current
    if _current is None:
        raise RuntimeError("服务端配置尚未初始化（run_server 启动时会调用 set_current_config）")
    if _current.today_pinned:
        return _current
    today = _system_today()
    if _current.today != today:
        # 只换 today，其余字段（db_path 等）原样保留；用 replace 而不是就地改，
        # 因为 ServerConfig 是 frozen dataclass，且避免多线程读到半改状态。
        _current = replace(_current, today=today)
    return _current


def open_db() -> sqlite3.Connection:
    """按当前配置打开一个新连接（调用方负责 close）。

    多线程服务下每请求新建连接（SQLite 本地开销极小），
    规避 sqlite3 的同线程限制，不需要全局锁。
    """
    return connect(get_current_config().db_path)


# ---------------------------------------------------------------------------
# 数据库准备（含 B1 两条红线）
# ---------------------------------------------------------------------------

def ensure_user_columns(conn: sqlite3.Connection) -> int:
    """给旧库补 `users.must_change_password`（幂等，返回本次补了几列）。

    为什么需要：`init_db` 只在**库文件不存在**时建表，已存在的 data/*.db
    （demo/trial）不会因为 schema.sql 加了一列就自动有 —— 首登改密闸门要读它，
    缺列会让所有请求 500，而 /api/health 仍 200（假绿灯）。
    做法与 b_import_common.ensure_import_tables 同一范式：PRAGMA 探测 + ADD COLUMN，
    ⛔ 不用 try/except pass —— 那会把列名拼错一起吞掉。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    added = 0
    if "must_change_password" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
        )
        added += 1
    if "token_version" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"
        )
        added += 1
    if added:
        conn.commit()
    return added


def ensure_schedule_columns(conn: sqlite3.Connection) -> int:
    """给旧库补 `schedules.makeup_of`（卡 C，幂等，返回本次补了几列）。

    为什么需要：`init_db` 只在**库文件不存在**时建表；已存在的 demo/trial 库
    不会因为 schema.sql 多了一列就自动有 —— 导出要读这一列标「补课」，
    缺列会整条导出 500，而 /api/health 仍 200（假绿灯，本项目最痛的形态）。
    范式同 `ensure_user_columns`：PRAGMA 探测 + ADD COLUMN，⛔ 不用 try/except pass。
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(schedules)").fetchall()}
    if "makeup_of" in cols:
        return 0
    conn.execute("ALTER TABLE schedules ADD COLUMN makeup_of TEXT")
    conn.commit()
    return 1


def ensure_weekend_slots(conn: sqlite3.Connection) -> int:
    """为每个组织的周六（6）、周日（7）补槽位行，返回补入行数。

    规则数据化（AGENTS §1b）：周末作息 = 复制该组织周一的行，enabled=1。
    周一改了作息，周末跟着变——改数据不改代码。
    已有周末行的组织不动（尊重既有配置）。
    """
    added = 0
    org_ids = [r["id"] for r in conn.execute("SELECT id FROM organizations").fetchall()]
    for org_id in org_ids:
        for dow in (6, 7):
            n = conn.execute(
                "SELECT COUNT(*) AS c FROM period_slots WHERE org_id = ? AND day_of_week = ?",
                (org_id, dow),
            ).fetchone()["c"]
            if n:
                continue
            rows = conn.execute(
                "SELECT idx, name, start_time, end_time FROM period_slots "
                "WHERE org_id = ? AND day_of_week = 1 ORDER BY idx",
                (org_id,),
            ).fetchall()
            for r in rows:
                conn.execute(
                    "INSERT INTO period_slots "
                    "(id, org_id, day_of_week, idx, name, start_time, end_time, enabled) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                    (new_id("slot"), org_id, dow, r["idx"], r["name"], r["start_time"], r["end_time"]),
                )
                added += 1
    if added:
        conn.commit()
    return added


def ensure_database(cfg: ServerConfig) -> dict:
    """按配置准备数据库，返回初始化报告（doctor 亦断言该路径）。

    - 库文件不存在：init（seed_demo 内部建表建组织）→ 补周末槽位。
      seed 的 term_start 锚定 cfg.today 所在周周一 → 日期可注入、结果可复现。
    - 库文件已存在：直接使用；但无论新旧库都跑一遍 ensure_weekend_slots，
      覆盖「旧库只有 5 天槽位」的情况（幂等，已有行不动）。
    - seed_if_missing=False 且库不存在：抛 FileNotFoundError，明确报错。
    """
    if not os.path.exists(cfg.db_path):
        if not cfg.seed_if_missing:
            raise FileNotFoundError(
                f"数据库不存在且已禁用自动初始化：{cfg.db_path}\n"
                f"（先跑 python scripts/reset_demo.py 重建演示库，或去掉 --no-seed）"
            )
        os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
        conn = connect(cfg.db_path)
        try:
            info = seed_demo(
                conn,
                classes=3,
                students_per_class=SEED_STUDENTS_PER_CLASS,
                teachers=9,
                rooms=4,
                term_start=monday_of(cfg.today).isoformat(),
            )
        finally:
            conn.close()
        created = True
    else:
        created = False

    conn = connect(cfg.db_path)
    try:
        user_columns_added = ensure_user_columns(conn)
        ensure_schedule_columns(conn)   # 卡 C：schedules.makeup_of（幂等）
        weekend_added = ensure_weekend_slots(conn)
    finally:
        conn.close()

    return {
        "created": created,
        "weekend_slots_added": weekend_added,
        "user_columns_added": user_columns_added,
        "db_path": cfg.db_path,
    }
