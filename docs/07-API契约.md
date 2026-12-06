# API 契约（**v1.0 已冻结**）

> **用途**：冻结 6 个接口的 URL / 方法 / 请求体 / 响应体 / 错误码。
> **负责人**：张晋嘉（独此一嘉 · **后端**，2026-09-30 分工对调后归后端）。
> ✅ **状态：已冻结 v1.0**（2026-10-01 晚，队长逐项拍板 8 处待填，全文件 `待填` 归零）。
> 前端可照本契约用 mock JSON 开工，不必等后端。
> 🔴 **改契约＝改两边**：任何字段变更必须更新本文件并在群里说明，**不允许口头改**。
> 🔴 **留灵活性是硬要求**（队长 2026-10-01）：见文末 **§12 灵活性与向前兼容**，
> 前端**必须**按该节实现"遇到未知值不崩"，否则后续任何扩展都会变成返工。
> **为什么必须先冻结它**：前端（T4）要用 **mock JSON** 并行开发，不必等后端 T3 完成；
> 契约不冻结，三人并行就是空谈。

## 填写规则

1. 每个接口写清：**路径、方法、请求体字段（含类型）、响应体字段（含类型）、可能的错误码**。
2. 字段一旦定稿，**变更必须更新本文件并在群里说明**，不允许口头改。
3. 拿不准的字段**不许瞎填**（前端会照着写死），必须在字段旁写明疑问并找队长拍板。

> ⚠️ 本文件**刻意不出现** `TBD` /「待填」这类字面量（包括规则说明里也不写），
> 否则自动化检查会把规则说明误判成未填项。历史用法见 §变更记录。

## 通用约定

- 认证：`Authorization: Bearer <token>`；未登录统一 **401**（响应体**不带** `WWW-Authenticate` 头）。
- 当前组：`?group=<group_id>` 或 `X-Group` 请求头；缺省走隐式模式（对所有祖先组取最高 level）。
- 统一错误体：`{"error":{"code":"...","message":"..."}}`
- 拒绝语义：**越权访问具体资源 → 404**（不泄露资源是否存在）｜**档位不足 → 403**｜**参数不合法 → 400**
- 日期用 ISO（`2026-09-23`），槽位掩码用十六进制字符串，周次奇偶用整数 0/1/2。

---

## 1. POST /api/login

| 项 | 内容 |
|---|---|
| 请求 | `{"login": "admin", "password": "admin123"}` |
| 响应 200 | `{"token": "...", "user": {"id","login","global_role"}, "default_group_id": "..."}` |
| 响应 401 | `{"error":{"code":"bad_credentials","message":"登录名或密码错误"}}` |
| 响应 429 | **（2026-10-25 升级）**双层限频：① `(login, 客户端IP)` 组合锁——同组合连续失败 5 次 → 只锁该组合 60 秒，`{"error":{"code":"locked",...}}`；② 单 IP 60 秒内第 31 次起登录请求 → `{"error":{"code":"rate_limited",...}}` + `Retry-After: 60` 响应头。别人（别的 IP）登录同一账号不受影响。IP 仅内存限流，不落库、不进埋点/日志/响应体 |

🔴 **响应中绝不回传 `password_hash`。**

✅ **已定（队长 2026-10-01）**：`default_group_id` ＝ **该用户所在的最高组**。

**精确定义（按此实现）**：

1. 取该用户**有授权**（`level ≥ view`）的**全部组**；
2. 在其中取**沿对象图祖先链层级最高**的那个（最靠近根，即到根 `depth` 最小）；
   → 管理员 → 根组「全校」；年级组长 → 该年级；任课教师 → 其所属最高层级组。
3. **并列时**（多个组层级相同）依次比较：① 权限档位 `level` 高的优先；② `group_id` 字典序小的优先。
   → 目的：**保证结果确定**，避免每次登录显示的组不一样。

⚠️ 若队长本意是「权限最高」而非「层级最高」，请纠正——这两者在跨年级任课教师身上会不同。

---

## 2. GET /api/groups

| 项 | 内容 |
|---|---|
| 请求 | 无参 |
| 响应 200 | `[{"group_id","name","level","member_count","parent_name"}]` |
| 说明 | **只返回我有授权（含继承）的组**；未授权的组**根本不列出**（不是灰掉） |

✅ **已定（队长 2026-10-01）：要**。`member_count` 本期实现，组列表显示人数。
（因此 §7.4 泄压阀第 2 顺位「砍 member_count」**不再生效**，改由 §7.4 后续顺位顶上。）

---

## 3. GET /api/objects?group=

| 项 | 内容 |
|---|---|
| 请求 | `group`（可选） |
| 响应 200 | `[{"id","kind","name","parent_ids":[...]}]` |
| 说明 | 只返回**当前组闭包内**的对象 |

✅ **已定（队长 2026-10-03 修正）**：`kind ∈ {group, user, resource}` —— **只有三个值**。
（依据：`schema.sql` 中 `objects.kind` 的 CHECK 约束与注释均为三值，`organization` 是**独立表** `organizations`，不进 `objects`。）

> 🔴 **勘误说明（2026-10-03）**：本节原写「四值（含 organization）」并标注「按原本定义」，**该结论有误** ——
> 它把"`schema.sql` 一致"当成了依据，但实际 `schema.sql:36` 注释与 `schema.sql:45` CHECK 都只允许三值。
> 若后端按四值实现并写入 `kind="organization"`，会被 CHECK 约束直接拒绝（`IntegrityError`）。
> **正确做法：组织本身不进 `objects`，其对应的"根组"以 `kind="group"` 出现在 `/api/groups` 结果中。**

⚠️ 将来若新增取值 → 属**非破坏性变更**（须同步改 `schema.sql` CHECK），前端按 §12 用默认样式降级渲染。

---

## 4. GET /api/schedules?group=&week=

| 项 | 内容 |
|---|---|
| 请求 | `group`（可选）、`week`（ISO 日期，缺省为本周） |
| 响应 200 | `{"objects":[...], "days":["2026-09-21",...], "grid": {"<object_id>|<date>": "<mask_hex>"}}` |
| 说明 | **前端只渲染，不做位运算**；mask 必须与 `slots.decode_mask` 一致 |

✅ **已定（队长 2026-10-01）**：

- **grid key 格式＝竖线分隔**：`"<object_id>|<date>"`，例 `"obj_3b7|2026-10-05"`。
  🔴 前端按 `|` 拆分；**后端不得改用其他分隔符**（改了页面全空）。
  ⚠️ `object_id` 本身**不含** `|`（建对象时约束），保证拆分无歧义。
- **`week` 缺省＝本周**，以**周一为一周起点**（ISO）；`week` 传该周内任一日期即可，服务端自行归到周一。

---

### 4.1 GET /api/schedules/detail?group=&object_id=&date=（2026-11-13 新增，卡 rYoMa7）

> 只读接口。**不改 §4 的任何字段与行为**——§4 已冻结，契约测试裸调它。

| 项 | 内容 |
|---|---|
| 请求 | `group`（可选，同 §4 口径）、`object_id`（必填）、`date`（必填，ISO `YYYY-MM-DD`） |
| 响应 200 | `{"object_id":"obj_x","date":"2026-09-09","day_of_week":3,"periods":[...],"cells":[...]}` |
| 401 | 未登录（`@require_auth`，嵌套错误体） |
| 403 | `group` 越权（`resolve_authorized_org`，与 §4 同源） |
| 404 | `object_id` 不存在 **或** 不属于该组织 |
| 400 | `object_id` / `date` 缺失，`date` 格式非法（含 `20260909` 无连字符、`2026-02-30` 不存在） |

**为什么要有它**：§4 的 `grid` 值是**按位或后**的掩码，拿不到 `schedule_id`。
前端双击一格要挂「取消 / 改点」例外时，不知道该取消哪条日程；「改到第 N 节」
也拿不到**当天实际生效**的节次清单（换作息那天节次会变）。

响应体：

```json
{"object_id": "obj_772ed3e4d9bd4e05",
 "date": "2026-09-09",
 "day_of_week": 3,
 "periods": [{"idx": 1, "name": "第1节", "start": "08:00", "end": "08:45", "enabled": true}],
 "cells": [{"idx": 1, "mask": "0x000002",
            "schedules": [{"id": "sch_a761a1b784be4d23", "title": "（冲突演示）高一(1)班 物理",
                           "kind": "periodic", "role": "target"},
                          {"id": "sch_ce36b60ceea44a97", "title": "全年级大会",
                           "kind": "once", "role": "participant"}]}]}
```

> **`periods[].new_mask`（2026-11-13 追加，纯新增字段）**：这一节作为 `move` 目标时
> 应传的单日掩码，格式与 `cells[].mask` 完全一致（`0x%06x`，第 1 节 = `0x000002`）。
> 前端「改到第 N 节」直接取它，⛔ 不要自己 `1 << N` 算 —— 空白节次在 `cells` 里
> 没有对应值，这个字段就是为了让「mask 由服务端给」这条约束在改点场景也成立。

**五条口径（写死，不得自改）**：

| # | 口径 | 理由 |
|---|---|---|
| 1 | `cells[].schedules` 恒为**数组** | 一格被多条日程同时占用**就是冲突本身**。给单对象等于替前端静默挑一条，取消掉一条后另一条还在撞，老师以为调好了 |
| 2 | 每条 schedule 必带 `kind` | §11 的 `POST /api/exceptions` 对 `kind != 'periodic'` 直接 400。once 活动（如「全年级大会」）挂双击必炸，前端靠这个字段决定能不能点 |
| 3 | `object_id` 不属于该组织 → **404** | 返回 200 + 空 `cells` 等于告诉前端「这天没课」，是静默失效。404 也不泄漏别组织是否有该 id |
| 4 | `mask` = **单日掩码**（1-based，第 N 节 → 位 N，`0x000002` = 第 1 节） | 与 §4 的 `grid`、§11 的 `new_mask` 同一口径。`OccupancyEntry.mask` 是**周位序**（周三第 1 节 = `0x100000000`），直接透出会与 grid 对不上、页面整体错位且不报错 |
| 5 | `cells` **只给有占用的节次**；空白节次不出现在 `cells` 里，但仍出现在 `periods` 里 | 「有这一节、只是空着」与「这天没这一节」是两件事，不能混 |

**数据来源（同源，不另写一套展开）**：

| 字段 | 来源 |
|---|---|
| `cells` | `occupancy.build_occupancy(conn, org_id, date, date)` → 按 `object_id + date` 过滤 → `decode_mask` 拆位聚合 |
| `periods` | `load_exceptions` → `effective_slot_config(exc, cfg, iso)` → `enabled_slots(dow)` |
| `day_of_week` | **生效**周几：调休日取 `as_of_dow`，否则取 `date.isoweekday()` |
| 403 | `b3_kernels.resolve_authorized_org`，与 §4 完全同源 |

🔴 两条容易走偏的地方：

1. **`periods` 不许直接查 `period_slots` 或 `set_slots`**。真相链是
   `period_slots`（默认作息）→ `period_sets/set_slots`（special 日换作息）
   → `effective_slot_config` 决定当天用哪套。硬编码 1..10 或查单表，
   会在换作息那天给出**不存在的节次**（排不进去、接口 200、零报错）。
   只给 `enabled = 1` 的节次，与 `SlotConfig.day_mask()` 同一份过滤，
   所以 `periods` 的 idx 集合恒等于「占用掩码可能命中的位」。
2. **`day_of_week` 与 `periods` 必须同源**。调休日（周六按周一上课）若用
   `isoweekday()` 取节次，就会拿周六的槽位去配周一的占用 → periods 与 cells
   对不上、页面错位且不报错。`expand_periodic` 用的是 `as_of_dow`，本接口照抄。

**只读保证**：不写任何表、不新增 POST。`cells` 排序为 `idx` 升序、
`schedules` 按 `(id, role)` 全序 ⇒ 同一请求两次调用逐字一致
（日程 id 是 uuid，不定序会让同格两条日程顺序随机）。

---

### 4.2 POST /api/chat 的 `rule` 字段 + POST /api/resolve/explain（2026-11-15 纯追加，卡 rHrY9D）

> 🔴 本节是 **v1.1 追加**，只新增字段与新路由，**不改动上面任何一条既有约定**。
> `mode` 取值仍是 `llm` / `retrieval` / `template` 三态，没有新增枚举。

**（1）POST /api/chat 响应新增两个字段（只增不改）**

```json
{"answer":"...","sources":[{"doc":"docs/30","section":"§3"}],
 "mode":"llm","degraded":false,
 "grounded":true,
 "rule":{"intent_id":"conflict_why","slots":{"object":"高一(1)班","query":"conflicts"},
         "source":"model"}}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `grounded` | bool | 恒 `true`。保留字段，只为兼容前端已有判断；含义是「本次答案的事实由后端查得，不是模型自由生成」 |
| `rule.intent_id` | string \| null | 命中的意图 id（取意图表 29 条之一）。答不上来时可为 `null` |
| `rule.slots` | object | 解析出的槽位，最多 4 个键：`object` / `date` / `period` / `query`（`query` ∈ `conflicts`/`slots`/`schedules`/`howto`，全部只读） |
| `rule.source` | `model` \| `keyword` | 排查钥匙：`model` = 模型解析并通过三道校验；`keyword` = 关键词/检索兜底 |

链路（两道门槛，任一不过即回退关键词，⛔ 不返 5xx）：

1. **schema**：`intent_id` 在白名单；`slots` 只有 4 个键；`query` 在只读枚举内；类型正确。
2. **取值**：`object` 必须对得上库内真实对象名；`date` 落在本周扫描窗口；`period` 在当天启用槽位内。
3. **红线**：不得出现 `sch_`/`obj_` 等内部 ID；`reply` 不得含执行动作词；`slots` 不得带 `action` 等动作键。

六条 `no_polish` 意图（`resolve_how` / `login_fail` / `propose_approve` /
`how_to_use` / `what_is` / `count_meaning`）命中即返回写死文本，**不进模型**。

**（2）POST /api/resolve/explain?snapshot_id=snap_x（新增只读路由）**

| 项 | 内容 |
|---|---|
| 鉴权 | `Bearer`，未登录 401；`group` 越权 403；快照不属于本组织 → 404 |
| 请求 | query `snapshot_id`（必填，缺失 400）；body 可空 |
| 响应 200 | `{"snapshot_id":"snap_x","explanation":"...","source":"llm"\|"template","degraded":false}` |
| 只读 | 不写任何表；事实 = 快照（消解前）与当前库逐字段 diff |
| 失败 | 模型未配置 / 超时 / 数字不接地 → `source="template"` + `degraded=true`，**仍 200** |

`explanation` 上限 120 字（提示词约束 + 服务端硬截断）。模型输出里的每个阿拉伯数字
必须出现在输入事实中，否则整条丢弃改用模板句 —— 防「23 处」被写成「12 处」。

调用约定：前端**先渲染** `POST /api/resolve` 的结果（数字与条目），再异步请求本接口补一句解释；
3 秒拿不到就继续显示模板句。⛔ 不允许同步等待模型把结果区卡住。

---

## 5. GET /api/conflicts?group=

| 项 | 内容 |
|---|---|
| 请求 | `group`（可选） |
| 响应 200 | `{"count": 3, "raw_count": 23, "window":{...}, "items":[{"a":{...},"b":{...},"date":"2026-09-23","slots":"0x0006","readable":[...]}]}`；带 `group` 时另附 `scope:"group"`、`group_id`，跨组条目另附 `scope_hint` |
| 说明 | 🔴 **必须服务端聚合**：按「哪两条日程 × 哪天 × 哪几节」聚合，否则同班 40 名学生会把一处冲突刷成 40 条 |

### 5.0 三个数字分别表示什么（2026-11-29 补，P1-3 v2）

| 字段 | 含义 | 会不会因 `group` 变化 |
|---|---|---|
| `count` | **聚合后**的冲突组数（一拍即一个「要不要处理」的点） | 会 |
| `raw_count` | 聚合前**原始条数**（同班 40 名学生 → 40 条）。与 B4 的 `remaining_before` 同源 | 会 |
| `scope` | 口径标记：`"group"`。**不带 `group` 时不出现**（保持旧响应逐字不变） | — |
| `group_id` | 实际生效的组（与 `scope` 同时出现） | — |
| `items[].scope_hint` | 这条「不完全属于本组」的原因：`{"cross_group":true,"reason":"…"}`。**不带 `group` 时不出现** | — |

**按组收窄的判据（v2，2026-11-29 返工）**：只保留「冲突的**对象侧**落在该组闭包内」的原始冲突。
教师冲突单列保留（教师不挂 `object_edges`，只走 `group_roles`），且必须带 `scope_hint`。
代表对象优先从组闭包里选 —— 否则年级大会那种冲突会抽到别班的「学生2-04」。

🔴 **v1 为什么被退回**：v1 的判据是「冲突任一侧**日程**与该组有关」。年级大会的参与者就是 3 个班，
对每个班都成立 → 切到任何班，数字与全校完全一样，条目里还混着别班学生。数字对、内容是错的。

**演示库（`--demo`）三个典型输入的期望值**（谁改这条，先跑这三个）：

| 输入 | `count` | `raw_count` | 说明 |
|---|---|---|---|
| 不带 `group` | **3** | **23** | 组织口径；响应只有 `count/raw_count/window/items`（外加 `activity_window`） |
| `group=高一(1)班` | **2** | **12** | 本班学生被大会占（11 条）+ 教师04 跨班冲突（1 条，带 `scope_hint`） |
| `group=高一(3)班` | **0** | **0** | 3 班不在年级大会参与者里，自身也没有撞车 —— **0 是正确值，不是 bug** |

⚠️ 如果三个数字都等于组织口径，说明收窄逻辑失效（v1 的症状）；如果组内条目出现别班对象名，
说明代表对象没优先从闭包里选。

✅ **已定（队长 2026-10-01）：数据给全**。`a` / `b` 结构相同，字段一律齐全：

```json
{
  "schedule_id": "sch_x",
  "object_id":   "obj_3b7",
  "object_name": "高一1班",
  "object_kind": "group",
  "title":       "数学",
  "date":        "2026-10-07",
  "slots":       "0x0006",
  "readable":    [{"dow":3,"period":1},{"dow":3,"period":2}]
}
```

**为什么要给全**（少一个就会返工）：
- 缺 `object_name`/`title` → 前端显示不出「数学」两个字；
- 缺 `schedule_id`/`object_id` → 点了「消解」没法告诉后端改哪一条；
- 缺 `readable` → 前端要自己解掩码（**禁止**，AGENTS §8：前端不做位运算）。

⚠️ `slots` 是十六进制**不定长**字符串（AGENTS §9b），前端**只透传展示**，禁止做字符串比较。

### 5.1 `activity_window` —— 一次性活动窗口哨兵（2026-10-27 新增，§12.3 非破坏性加字段）

响应体在 `window` 之外再给一个对象：

```json
"activity_window": {
  "has_once": true,
  "count": 1,
  "earliest": "2026-09-09",
  "latest":   "2026-09-09",
  "gap_days": 47,
  "advisory": "一次性活动 2026-09-09 ~ 2026-09-09 全部早于扫描窗口 …（相差 47 天）…"
}
```

| 字段 | 语义 |
|---|---|
| `has_once` | 本组织是否存在一次性活动（活动都由 `schedule_once` 承载） |
| `count` / `earliest` / `latest` | 一次性活动的**条数**与**日期区间**（取 `start_at` 的日期部分） |
| `gap_days` | 活动区间与扫描窗口的**间距**：`0` = 有重叠（扫得到）；`>0` = 完全不重叠，单位天 |
| `advisory` | `None` = 正常；**字符串 = 需要人看一眼**（含实际日期、相差天数、两条修法） |

**解决的问题**：活动日期被钉在过去的某一周，而窗口跟着 `today` 走 → 冲突数骤降、
**接口 200 且零报错**。实测（2026-10-26 同一份试用库）：`--today 2026-10-14` → `raw_count=30`；
`--today 2026-11-11` → `raw_count=3`。演示库同理：裸起在 2026-11-16 只有 1 处（带 `--demo` 是 23 处）。

**判据（写死，勿改）**：`gap_days > 7` 才给 `advisory`。7 天的由来：窗口 = `today` 所在周的
周一~周日，窗口内日期与 `today` 的距离必 ≤ 6 天，7 天是宽松上界；超过它活动必然扫不到。
`0 < gap_days ≤ 7` 属窗口边缘的正常抖动，不告警（避免噪音把真告警淹掉）。

**消费方**：`deploy/trial_ready.py` ③ 已把它当硬判据（`advisory` 非空即判失败）；
前端目前未消费该字段（`web/app.js` 不渲染 `warnings`，同理也不读此字段）——属**已知未做**，
不在本契约的必做范围内。

---

## 6. GET|POST /api/resolve?group=&mode=

| 项 | 内容 |
|---|---|
| GET（预览） | 返回 **top-3 方案**；经可动集合过滤后为空 → 返回**空数组 + "无可行方案"**，**绝不 500** |
| POST（应用） | 执行 `resolve_and_apply()`（迭代：找冲突→应用最优→重扫） |
| 请求体（POST） | `{"plan_index": 0}` |
| 响应 200 | `{"applied":N,"remaining_before":23,"remaining_after":0,"rounds":3,"filtered_out_count":2}` |
| 限频 | 每 token 每分钟 10 次，超限 **429** |
| `mode` | `minimal`（**默认，行为与改动前完全一致**）/ `balanced` / `optimal` |

### 6.0 `filtered_out_count` 语义（🔴 队长 2026-10-03 拍板，此前只有示例值、缺定义）

> 起因：后端做 B4 时发现契约只给了 `"filtered_out_count":2` 这个示例数字，
> 没说它数的是什么。**缺定义比定义错更糟** —— 前端会照着写死，后端会各自猜。

**语义：一键消解（POST）过程中，因「不在可动范围内」而**从未被尝试求解**的冲突处数。**

口径（三条都要满足才算 1）：

1. 该冲突在扫描窗口内**确实存在**（`find_conflicts` 能扫出来）
2. 它涉及的对象里**至少有一个**不在本次请求的可动集合内 → **求解器根本没碰它**
3. 它**未计入** `remaining_after` 的「已尝试但无解」部分

| 字段 | 关系 |
|---|---|
| `remaining_before` | 消解前 `find_conflicts` 的总数 |
| `applied` | 实际被应用并成功改动的方案数 |
| `rounds` | 迭代轮数（`resolve_and_apply` 的 `max_rounds` 上限内） |
| `remaining_after` | 消解后残留冲突数 |
| **`filtered_out_count`** | **其中因不可动而压根没被尝试的 = `remaining_after` - 「尝试过但无解」** |

**为什么必须有这个字段（不是为了凑数）**：
`termination` 只能告诉你「没全消完」（`best_effort`），**不能告诉你为什么**。
现场答辩时如果界面上只显示「还剩 3 处冲突」，评委问「为什么消不掉」，
答不出来就直接暴露「系统在静默失败」——**这与 P0-1 是同一类病**。
前端应把它显示成「其中 N 处因不在你的可改范围，未尝试」。

**B4 实现口径（可直接落地，不许自行改定义）**：

```python
# resolve() 每处冲突都 append（实测确认），不管有没有方案 → 口径可从返回值直接数
results = resolve(conn, org_id, d0, d1, cfg=cfg, max_plans=1)
filtered_out_count = sum(1 for r in results if not r.plans)   # 无方案 = 被过滤或无解
```

⚠️ **B4 的已知简化**：`context=None`（未登录）时**可动集合 = 全可动**，
此时 `filtered_out_count` 恒为 0。B2 上线后接入真实权限过滤，该字段才有非零值。
**这个字段必须先占位返回 0，不许省略字段** —— 省略会让前端写死成"永远为 0"。

### 6.1 GET 预览的响应体（🔴 队长 2026-09-25 批准「多方案选择」进 MVP）

```json
{
  "plans": [
    {
      "index": 0,
      "cost": 3.5,
      "diff_text": "改数学课（影响 2 个班）",
      "impact": {"schedule_count": 1, "object_count": 2},
      "moves": [
        {"schedule_id":"sch_x","title":"高二1班 数学",
         "from":{"date":"2026-09-23","slots":"0x0002"},
         "to":  {"date":"2026-09-23","slots":"0x0008"}}
      ],
      "warnings": [
        {"type":"capacity","message":"实验室A 容量 40，容纳不下 48 人"}
      ]
    }
  ],
  "termination": "ok"      // ok | no_solution | best_effort（见 6.3）
}
```

**三条硬要求**（少一条前端就没法用）：

1. **`diff_text` 必填** —— 人话说明「改了什么、影响谁」，否则用户无从比较。
2. **`impact` 必填** —— 改动几条日程 / 涉及几个对象，量化影响面。
3. **🔴 方案必须去重**：top-3 里若两个方案的 `date + slots` 完全相同，只保留一个。
   `_candidate_masks` 生成的候选高度相似（都挪到相邻节次），不去重会让三个方案看起来是同一个。

N = **3**（MVP）。少于 3 看不出选择，多于 3 决策瘫痪。

### 6.2 `warnings`：软约束违规（容量等）**一律警告，不阻止**

队长 2026-09-25 定：**只要不违反硬约束，一律给警告 + 给方案，让用户选。**
`warnings` 与硬冲突的区分：

| | 硬冲突 | 警告（warning） |
|---|---|---|
| 含义 | 必须解决（撞课） | 不理想但可接受（容量、末节、连堂被拆） |
| UI | 🔴 必须消解 | ⚠️ 提示，由用户在方案间权衡 |
| 求解 | 一律排除 | 计入代价，不排除 |

⚠️ **`capacity IS NULL`（教室未填容量）时不检查也不告警**，否则满屏噪音。

### 6.3 `termination`：三种终止态必须可区分（A5）

`no_solution`（无可行方案）/ `ok`（已全部消解）/ `best_effort`（已尽力但仍有残留）
**不得合并返回**，否则现场失败时界面只能"什么都没发生"，讲不出所以然。

---

## 7. POST /api/demands（S17 新增）

| 项 | 内容 |
|---|---|
| 请求 | `{"raw_text":"下周三下午实验室A我要用，必须安排","group":"...", "hard":true}` |
| 响应 200 | `{"ok":true,"demand_id":"dem_x","parsed":{...},"raw_text":"下周三下午实验室A我要用，必须安排","conflicts":[...],"message":"该需求与现有 3 条课表冲突，无法完全满足，已避开 2 条"}` |
| 说明 | 🔴 **绝不静默失败**：与现有日程冲突时必须明确反馈 |

✅ **已定（队长 2026-10-01）：前端传原话、后端解析、原话入库。**

1. **前端只传用户原话** `raw_text`，**不做任何预处理/结构化**（不自己拆时间、不自己猜对象）。
2. **解析规则全部在后端**（`nl/**`，张晋嘉）——前端永远不知道规则长什么样，改规则不用动前端。
3. **原话必须原样存储**：响应体回显 `raw_text`，落库保留原文。
   → 理由① 解析错了可追溯、可人工纠正；② 答辩时能拿出"用户输入了什么、系统怎么理解的"对照。
4. `hard` 表示"必须满足"（硬需求）/`false` 为"尽量安排"（软需求）。
5. 🔴 **发给外部大模型的内容只能是这段 `raw_text` 本身**（AGENTS §7 数据合规），
   严禁附上课表、班级名、姓名、联系方式。

---

## 8. POST /api/nl（S19 新增）

| 项 | 内容 |
|---|---|
| 请求 | `{"text":"把周三第1节的物理调到周三第3节","group":"..."}` |
| 响应 200 | `{"intent":"reschedule","display":"把周三第1节的物理调到周三第3节","params":{...},"source":"local\|cache\|cloud","validated":true}` |
| 说明 | 🔴 `validated` 必须为 true 才展示——**所有解析结果必须回送求解器校验** |
| 说明 | `source=cloud` 仅在本地层解析不了时出现；失败自动静默回落 `local` |

✅ **已定（队长 2026-10-01）**：自然语言是**让用户用得更方便**的入口，
功能**包括但不限于**「解析规则」与「分析安排」——**定位是入口层，不是单一功能**。

**`intent` 枚举（v1.0，5 种）**：

| 值 | 含义 | 对应能力 |
|---|---|---|
| `reschedule` | 调课（改某条日程的时间） | 解析规则 |
| `add_once` | 加一次性活动 | 解析规则 |
| `cancel` | 临时取消（对应 `schedule_exceptions` 的 `cancel`） | 解析规则 |
| `trigger_m2` | 触发一键消解 | 分析安排 |
| `analyze` | 查询 / 分析安排（"这周谁最满""周三下午空不空"） | 分析安排 |

🔴 **扩展性三条（队长要求"留足够灵活性"）**：

1. **这不是封闭清单**——后续可加 `swap`（两节课对调）、`move_period`（整周平移）等，属非破坏性变更。
2. **前端不得内置枚举白名单**：遇到未知 `intent` → 按 §12 降级处理（展示 `display` 文案，不崩、不空白）。
3. **`display` 由后端给**：人话描述"系统理解成了什么"，**前端不自己维护 意图→文案 映射表**。
   → 这样以后新增一种意图，**前端零改动**。

---

## 9. GET /api/health

| 项 | 内容 |
|---|---|
| 响应 200 | `{"ok":true}` |
| 说明 | 🟡 **只返回这一句**，不带版本号/路径（公网下避免指纹识别） |

---

## 10. POST /api/ping（S14 埋点）

| 项 | 内容 |
|---|---|
| 请求 | `{"session_id":"...","event":"...","payload":{...},"group":"...?"}` |
| 鉴权 | 必须登录（Bearer token），未登录 401；`group` 越权 403 |

🔴 **本接口的口径以 `docs/08-试用组织数据口径.md` 为准**（该文件是数据口径的唯一来源）。
此处只列要点，与 docs/08 冲突时以 docs/08 为准：

- **事件三元组（缺一不可）**：`task_start` / `task_success` / `task_abandon`
  → 缺 `task_start` 就算不出任务完成率的分母。
- **秒级时间戳**，不是 60 秒粒度；**不依赖 logout**（关浏览器不发）。
- `trial_code` 由**后端从登录名推导**（`trial_tNN`→`TNN`），前端不传（docs/08 §9.2）；
  `session_id` 每会话随机（用于时长）。
- ~~前端每 60 秒打一次~~ **已作废**：60 秒粒度 + 挂机计入会虚高，改用 docs/08 §3.3 的
  「相邻事件间隔 ≤ 5 分钟」有效时长规则。

---

## 11. POST|DELETE|GET /api/exceptions（S21 临时微调 · 队长 2026-09-25 批准；B9 2026-10-14 补 GET）

| 项 | 内容 |
|---|---|
| POST（新增例外） | `{"schedule_id":"sch_x","date":"2026-09-23","mode":"cancel\|move","new_mask":"0x0008"}` |
| DELETE（撤销例外） | `?id=exc_x` → 该日恢复按周期规则展开 |
| GET（列出未撤销例外） | `?schedule_id=sch_x` → `{"count":n,"items":[{...}]}` |
| 响应 200（POST） | `{"ok":true,"exception_id":"exc_x","affected_dates":["2026-09-23"],"mode":"cancel","schedule_id":"sch_x","effective":true}` |
| 响应 200（DELETE） | `{"ok":true,"exception_id":"exc_x","affected_dates":["2026-09-23"]}` |
| 响应 200（GET） | `{"count":2,"items":[{"id","schedule_id","title","date","mode","new_mask","readable","note","created_at"}]}` |
| 权限 | 登录 + 组织隔离；越权 → 404 |

**B9 实现口径（2026-10-14，队长裁定）**：

| 项 | v1.0 原文 | B9 落地 | 理由 |
|---|---|---|---|
| 权限档 | 「需 `edit` 档」 | 登录 + 组织隔离 | 代码里没有 `edit` 档（docs/06 四档是 view/propose/approve/own，teacher 天花板就是 propose）。真正卡「谁能批准」的是审批流（docs/06 已冻结、**已进本契约 §12.4**），不是本接口。 |
| 请求字段名 | `schedule_id` | `schedule_id`（兼容 `target_id`，两者都给且不一致 → 400） | docs/12 的示例用过 `target_id`；静默选一个会让前端以为传的那个生效了。 |
| 掩码口径 | 未写明 | 出入参 = **单日掩码**（1-based，`0x000002`=第1节）；入库 = **周掩码裸 hex**（与 `slot_bitmap` 同口径） | 与 `/api/schedules` grid 出参一致；两套位序混用会让页面整体错位且不报错（本项目最贵的坑）。 |
| `effective` | 无此字段 | 新增（§12.3 非破坏性加字段） | 「这条例外声称影响哪一天」与「实际改变了占用」是两件事：周六/假期/单双周不匹配时写入成功但不生效，响应体如实说 `false`，不假装成功。 |
| 重复例外 | 未写明 | 同 (日程, 日期) 已有 cancel/move → **409** 并带上已有 id | 不拦会静默失效（cancel 先命中、move 永远不生效）或让全组织 `/api/conflicts` 500（两条 move 掩码矛盾 → `load_exceptions` 抛 ValueError）。 |
| `mode='special'` | 未开放 | 仍不开放（400） | 没有「换一套作息」的前端与规则支撑前，开放它等于开放一条没有语义的写入路径。 |

🔴 **两条实现约束**（v1.0 原文，B9 已逐条落实）：

1. 例外必须被 `expand_periodic()` **和** `hard_violations()` **同时读取**——
   只改一处会让"占用显示空着、排课时按有课处理"，把本项目要解决的核心缺陷重新引入。
   B9 的落点：`build_occupancy` 在展开之后逐日应用（cancel/move），
   `hard_violations` 经 `ctx.occupancy` 自动同步；**消解器 `m2.schedule_masks`
   也必须应用**——否则老师取消某天后，求解器仍以为该日程占着原槽位，
   对一个已经不存在的冲突提案「把这条日程挪走」。
2. **DELETE 即撤销**（对应 V10）—— 微调改错了必须能回退，否则教师不敢用。
   例外行一删，占用逐位恢复 `expand_*` 的原始结果。

表结构见 `docs/12`（`schedule_exceptions`，`scope=day` 的 `as_of` 模式同时解决调休 A1）。
`new_mask` 校验链（全部 400，绝不静默兜底）见 `src/server/b9_kernels.py` 的
`parse_api_mask` docstring；`scope='schedule' 且 target_id 为 NULL` /
`mode='move' 且 new_mask 为 NULL` / 多条 move 掩码矛盾 → `load_exceptions`
抛 `ValueError`（P0-3 语义：配置错误宁可报错）。

---

## 12. 灵活性与向前兼容（🔴 队长 2026-10-01：给后续拓展留足空间）

### 12.1 三条总原则

1. **只增不减**：v1.0 之后只允许**加字段、加枚举值**，不改已有字段名/类型/语义。
2. **后端给文案，前端不维护映射表**——新增一种意图或类型时，**前端零改动**。
3. **前端宽容解析，后端严格产出**：前端对未知内容降级不崩；后端对自己的产出负责到底。

### 12.2 前端必须做到的五条（写进 F 卡验收项）

| # | 规则 | 禁止的反例 |
|---|---|---|
| 1 | 响应里**多出未知字段** → 忽略，不报错 | 严格校验 JSON schema，多一个字段就抛错 |
| 2 | **未知枚举值** → 用后端给的 `display` 文案降级显示，**不空白、不崩** | `switch(intent)` 没有 default 分支 |
| 3 | **数组长度不写死**（`plans` 现在 3，将来可能 5）→ 按 `length` 渲染 | 写死 `for(i=0;i<3;i++)` |
| 4 | **不内置校验白名单**，校验在后端 | 前端拒绝"不认识的 kind"直接不渲染 |
| 5 | **掩码只透传展示**，不做字符串比较、不做位运算 | `slots === "0x0006"`；自己解码掩码（AGENTS §8/§9b） |

### 12.3 后端扩展时的三条纪律

1. 新增字段 = **非破坏性变更**，不动已有字段；
2. 新增请求参数**一律可选**，缺省走旧行为；
3. 新增枚举值**必须同时给出 `display` 文案**（否则前端第 2 条无从降级）。

### 12.4 已预留的扩展位（将来要加时不用改架构）

| 可能的扩展 | 预留方式 |
|---|---|
| 每天节数超过 16（掩码变宽） | 掩码**一律整数比较**（AGENTS §9b），宽度不进代码 |
| 新增自然语言意图（两节课对调、整周平移） | `intent` 非封闭清单 + `display` 后端给 |
| 新增对象类型 | `kind` 新增值 → 前端默认样式降级 |
| 方案数量变化 | 前端按数组长度渲染，不写死 3 |
| **审批流接口**（`change_requests`） | ✅ **已进本契约**（B8，2026-10-16）：`src/server/api_approvals.py` 导出 6 条 `/api/approvals` 路由（submit·list·approve·reject·withdraw·events）。🔴 路由精确匹配、**无 path 参数**（`http_api.py:110`），id 一律 **query 传**：`POST /api/approvals/approve?id=cr_x`（**不是** `/api/approvals/<id>/approve`） |
| 偏好权重 / M1 全局排课（当前暂缓） | 走新增可选参数，不动现有 `resolve` 行为 |

### 12.5 版本号

**契约 v1.0（2026-10-01 冻结）**。此后每次变更递增版本号、更新本文件、**并在群里说明**——不允许口头改。

---

## 13. GET | POST | DELETE /api/announcements（2026-11-13 新增，卡 rTVvb8）

> 组织公告：管理员在网页上编辑一条公告，本组织所有已登录用户都能看到。
> **纯新增接口，不改 §1–§12 的任何字段与行为。**
> 🔴 路由**精确匹配、无 path 参数**（`http_api.py:129`），id 一律走 **query**：
> `DELETE /api/announcements?id=ann_x`，⛔ 不是 `/api/announcements/<id>`。

| 项 | 内容 |
|---|---|
| 权限 | **READ** = 登录即可（`view` 档）｜**WRITE/DELETE** = `own` 档（「修改组」），不足 **403** |
| 作用域 | **组织级**：公告只在本组织可见；跨组织的 `group` → 403，跨组织的 `id` → 404 |
| 数量 | 每组织**恒一条**（`UNIQUE(org_id)`）：`POST` 是 upsert（覆盖同一条，id 不变） |
| 当前组 | `group` 缺省 = 用户默认组（同 §4 口径）。⚠️ 多组织管理员建议**显式传 group**——缺省值在跨组织并列时不保证固定组织 |
| 未登录 | **401** `{"error":{"code":"unauthorized","message":"未登录或令牌无效"}}` |

### 13.1 GET /api/announcements?group=

| 项 | 内容 |
|---|---|
| 请求 | `group`（可选，query） |
| 响应 200 | `{"ok":true,"announcement":{"id","title","body_md","updated_at","updated_by_name"}}` |
| 响应 200（无公告/已停用） | `{"ok":true,"announcement":null}` |
| 403 | `group` 越权（`B3.resolve_authorized_org`） |

```json
{"ok": true,
 "announcement": {"id": "ann_3f2a1b4c5d6e7f80",
                  "title": "本周三教研活动",
                  "body_md": "## 安排\n- 14:00 开始\n- 地点：阶梯教室",
                  "updated_at": "2026-11-13 12:34:56",
                  "updated_by_name": "系统管理员"}}
```

**三条口径（写死，不得自改）**：

| # | 口径 | 理由 |
|---|---|---|
| 1 | 无公告 → `announcement: null`（HTTP **200**），⛔ 不是 404、不是 `{}` | 前端必须能区分「没有公告」与「接口失败」；404 会被当成错误态 |
| 2 | `body_md` 是 **Markdown 原文**，后端**不转义、不 strip** | 原样存原样还；防 XSS 在前端（`textContent` / `mdToDom()`，⛔ 禁 `innerHTML`） |
| 3 | `updated_at` 是 **UTC**（`datetime('now')`），原样返回 | 与全库同口径；⛔ 前端不得用 `new Date('YYYY-MM-DD HH:MM:SS')` 猜时区 |

⛔ 不返回 `org_id` / `active` / `updated_by` / `created_at`：作用域由请求的 `group` 决定，
前端不该拿 `org_id` 去跨组；其余是内部审计列。

### 13.2 POST /api/announcements

| 项 | 内容 |
|---|---|
| 请求体 | `{"group": "obj_x"（可选）, "title": "标题", "body_md": "Markdown 原文"}` |
| 响应 200 | `{"ok":true,"created":true,"announcement":{…}}`（`created:false` = 覆盖已有公告） |
| 400 | `title` 缺失/空白/非字符串/超 200 字；`body_md` 非字符串；`group` 非字符串；JSON 不合法 |
| 403 | 档位不足（教师天花板 = `propose`）或 `group` 越权 |

- `group` 放在**请求体**里（与 §7 `POST /api/demands` 同风格）；`DELETE` 没有 body，只能走 query。
- 覆盖时 `announcement.id` 不变；已停用的公告再次发布**自动复活**（`active` 置回 1）。
- `title` 入库前 `strip()`；`body_md` **原样入库**。

### 13.3 DELETE /api/announcements?group=&id=

| 项 | 内容 |
|---|---|
| 请求 | `id`（必填，query）、`group`（可选，query） |
| 响应 200 | `{"ok":true,"id":"ann_x","active":false,"already_inactive":false}` |
| 响应 200（重复停用） | `{…,"already_inactive":true}` —— **幂等**，双击/重试不报错 |
| 400 | 缺 `id` |
| 403 | 档位不足或 `group` 越权 |
| 404 | `id` 不存在**或属于别的组织**（不泄漏「这个 id 在别处存在」） |

- 停用是**软删**：行保留、`active=0`，停用后 `GET` 返回 `announcement: null`。
- 写路径的 SQL 带 `org_id`，所以拿别组织的 id 来停用影响行数必然是 0 → 404。

---

## 14. 审批流接口的读取侧可见性（2026-11-15 新增，卡 rRK0Q5）

> **前端入口（2026-11-29，卡 D2）**：每条请求卡片上加了「审计轨迹」按钮，
> 点开弹层消费 `GET /api/approvals/events?id=`，按 submit/approve/apply… 中文渲染。
> 🔴 可见性仍由后端 `can_view_request` 决定（本人或档位严格高于提出人），
> 前端**不做任何过滤** —— 多做一层就是第二套判据，迟早和后端不一致。

适用于 `GET /api/approvals`（列表）与 `GET /api/approvals/events?id=`（审计轨迹）。
写路径（提交/批准/拒绝/撤回）的鉴权口径不变（自批 403 / approve 档以上 / 只批下级）。

| 项 | 内容 |
|---|---|
| 可见判据 | **本人**（`requester_id == 调用者`）或调用者在请求所在组织的有效档**严格高于**提出人（`b8_kernels.can_view_request`，`authz.LEVEL_ORDER` 整数比较，与 `require_higher_level` 同一口径） |
| 组织隔离 | 先按 `org_id` 过滤（跨组织一律不可见），再按上述判据过滤 |
| 列表行为 | 不可见的条目**直接从结果里过滤掉**（不报错）；`status`/`group` 参数行为不变；`count` 是**过滤后**的条数 |
| events 行为 | 不可见 → `403 {"error":"无权查看该请求（仅本人或档位高于提出人可见）"}`（扁平错误体） |
| 教师B 看教师A | `propose == propose` 不严格高于 → **不可见**（原缺陷：reason / payload 前后快照 / requester_id 全泄露） |
| admin 看教师 | `own > propose` → 可见 |
| ⚠️ 已知副作用 | 两个 admin 在本组织都短路成 `own`，`own > own` 不成立 → **admin 之间互不可见对方的申请**。这与「只能批自己下级」语义一致，不是 bug；演示用「教师提议 + 管理员批准」组合 |

---

## 15. POST /api/import/csv（2026-11-28 补记，卡 import-ui）

> 该接口 2026-11 就已合进 `main`，但契约文档一直缺条目（违反 R12.8）。
> 本节按**代码实际行为**补记，不改任何一行实现；与实现不符时以代码为准。

请求体有两种形态，**都走同一个入口**：

| 形态 | 请求体 | dry_run 来源 |
|---|---|---|
| A（契约形态） | `{"csv": "<CSV 全文>", "dry_run": true\|false}` | 请求体字段 |
| B（兜底形态） | CSV 原文**字节**，`Content-Type: text/csv`（老师把 Excel 导出的 .csv 直接 POST） | query `?dry_run=`，缺省 `true` |

| 项 | 内容 |
|---|---|
| 鉴权 | `@require_auth`；未登录 **401** |
| 权限 | 仅 **own** 档可导入（`b_import_kernels.require_import_level`）。教师天花板是 `propose`，因此教师**永远 403**——导入是批量直接写库，允许 propose 走这条路等于给审批流开后门，⛔ 不得以「方便老师试用」放宽 |
| 组织隔离 | `K.resolve_authorized_org` 定组与 org；跨组织 **403**（不是空集合） |
| 编码 | 先 `utf-8-sig`，失败退 `gb18030`；仍失败 → **400** `{"error":"CSV 编码既不是 UTF-8 也不是 GB18030，无法解析…"}`（扁平错误体）。<br>🔴 2026-11-29 起：请求体以 `PK\x03\x04`（zip 魔数）开头时**先按 .xlsx 拦下**，直接回「这看起来是 Excel 文件，请先『另存为 CSV』」——按编码去解 .xlsx 只会得到「编码不对」，用户改十次编码也不会对 |
| 必填列 | 班级、教师、课程、星期、开始节次（缺任一 → 400，回显缺了哪几列） |
| 可选列 | 持续节次、教室、生效起始、生效结束、周次 |
| 未知列 | **400 并回显列名**（不静默忽略） |
| 上限 | 请求体 **1MB**（`http_api.MAX_BODY_BYTES`，超限 **413**，此时服务端不读请求体直接断连）；数据行 **2000** —— 🔴 2026-11-29 起**超限不再 400**：先写前 2000 行并返回 `truncated:true` + `next_hint`，前端按 **1500 行/批**切片推进（P0-3） |
| 🔴 幂等（2026-11-29 起） | 批内重复行与「库中已存在完全相同日程」**一律跳过并计数**，不再 400。同一文件连导两次：第二次 `imported=0`、`skipped=N`，日程总数不变。跳过必须带 `line` 与原因（静默跳过与静默写入一样危险） |
| dry_run 语义 | 缺省 **true**：只预检、库内 0 条新增（实现是库副本上跑完再丢）。写库必须显式 `false` |
| 成功响应 | `200 {"ok":true,"dry_run":bool,"imported":N,"skipped":M,"truncated":bool,"total_rows":T,"errors":[],"skips":[{"line":N,"message":"..."}],"encoding":"utf-8-sig"\|"gb18030","next_hint":str\|null,"conflicts":{"count":N,"from":"YYYY-MM-DD","to":"YYYY-MM-DD","advisory"?}}` |
| 行错误响应 | `400 {"ok":false,"dry_run":bool,"imported":0,"errors":[{"line":N,"message":"..."}],"encoding":"...","errors_csv":"<CSV 全文>","errors_filename":"课表导入-错误行.csv"}` —— **任一行错就列全部错误行**，一条不漏；库内 0 条新增 |
| 🔴 出错行回传（B1，2026-11-29） | `errors_csv` 列 = `原文件行号`、`错误说明`、**原表头各列**（原值不动），**只含出错行**，CRLF 换行（Excel 双击不乱行）。分批导入时前端传 `?line_offset=N`（本批第一行在原文件的起始行号−1），行号即回到原文件口径。**不落库、不进日志、不进 `import_events`** |
| ⚠️ 冲突统计口径 | 统计区间超过 **62 天**自动截断，附 `conflicts.advisory`。学校导整学期时，`count` 是**截断过**的数，不能说成全学期 |
| ⚠️ 前端须适配 | 400 有**两种形状**（编码错 `{"error":...}` / 行错 `{"ok":false,"errors":[...]}`），只用一种解析会丢行号 |
| 落库路径 | `b_import_kernels.write_rows` → 领域层 `create_periodic`，与手工录入逐字段同路径（不走旁路写库） |

---

## 16. 对象与名单导入 + 导入模板（2026-11-29，卡 P0-1 / P0-4）

> 一条路由、路径固定、`type` 走 query —— **不做路径参数**（R6.2：`/api/x/<id>/y`
> 这类路由注册不上，表现为 404 静默）。也不复用 `/api/import/csv` 自动判表头：
> `「班级,教师,课程,…」` 与 `「班级,名称,…」` 开头一样，sniff 判错会把对象写进日程
> （或反过来），而两条写路径的权限档位不同，出错只报「契约不符」，查不出来。

### 16.1 `POST /api/import/objects?type=classes|teachers|students|resources`

请求体 = CSV **原始字节**（与 §15 形态 B 同口径：先 `utf-8-sig`、失败退 `gb18030`）。
`dry_run` 缺省 **true**（只预演、库内 0 条新增）；写库必须显式 `?dry_run=false`。

| type | 列（第一个为必填） | 落库 |
|---|---|---|
| `classes` | `名称`、`上级`(可选) | `objects(kind='group')`；上级为空挂「全校」根组；`object_edges` 父边 |
| `teachers` | `姓名`、`登录名`、`所属组` | `objects(kind='user')` + `users`(role=teacher) + `group_roles`(own，有效档 = propose) |
| `students` | `姓名`、`班级` | `objects(kind='user')` + 挂到班级下；**不建登录账号** |
| `resources` | `名称`、`资源类型`(可选)、`容量`(可选) | `objects(kind='resource', capacity, resource_type)` |

| 项 | 内容 |
|---|---|
| 鉴权 | `@require_auth`；未登录 **401** |
| 权限 | 该组 **own** 档（`b_import_common.require_own`）。教师天花板 `propose` ⇒ 教师**永远 403**。改组织树比改课表更敏感：一条错误的学生导入会让后续按名字解析的课表全部指向错的人 |
| 组织隔离 | `K.resolve_authorized_org` 定组与 org；跨组织 **403**（不是空集合） |
| 导入顺序 | **班级 → 教师 → 学生 → 场地**（`b_import_common.IMPORT_ORDER`）。依赖项必须先导：学生依赖班级、教师依赖组 |
| 🔴 不自动建上级 | 学生表里出现不存在的班级、班级表里出现不存在的上级 → **400 并指行号**，整份不写。隐式创建会让一个错别字多出一个垃圾班级，事后只能人工清 |
| 同文件内引用 | `classes` 的「上级」可引用**本文件更靠前**的行；引用后面的行 → 400 并提示「请把上级排在前面」（结果可预期，不靠多跑几遍） |
| 幂等 | 同名（同父）已存在 → **跳过并计数**，不重复建、不报错。`teachers` 以 `登录名` 为键；同一人多组写多行（跳过计数 +1，但**授权补齐**） |
| 上限 | 请求体 **1MB**（超限 **413**）；数据行 **2000**：超过时**先写前 2000 行**并返回 `truncated:true` + `next_hint`，**不是 400 拦死**（整学期 30 班 × 9 科 ≈ 1350 行已贴边）。前端按 1500 行切片推进 |
| 成功响应 | `200 {"ok":true,"dry_run":bool,"type":"...","created":N,"skipped":M,"grants":G,"truncated":bool,"total_rows":T,"encoding":"...","errors":[],"warnings":[{line,message}],"credentials":[{login,password}],"next_hint":str|null}` |
| 行错误响应 | `400 {"ok":false,...,"errors":[{"line":N,"message":"..."}],"errors_csv":"<CSV 全文>","errors_filename":"students-错误行.csv"}` —— 任一行错就列**全部**错误行；库内 0 条新增 |
| 🔴 出错行回传（B1，2026-11-29） | 同 §15：`errors_csv` = 「原文件行号、错误说明、原表头各列」，只含出错行，CRLF；`errors_filename` 前缀是 `type`（如 `students-错误行.csv`）。**不落库、不进日志、不进 `import_events`** |
| 🔴 初始口令 | `teachers` 的初始口令由系统随机生成，**只在 `dry_run=false` 的响应里出现一次**，不入库明文、不写日志、不进预演结果（预演口令不会落库，给了会误导）。导入者须当场转告本人 |
| 审计 | 每次真实写入记一条 `import_events`（谁导的 / 类型 / created / skipped / failed）。**不写 `event_log`**：那是试用采集表（`org_kind` 只认 trial/demo），混进去会污染章程第八条(六)的资格项数据。审计**只记数量**，不记姓名/班级名/登录名（R10.8） |
| 表结构 | `objects` 新增 `resource_type`（ADD COLUMN，R7.3 允许）；`import_events` 为 CREATE TABLE。旧库靠 `b_import_common.ensure_import_tables` 的 PRAGMA 探测补列，连跑两次结果一致 |

### 16.1a 走班/分层：用「班内分组」建模（2026-11-30，卡 A1）

> **结论先行：判定引擎一行不用改。** 走班课把参与者写成分组即可，两条课同节也不冲突
> —— 占用是按对象算的，两个分组是不同对象。已用产品代码路径实测（探针
> `scripts/_probe_walkclass.py` / `_probe_walkclass_mixed.py`）。

```
高一年级
├── A班
│    ├── A-1组   ← 走班课参与者写这里（不是写 A班）
│    └── A-2组
└── B班
     └── B-1组
```

**分组的上级是班**：`type=classes` 的「上级」列填上一层的班名即可建出分组，
三层（年级 → 班 → 分组）用同一个列、同一条导入，不需要新接口、不需要新 type。

| 项 | 口径 |
|---|---|
| 导入顺序 | 依然「年级 → 班 → 分组」写在同一份 `classes` CSV 里，**上级必须排在前面**（同文件按行序落库；引用后面的行 → 400 并提示） |
| 学生挂哪 | `type=students` 的「班级」列**允许填分组名**（如 `A-1组`）。填班名 = 全班学生；填分组名 = 只挂该组 |
| 走班课怎么建 | 日程的参与者写**分组**，不写班。⛔ 写班＝全班都占，与另一组的走班课就会（正确地）撞车 |
| 冲突判定 | 走班组 vs 走班组、同节 → **0 冲突**；**全班课 vs 走班课、同节 → 必须报冲突**（学生真的双占，漏判比误判更贵） |
| 导出 | 按班导出的范围 = **该班全部下级（含分组）**，见 §18「按班导出的范围」 |
| 切组下拉 | 无需改动：`GET /api/groups` 返回授权组及其**全部后代**，班教师天然能选到分组 |
| ⛔ 不做的 | 不给「班/分组」加第二套类型（`kind` 仍是 `group`）、不做「一个学生同时属于多个组」的走班编排（多父 DAG 引擎支持，但导入只写一条父边） |

### 16.2 `GET /api/import/template?type=schedules|classes|teachers|students|resources`

| 项 | 内容 |
|---|---|
| 鉴权 | `@require_auth`；401 |
| 响应 | `200 {"ok":true,"type":"...","filename":"导入模板-<type>.csv","encoding":"utf-8-sig","content":"<CSV 全文>"}` |
| 内容 | 表头 + 1 行示例 + `#` 开头的取值说明行。说明行在导入时被 `parse_table` 跳过，所以「照模板填」不会报错 |
| 为什么用 JSON 回传 | `http_api` 只有 `_send_json` 一条出口（R5.3 签名固定），不为此改分发层；前端用 `content` 造 Blob 下载，体验与直出附件一致 |
| ⚠️ 编码 | 前端写 Blob 必须用 `utf-8-sig`（带 BOM），否则 Excel 双击打开中文全乱码，老师会以为模板是坏的 |
| 取值说明 | `schedules` 模板明确写清「星期」可写 **`周五`** 或 **`5`**（1=周一 … 7=周日），两种写法等价 |

---

## 17. 学期 / 作息 / 日历（2026-11-29，卡 P1-1）

> 换一所学校 = 换学期起止、换作息时间表、标放假与调休。这三件事原来只能改代码
> （只有领域函数 `occupancy.create_term`，没有 HTTP 入口），本节补的是写入口。
> 三组接口统一：**读走组授权（跨组织 403，不是空列表），写要 own 档**。

### 17.1 学期

| 项 | 内容 |
|---|---|
| 路由 | `GET /api/terms?group=`、`POST /api/terms` |
| POST body | `{"name":"2026-2027 第一学期","start_date":"2026-09-07","end_date":"2027-01-17","week1_parity":1}` |
| 响应 | `200 {"ok":true,"terms":[...]}` / `200 {"ok":true,"term":{id,name,start_date,end_date,week1_parity}}` |
| 校验 | 名称非空且 ≤64 字；`start<=end`；`week1_parity ∈ {1,2}` |
| 🔴 不覆盖 | 同名学期 → **409**；与已有学期区间重叠 → **409**（列出重叠对象）。<br>理由：领域层 `create_term` 是 `INSERT OR REPLACE`，同名再建会**静默覆盖**整个学期，而「同名改日期」恰恰是换学校时最常见的操作 |
| 权限 | 读：组授权；写：`own` 档（否则 403） |

### 17.2 作息（period_slots）

| 项 | 内容 |
|---|---|
| 路由 | `GET /api/period-slots?group=`、`POST /api/period-slots` |
| POST body | `{"slots":[{"day_of_week":1,"idx":1,"name":"第1节","start_time":"08:00","end_time":"08:45","enabled":1}]}` |
| 响应 | `200 {"ok":true,"updated":N,"affected_schedules":M,"hint":"..."}` |
| 校验 | `day_of_week ∈ 1..7`；`idx ∈ 1..16`；时间 `HH:MM` 且 `start<end`；`enabled` 缺省 1 |
| 写入 | 按 `(org_id, day_of_week, idx)` **upsert**（R7 允许；表本身有 UNIQUE） |
| ⚠️ 影响面 | 节次时间是周掩码的**解释依据**：改完已排的课会按新时间显示。接口返回 `affected_schedules` 并提示复核，**不自动重排** |
| 🔴 为什么不叫 `/api/slots` | `GET /api/slots` 已被「查空位」（B 批·局部补排，参数 target/from/to）占用。同路径两种语义 → 前端两套解析、排障时无法判断 400 来自哪边 |
| 权限 | 读：组授权；写：`own` 档 |

### 17.3 日历（放假 / 调休）

| 项 | 内容 |
|---|---|
| 路由 | `GET /api/calendar/days?from=&to=`、`POST /api/calendar/days`、`DELETE /api/calendar/days?date=` |
| POST body | 放假：`{"date":"2026-10-01","kind":"holiday","note":"国庆"}`<br>调休：`{"date":"2026-10-11","kind":"makeup","as_of_dow":1}`（按周一课表上课） |
| 响应 | `200 {"ok":true,"day":{date,kind,as_of_dow,note}}` / DELETE `200 {"ok":true,"date":"...","deleted":N}` |
| 落库 | `holiday` → `calendar_exceptions(kind='holiday')`（UNIQUE(org,date) upsert）<br>`makeup` → **`schedule_exceptions(scope='day', mode='as_of', as_of_dow=N)`** |
| 🔴 调休为什么写 schedule_exceptions | `calendar_exceptions.kind='makeup'` 在代码里**已无任何效果**（只认 holiday，`occupancy.py:551-553`）。写错地方的表现是「设了调休、课表没变、也不报错」 |
| 🔴 同日互斥 | 同一天已放假再设调休（或反过来）→ **409**。两者同时存在会让 `load_exceptions` 抛矛盾（`:592-597`），而那是请求之外炸 |
| 幂等 | 同一天重复提交同一设置不堆行（放假 upsert；调休先删同日 as_of 再插） |
| 查询区间 | 缺 `from`/`to` → 400；跨度 >400 天 → 400（防整学年一次拉爆） |
| 权限 | 读：组授权；写：`own` 档 |

---

---

## 18. GET /api/export/schedules（2026-11-29，卡 B3）

> 全仓此前没有任何导出接口。学校拿到系统后第一件事是「打印出来贴墙上 / 发给年级」，
> 没有导出等于交付缺一条腿。

| 项 | 内容 |
|---|---|
| 路由 | `GET /api/export/schedules?group=<gid>&week=YYYY-MM-DD&object_id=<gid>&format=csv\|print` |
| `week` | 任意一天（服务端归到该周周一）；缺省 = 当前窗口周一；格式错 → **400** |
| `object_id` | 可选，必须是**班级**（`kind='group'`）；不属于本组织 → **404**（不泄露别处存在）；非 group → **400** |
| `format` | `csv`（缺省）/ `print`；其它 → **400** |
| 权限 | 读也走组授权：`view` 档即可导出自己可见的组；跨组织 / 未授权组 → **403**（不是空表） |
| CSV 列 | `日期,星期,节次,班级,课程,教师,教室`（顺序固定）；`encoding:"utf-8-sig"`，前端 Blob 补 BOM |
| 🔴 行粒度 | **一行 = 一个 (日期, 节次, 班级)**。理由：学校要「按班打印 / 按班筛选」，一行塞「1班/2班/3班」在 Excel 里既不能排序也不能透视 |
| 导出判据 | ① 每个班导出的行数 = 该班本周课时数；② 年级大会（参与者 = 3 个班）在 3 个班的文件里**各出现 1 行**，`班级` 列只有一个班名；③ 教师 / 教室列在演示库上非空率 100% |
| ⚠️ 为什么不是「与页面一致」 | 页面是**对象维度**的格子（一个格子里可以有多条），导出是**班级维度**的清单。两者结构天然不同，拿页面的行数当导出判据是错的 |
| 聚合口径 | `build_occupancy(expand_groups=False)` + `schedules` + `schedule_participants` + `schedule_resources` + `decode_mask`。⛔ 不用 `/api/schedules` 的 `grid/titles`：那里没有班级/教师/教室，且 `titles` 去重时丢了 `schedule_id`（同名两门课会被合并） |
| 🔴 按班导出的范围（2026-11-30，卡 A1） | 给了 `object_id` 时，范围 = **该班全部下级（含分组）**。走班课的参与者是分组（`A-1组`），只按 `object_id == 班` 精确匹配会让走班课**整条漏在班表外** —— 老师的感受是「导出的表少了两节课」而不是「导出有 bug」 |
| 🔴 班级列的写法 | 按班导出：`班级` 列统一写**被请求的那个班名**（走班课也写 `A班`，不写 `A-1组`），否则一份班表里混着组名，Excel 既不能按班排序也不能透视。组织口径（不带 `object_id`）：保持「参与者自己的名字」——那种情况下没人指定过哪一层是「班」，替用户猜会把分组**静默并进**某个班 |
| `format=print` | `200 {ok, week:{from,to}, days[], periods[], classes[{id,name,rows[]}], count}`；前端据此渲染 A4 一页一班，`@media print` 只留 `#printRoot`，**零外链**（不引字体/图片/@import，断网可打） |
| 为什么 CSV 用 JSON 回 content | `http_api` 只有 `_send_json` 一条出口（R5.3），不为下载改分发层（同 §16 模板） |

---

## 19. 改密 / 强制改密 / 令牌（2026-11-29，卡 C1 + C3）

### 19.1 POST /api/password

| 项 | 内容 |
|---|---|
| 请求 | `{"old":"<当前口令>","new":"<新口令>"}` |
| 响应 | `200 {"ok":true,"token":"<新令牌>","must_change_password":false}` |
| 错误 | **400** 旧口令不正确 / 强度不合规（message 直接给人看）；**401** 未登录 |
| 口令策略 | 长度 8–64；含「字母 / 数字 / 符号」中**至少两类**；不得等于旧口令、不得等于登录名。⚠️ 不强制大小写与符号——门槛过高会让老师写便利贴，实际更不安全 |
| 副作用 | 清 `users.must_change_password`；C3 起同时 `token_version+1`（旧令牌立即失效） |

### 19.2 未改密账号的写闸门（🔴 硬规则）

> **未改密账号：`POST /api/ping`（仅埋点）与 `POST /api/password`（改密本身）允许；
> 其余所有写接口一律 403，响应体带顶层 `code: "password_change_required"`。**

| 项 | 内容 |
|---|---|
| 判定位置 | `auth.require_auth`（40+ handler 的唯一公共入口）。⛔ 不在各 handler 里加，逐个加必漏一个，漏的那个就是越权写入 |
| 白名单形态 | **枚举**（`WRITE_WHITELIST_UNCHANGED_PASSWORD = {"/api/ping","/api/password"}`），没列到的一律拒绝。⛔ 不许改成排除法 |
| 为什么放行 `/api/ping` | `event_log` 是试用采集表、不是业务数据；堵掉埋点会让试用期数据断流，而我们正需要它判断功能有没有人用 |
| 为什么必须放行 `/api/password` | 否则「要求改密」与「改密接口被拦」死锁——这不是放宽，是让闸门可解 |
| 读请求 | 一律放行（`GET/HEAD/OPTIONS`），未改密账号可以正常浏览 |
| 前端配合 | `throwHttpError` 见到该 code 就弹改密层并标记 `pwdRequired`；`loadAll` 的两处 403 分支**在 `fallbackGroup403()` 之前**判断它，否则会被当成「组权限丢失」反复清组回退 |

### 19.3 令牌有效期与吊销（C3）

| 项 | 内容 |
|---|---|
| `exp` | 签发时写入，**7 天**（2026-11-29 暂定，待与队友复核）。无 `exp` 的旧令牌按 `iat + 7d` 折算 |
| 吊销 | `users.token_version` 自增；`resolve_context` 比对令牌里的 `ver`。改密 / 管理员重置 / 停用都会 +1 |
| 退出 | `POST /api/logout` → `token_version+1`，当前设备之外的同账号令牌也一并失效（本地单进程架构只能做到「全端下线」） |
| ⚠️ 已知边界 | 令牌里的 `role` / `object_id` 是签发时快照：**改档、换组后需重新登录**才生效 |

---

## 20. 账号管理（2026-11-29，卡 C2）

> 此前有 `users.status` 字段与读侧拦截，但**没有任何写侧代码与界面**：
> 停用能力从未实现过（全仓只有 `SELECT status`，没有 `UPDATE ... status`）。

| 路由 | 用途 |
|---|---|
| `GET /api/users?group=<gid>` | 列出**我可见的**账号 |
| `POST /api/users` | 新建可登录账号（`name` / `login` / `role` / `group_id?`） |
| `POST /api/users/status` | 停用 / 启用（`object_id` + `status: active\|disabled`） |
| `POST /api/users/reset` | 重置为一次性口令 |

### 20.1 🔴 可见集合（安全口径，定下不再动）

```
可见 user =（我有授权的那些组的 descendants 中 kind='user'）∪ {我自己}
```

| 为什么 | 说明 |
|---|---|
| 不用 `WHERE org_id = ?` | 那会把全校名单列给年级组长：**不报错、不 403，纯静默越权** |
| 必须并上「自己」 | 有的账号不挂在任何组下，只取闭包会把自己也漏掉，用户以为「我的账号没了」 |
| 判据 | `t01` 只见本班学生 + 自己；`admin` 见全组织；跨组织 → 403；去掉「自己」必须有用例变红 |

### 20.2 其它口径

| 项 | 内容 |
|---|---|
| 权限 | 四个接口都要**该组 own 档**（教师天花板 propose → 403） |
| 一次性口令 | 随机生成，**只在响应里出现一次**，不落库、不进日志；`must_change_password=1` |
| 停用 | `status='disabled'` 且 `token_version+1` —— 否则旧令牌还能继续写 |
| 重置 | 新口令 + `must_change_password=1` + `token_version+1` |
| 重复登录名 | 409（不覆盖既有账号） |
| 不含字段 | 响应**永远不含** `password_hash` |

---

## 21. 审批扩展：改节次（2026-11-29，卡 D1a）

> 此前 `apply_change` 只认「`scope=permanent` + `op=update` + 只改 `valid_from`」，
> 其余组合直接 `ValueError`。审批流因此只能办一件事：改起始日。
> 本节记录**第一类**扩展（改节次）；换教师 / 取消某次仍**未实现**。

### 21.1 三类变更的落库组合（当前进度）

| 变更 | scope | op | `payload.after` | 状态 |
|---|---|---|---|---|
| 改起始日 | `permanent` | `update` | `{"valid_from":"YYYY-MM-DD"}` | ✅ 已有 |
| **改节次** | `permanent` | `update` | `{"slot_bitmap":"0x10000"}` | ✅ 本节（D1a） |
| **换教师** | `permanent` | `update` | `{"teacher_id":"obj_x"}` | ✅ 本节（D1b） |
| **取消某次** | `once` | `delete` | `{"date":"YYYY-MM-DD"}` | ✅ 本节（D1c） |

### 21.1b 换教师的口径（D1b）

| 项 | 内容 |
|---|---|
| 两层硬校验 | ① 新教师必须是**本组织的 user 对象**（外校 object_id → **400**「不能把课排给外校老师」）；② 新教师必须在**该日程所属组的范围内**，否则 **400**「该教师不在本组，请先在该组授权」 |
| 🔴 「组的范围」怎么算 | 闭包 **∪ 组上已有 `group_roles` 的账号**。教师不挂 `object_edges`（P0-1 铁律，只走授权），**只按闭包判会让换教师永远 400**，把一个合法操作变成不可用。口径与 C2 的可见集合同源，见 `docs/06 §9` |
| ⛔ 不叠档位判据 | 不用「新教师在该组 ≥propose」这类条件——档位已经用在「谁能批这条请求」上，再叠一层会误伤同组织跨年级任课的正常情况 |
| 为什么**不用**档位 | 同上（队长 2026-11-29 裁定） |
| 批准侧 | 同一校验**再查一次**（提交后组织/授权可能变动），再跑 `hard_violations`：冲突方按**新教师**的占用算 |
| 落库 | 删该日程 `role='teacher'` 的行 + 插新教师一行；**不 commit**（审批事务原子性）；⛔ 不走 `schedules._write_links`（那个是整组重写语义） |
| 判据 | 批准后 `role='teacher'` **恰好一条**且是新教师；新教师同时段有课 → 409 零写入；自批 403 |

### 21.1c 取消某次的口径（D1c）

| 项 | 内容 |
|---|---|
| 组合 | `scope=once` + `op=delete` + `after.date`（YYYY-MM-DD）；不是「改节次的那种 delete」 |
| 校验（批准时） | ① 日期在该日程有效期内；② 当天确实有课（expand_periodic 该日非空，已扣除放假/调休/既有例外）；③ 当天没有已生效的临时调整（有 → 409「请先撤销后再提议」） |
| 为什么**不**跑 `hard_violations` | 取消只**减少**占用，不可能制造新冲突。跑一遍纯属浪费（且会给老师一个看不懂的 409） |
| 落库 | `schedule_exceptions(scope='schedule', mode='cancel')`，走 `b9_kernels.create(commit=False)` |
| 🔴 原子性 | `b9_kernels.create` 原来**无条件 commit**，会让例外先落库、后续失败回滚不掉（409 变成半写入）。现加 `commit: bool = True`，审批只传 `False`；`api_exceptions` 的既有行为不变 |
| 竞态 | 不做「before 比对」——重复提交由「当天已有例外」这条校验挡住（两次提交都批会堆两条 cancel） |
| 自批 | 仍然 403 |

### 21.2 改节次的口径

| 项 | 内容 |
|---|---|
| `after` 的键 | **必须且只能有一个**（`valid_from` 或 `slot_bitmap`）。混填 → **400**（混填无法定义语义） |
| `slot_bitmap` | 十六进制字符串，可带 `0x`；最多 7×16=112 位；**不能为 0**（空掩码等于「把课删了」，那不是改节次） |
| 提交 | 只登记 + 抓 before 快照（含 `slot_bitmap`），**零业务写入** |
| 批准 | 按 `after` 重新展开 → `build_occupancy`（剔除目标）→ `hard_violations`；撞车 → **409 零写入**，请求回 `pending` |
| 竞态 | 按**变更种类**比对：改节次比 `slot_bitmap`、改期比 `valid_from`（拿错列会把「没被改动」判成「被改动」） |
| 自批 | 仍然 **403**（口径不因扩展而放松） |
| 落库 | `UPDATE schedule_periodic SET slot_bitmap = ?`；**不 commit**，由 approve handler 同一事务提交 |

---

## 22. 对象不可用时段（教师请假 / 教室维修）（2026-11-30，卡 B）

> 此前表达「张老师周三请假」只能把那天 5–8 条课一条条取消，而且一键消解会去动
> **别人的**课。一次请假 = 8 次操作 + 一批看不懂的挪动，老师会直接放弃用系统。

| 路由 | 用途 | 权限 |
|---|---|---|
| `GET /api/unavailability?group=&object_id=&from=&to=` | 列记录 | 组授权（未授权组 **403**，不是空列表） |
| `POST /api/unavailability` | 登记一段不可用 | 覆盖该对象的组 **own** 档 |
| `DELETE /api/unavailability?id=` | 撤销 | 同 POST |

### 22.1 请求 / 响应

```jsonc
// POST body
{"object_id":"obj_x","date_from":"2026-09-07","date_to":"2026-09-07",
 "mask":"0x1FE","reason":"家中有事"}
// 或（前端用这个：不拼掩码）
{"object_id":"obj_x","date_from":"2026-09-07","periods":[1,2,3,4,5,6,7,8],"reason":"请假"}
// 200 → {"ok":true,"item":{id,object_id,object_name,object_kind,
//         date_from,date_to,mask,periods:[1..8],reason,created_by}}
```

| 项 | 内容 |
|---|---|
| `mask` | **当天位掩码**（`1<<节次`，`0x1FE` = 第 1~8 节），与 `POST /api/exceptions` 的 `new_mask` 同一套写法。位 0 无意义；`0` / 越界 → **400** |
| `periods` | `[1..16]` 的节次数组，由**服务端**换算成掩码。前端不做位运算（AGENTS §8） |
| 日期 | `date_to` 缺省 = `date_from`；`date_to < date_from` → 400；跨度 > **400 天** → 400（防手滑写成一学期） |
| 重复 | 同对象 + 同区间 + 同掩码 → **409**（不静默覆盖、也不堆两行） |
| 跳过审批 | **直接生效**。不可用是**事实**（人已经请假了），不是「请求」；走审批会让明天的课悬着 |
| 审计 | 写 `ops_events`（谁/何时/对谁/哪几天）。⛔ **不写 `event_log`**：那是试用采集表（`org_kind` 只认 trial/demo、payload 有白名单），混进去会污染章程第八条(六)的资格项数据（同 P0-1 的 `import_events` 取舍） |
| 表 | `object_unavailability(id, org_id, object_id, date_from, date_to, mask, reason, created_by, created_at)`，由 `b_unavailability_kernels.ensure_unavailability_tables` **幂等建表**（⛔ 不写进 `schema.sql`，见 docs/02 §六） |

### 22.2 冲突侧（🔴 三条口径）

| 项 | 内容 |
|---|---|
| 怎么算 | 「不可用 × 已有占用」求交：同对象、日期在区间内、节次有交集 → 一条 |
| 形状 | 与真实冲突**同构**（`a`/`b`/`date`/`slots`/`readable` 全给），额外带 `reason:"unavailable"` 与 `unavailability:{id,object_id,reason,date_from,date_to,mask}` |
| `b.schedule_id` | **空串**（这里没有第二条日程）。前端 `conflictTargets` 会跳过它，「提议改期」只指向真实那条 |
| 计入 | 并入 `count` / `raw_count`，并额外给 `unavailable_count`（只在 >0 时附，干净数据响应逐字不变） |
| 组口径可见集 | 闭包 **∪ 该组上有 `group_roles` 的账号**（教师不挂 `object_edges`，只算闭包会永远看不见教师请假；与 docs/06 §9 同源） |
| ⛔ 为什么不改 `occupancy.py` | 占用语义有两条读取路径（展开 / 硬冲突），只改一处就是 R7.2 明令 revert 的形态；那是单独立项的破坏性变更。本卡只在服务端层做求交 |
| 开销 | 没有不可用记录时**提前返回**，不重建占用 —— /api/conflicts 的既有耗时不受影响 |

### 22.3 消解侧

`POST /api/resolve` 在跑完原有「日程 vs 日程」消解后，追加一轮**定向挪课**：

| 项 | 内容 |
|---|---|
| 只动谁 | 只挪**与不可用对象相关**的日程；候选位置要求该日程**全部**参与对象 + 资源同时有空，且不在任何不可用时段 |
| 顺序 | ① 同一天换节次（代价最小，写一条 `schedule_exceptions(mode='move')`）→ ② 前后几天同节次（撤原那天 `cancel` + 补一条一次性活动） |
| 🔴 跨天为什么不能只写 move | `schedule_exceptions.new_mask` 是「当天位」；把周二的位置画在周一的日期上会**表面成功、课表仍错** |
| 响应 | 新增 `unavailable_moved` / `unavailable_remaining`；`remaining_after` 含不可用那部分 |
| 撤销 | 快照新增 `exceptions` 字段（当时已存在的例外 id）；`revert` 会删掉快照之后**新增**的例外。旧快照没有该键 → 不猜、不删 |

### 22.4 硬约束

| 项 | 内容 |
|---|---|
| 判定 | 日程的参与对象（含资源）在目标时段不可用 → **409**，文案指明哪几节被挡 |
| 用在哪 | `b9_kernels.create(mode='move')`（临时微调）与消解挪课共用同一处判定（`assert_slot_available`） |
| 为什么必须拦 | 不拦就是「改成功了但课表看不见课」——本项目最痛的静默失效形态 |
---

## 23. 补课（makeup）（2026-11-30，卡 C）

> `schedule_exceptions` 里早有 `makeup` 这个枚举值，但**没有任何实现**：
> 老师补一节欠下的课，只能当普通活动建，事后没人分得清哪条是补的。

口径：**补课 = 一条一次性活动 + `schedules.makeup_of` 指向被补的原日程 id**。

| 项 | 内容 |
|---|---|
| 表 | `schedules` 新增 `makeup_of TEXT`（R7.3 只准追加）。旧库由 `config.ensure_schedule_columns` 用 PRAGMA 探测 + `ADD COLUMN` 补列，幂等 |
| 建法 | 复用 `POST /api/schedules`（`kind='once'`），body 多一个可选 `makeup_of` |
| 为什么必须 once | 补的是「某一天缺的那一节」。写成 periodic 会变成「以后每周都补」，而它本来只是一次性的事实 → `kind='periodic'` + `makeup_of` → **400** |
| 校验 | 原日程不存在 → **404**；属于别的组织 → **403**（不泄露存在性） |
| 冲突 | **自然生效** —— 补课就是一条日程，与原课同一时段就撞车，不需要任何专门逻辑 |
| 导出 | 「课程」列文字后加「（补课）」。⛔ 不加列：`CSV_HEADER` 已冻结（B3 契约），加列会打断既有 Excel 模板 |
| 周视图 / 详情 | 无需改动：它是一条普通 `once` 日程，按原有链路显示 |
| 响应 | `201 {id, kind, date, periods, makeup_of}`（新增 `makeup_of`，非破坏性） |

## 24. GET | PUT /api/settings（2026-12-06，卡 feat/solver-soft-params）

> 求解器的四项软约束参数原本写死在 `constraints.SolverContext` 的 dataclass 默认值里
> （`daily_limit=6` / `avoid_last_period=True` / `prefer_continuous=True` / `weights={}`）——
> 等于把「本校每天 6 节、主科不排末节」当成普适规则。换所学校就错，而且**错得静默**
> （结果照样出，只是不符合那所学校的习惯）。本接口把它们落为组织级配置
> （`org_settings`，docs/00 §1b、docs/14 §10）。
> **纯新增接口，不改 §1–§23 的任何字段与行为。**
> 🔴 路由**精确匹配、无 path 参数**（`http_api.py:129`）。

| 项 | 内容 |
|---|---|
| 权限 | **READ** = 登录即可（`view` 档）｜**WRITE** = `own` 档（「修改组」），不足 **403** |
| 作用域 | **组织级**：配置只对本组织生效；跨组织的 `group` → 403 |
| 当前组 | `group` 缺省 = 用户默认组（同 §4 口径）。多组织管理员建议**显式传 group** |
| 未登录 | **401** `{"error":{"code":"unauthorized","message":"未登录或令牌无效"}}` |
| 生效时机 | **下一次消解**（读时取库，无缓存、无需重启） |

### 24.1 GET /api/settings?group=

| 项 | 内容 |
|---|---|
| 请求 | `group`（可选，query） |
| 响应 200 | `{"ok":true,"settings":{…四项…},"configured":["daily_limit",…]}` |
| 403 | `group` 越权（`B3.resolve_authorized_org`） |

```json
{"ok": true,
 "settings": {"daily_limit": 6, "avoid_last_period": true,
              "prefer_continuous": true, "weights": {}},
 "configured": []}
```

**三条口径（写死，不得自改）**：

| # | 口径 | 理由 |
|---|---|---|
| 1 | 没有配置行 → **返回默认值**（HTTP 200），⛔ 不是 404、不是 `null`、不是空对象 | 「用默认值」是正常状态，不是错误；404 会被前端当成接口失败 |
| 2 | 四项**恒全给**，不因「只配了一项」就少给三个 | 前端拿到的永远是完整参数集，不必自己补默认值（补一份默认值就是第二个事实源） |
| 3 | `configured` 列出**本组织显式配过**的键（按字母序） | 便于排查「我改了怎么没生效」：`configured` 里没有 = 没写进去 |

⛔ 不返回 `org_id`：作用域由请求的 `group` 决定，前端不该拿 `org_id` 去跨组（与 §13 同口径）。

### 24.2 PUT /api/settings

| 项 | 内容 |
|---|---|
| 请求体 | `{"group":"obj_x"（可选）, "settings":{"daily_limit":7, …}}` |
| 响应 200 | `{"ok":true,"updated":["daily_limit"],"settings":{…四项全量…},"configured":[…]}` |
| 400 | `settings` 缺失/非对象/空对象；未知键；值越界或类型不对；JSON 不合法 |
| 403 | 档位不足（教师天花板 = `propose`）或 `group` 越权 |

**四个键的白名单与值域（唯一实现：`scheduler/solver/settings.py`）**：

| 键 | 类型 | 取值范围 | 缺省 | 含义 |
|---|---|---|---|---|
| `daily_limit` | 整数 | `1..16`（`slots.MAX_PERIODS_PER_DAY`） | `6` | 同一教师/班级单日课时上限（软约束） |
| `avoid_last_period` | 布尔 | `true` / `false` | `true` | 避开末节（当天启用的最大节次） |
| `prefer_continuous` | 布尔 | `true` / `false` | `true` | 偏好连堂（负代价） |
| `weights` | 对象 | 键限于 `daily_limit` / `avoid_last_period` / `prefer_continuous` / `morning`；值为 `0..1000` 的有限数字 | `{}` | 软约束权重；空对象 = 全部按 `1.0` |

**五条硬口径**：

| # | 口径 | 理由 |
|---|---|---|
| 1 | **部分更新**：只写传进来的键，未传的键保持原值 | 改一项不该把另外三项悄悄清回默认值 |
| 2 | **整批原子**：任意一个键非法 → 整批 400，**一个字节都不落库** | 否则「四项改对三项、第四项失败」会留下半套配置，而调用方只看到 400 以为全没生效 |
| 3 | **非法值一律 400，禁止静默回退** | 静默回退 = 「配置写了却没生效」，比报错危险得多（本项目最贵的 bug 类型） |
| 4 | **不存默认值行** | 默认值只有 `settings.DEFAULTS` 一处定义；存一份进库等于复制两份，改一处必漂移 |
| 5 | 键顺序无关、重复 PUT 幂等（`ON CONFLICT(org_id,key) DO UPDATE`） | 同一 `(org, key)` 恒一行 |

- `daily_limit` 的 `1..16` 上界取 `slots.MAX_PERIODS_PER_DAY`（位序定宽 16），⛔ 不按「当前作息几节」写死。
- `weights` 的键名必须是 `constraints.soft_cost()` 里 `ctx.w("…")` 实际读的四个名字之一：拼错的键名（如 `moring`）一律 **400**，⛔ 不静默丢弃 —— 静默丢弃的表现是「配了权重但排课结果没变」，极难排查。
- 类型严格：`"7"`（字符串）、`true`（当整数用）、`7.5` 一律 **400**，不做隐式转换。
- 库里的值若被直连 sqlite 改成非法值，**读路径也会 raise**（→ 500 并带原因），不静默用默认值跑出另一套结果。

### 24.3 与求解器的关系

| 项 | 内容 |
|---|---|
| 读点 | 唯一构造点 `m2.build_context()`（全仓库只有这一处 `SolverContext(...)`） |
| 空表等价性 | 没有配置行时四项等于 dataclass 默认值 → **求解结果与改造前逐字一致**（`scripts/demo_cli.py` 输出 md5 相同，见交付报告） |
| 不做 | 不改 `occupancy.py` 占用语义、不改 `expand_periodic` / `hard_violations`；不做权重学习（`docs/00 §5` 的「权重学习为在建」口径不变） |
| 审计 | 本卡**未**接入 `ops_events`（docs/14 §10.3 第 3 条「必须留痕」留待后续卡） |

---

## 变更记录

| 日期 | 变更 | 谁改的 |
|---|---|---|
| 2026-09-25 | 建骨架（字段标 `待填`，由 T1 补齐） | 队长（AI 辅助） |
| 2026-09-25 晚 | v4.7：补充 §6.1 多方案响应体（top-3 + 去重 + diff_text）、§6.2 warnings 定性、§6.3 终止态三态；§10 埋点改为三元组并改以 docs/08 为准；新增 §11 临时微调接口 | 队长（AI 辅助） |
| **2026-10-01 晚** | **v1.0 冻结**：队长逐项拍板 8 处待填（§1 最高组／§2 要人数／§3 kind 按原定义／§4 竖线+本周／§5 字段给全／§7 传原话+后端解析+存原话／§8 intent 五值含 analyze）；**新增 §12 灵活性与向前兼容** | 队长拍板，AI 起草 |
| 2026-10-27 | §5 新增 `activity_window`（一次性活动窗口哨兵，§12.3 非破坏性加字段，不动既有字段）；`deploy/trial_ready.py` ③ 同步把它当硬判据 | 审查方（待队长在群里说明） |
| 2026-11-13 | **新增 §13 组织公告**（`GET\|POST\|DELETE /api/announcements`，卡 rTVvb8）：每组织恒一条（upsert）、`own` 档可写、组织隔离、`announcement: null` 语义、`already_inactive` 幂等、`body_md` 原样不转义。纯追加，§1–§12 未改 | 队长（AI 辅助） |
| 2026-11-15 | **新增 §14 审批流读取侧可见性**（卡 rRK0Q5）：`GET /api/approvals` 与 `GET /api/approvals/events` 补可见性口径——本人或档位严格高于提出人（与只批下级同源），修复教师B 能看到教师A 改课申请的读取侧越权。纯追加，接口签名与响应结构未改 | 后端（张晋嘉，AI 辅助） |
| 2026-11-28 | **新增 §15 `POST /api/import/csv`**（卡 import-ui）：接口 2026-11 就合进 `main` 但契约缺条目，本次按代码实际行为补记（两形态请求体 / 仅 own 档 / 1MB+2000 行上限 / dry_run 缺省 true / 400 两种错误形状 / 62 天截断 advisory）。纯追加，实现一行未改；同批给 doctor 白名单补登记该路由 | 队长（AI 辅助） |
| 2026-11-29 | **新增 §16 对象与名单导入 + 导入模板**（卡 P0-1 / P0-4）：`POST /api/import/objects?type=` 一条路由四种类型（classes/teachers/students/resources），`GET /api/import/template?type=` 出带取值说明的模板；含「不自动建上级」「同名跳过并计数」「超 2000 行截断而非 400」「初始口令只在响应出现一次」「审计写 import_events 不写 event_log」五条硬口径。纯追加，§15 及更早小节未改；同批给 doctor 白名单补登记两条路由 | 队长（AI 辅助） |
| 2026-11-29 | **§15 两处语义变更**（卡 P0-2 / P0-3）：①行级重复（批内 + 库中已存在）由 **400 改为跳过并计数**（新增 `skipped` / `skips[]`），否则「同一份文件导第二次」必然失败；②数据行超 2000 由 **400 改为先写前 2000 行** + `truncated` / `total_rows` / `next_hint`，前端按 1500 行/批切片。响应只增字段，不改既有字段语义 | 队长（AI 辅助） |
| 2026-11-29 | **新增 §17 学期 / 作息 / 日历**（卡 P1-1）：`GET|POST /api/terms`、`GET|POST /api/period-slots`、`GET|POST|DELETE /api/calendar/days`。要点：同名学期 409 不覆盖（领域层 `create_term` 是 INSERT OR REPLACE）；作息走 `/api/period-slots` 而非 `/api/slots`（后者已是「查空位」）；调休写 `schedule_exceptions(as_of)` 而非 `calendar_exceptions(makeup)`（后者已无效果）；同日放假与调休互斥 409。纯追加，§1–§16 未改 | 队长（AI 辅助） |
| 2026-11-29 | **§5 按组收窄返工（v2）**（卡 P1-3 返工）：v1 的判据「冲突任一侧日程与该组有关」在年级大会场景失效（参与者是 3 个班 → 每个班都看到全校数字）。v2 改为「冲突**对象侧**落在组闭包内」，教师冲突单列保留并附 `scope_hint`，代表对象优先从闭包选。新增 §5.0 口径表 + 演示库三个典型输入的期望值（3/23、2/12、0/0）。不带 `group` 时响应键与数值均不变 | 队长（AI 辅助） |
| 2026-11-29 | **§15 / §16 增加 `errors_csv`**（卡 B1）：400 行错误响应额外回传「出错行原样 CSV」（原文件行号 + 错误说明 + 原各列，CRLF，只含出错行），支持 `?line_offset=N` 把批内行号换算成原文件行号；前端两条导入路径都加了「下载错误行」按钮，改完存回去即可重导。成功路径不带该字段。纯追加，既有字段未改 | 队长（AI 辅助） |
| 2026-11-29 | **新增 §18 课表导出与打印**（卡 B3）：`GET /api/export/schedules`（format=csv\|print），一行 = (日期, 节次, 班级)，年级大会在每个班各一行；聚合走 `build_occupancy(expand_groups=False)` + 源表，不用 grid/titles；打印视图 A4 一页一班、零外链。纯追加 | 队长（AI 辅助） |
| 2026-11-29 | **新增 §19 改密 / 强制改密 / 令牌**（卡 C1 + C3）：`POST /api/password`；未改密账号写接口一律 403（顶层 `code=password_change_required`），**白名单枚举 `{/api/ping, /api/password}`**——放行埋点是为了试用数据不断流，放行改密接口是为了不死锁；令牌 `exp=7d` + `users.token_version` 吊销。纯追加 | 队长（AI 辅助） |
| 2026-11-29 | **新增 §20 账号管理**（卡 C2）：`GET/POST /api/users`、`/status`、`/reset`；可见集合 = 授权组 user 后代 ∪ {自己}（不用 org_id 过滤，否则年级组长能列全校）；停用/重置同时 `token_version+1` 令旧令牌失效；一次性口令只出现一次。纯追加 | 队长（AI 辅助） |
| 2026-11-29 | **新增 §21 审批扩展（改节次）**（卡 D1a）：`payload.after` 按**键**分派变更种类（`valid_from` / `slot_bitmap`，必须恰好一个）；批准仍重跑 `hard_violations`，撞车 409 零写入；竞态比对按种类取列。换教师 / 取消某次**未实现**，表里明确标注 | 队长（AI 辅助） |
| 2026-11-29 | **§21 追加换教师**（卡 D1b）：`after.teacher_id`；两层硬校验（本组织 + 组范围，组范围 = 闭包 ∪ 组上授权账号）；批准侧复查 + 按新教师算冲突；落库替换 teacher 一行且不 commit。⛔ 明确不叠档位判据 | 队长（AI 辅助） |
| 2026-11-29 | **§21 追加取消某次**（卡 D1c）：`once+delete+date`；只校验「有效期 / 当天有课 / 无既有例外」，不跑硬约束（取消只减占用）；`b9_kernels.create` 增 `commit=False` 保证审批事务原子性（原实现无条件 commit，例外会残留） | 队长（AI 辅助） |
| 2026-11-29 | **§14 补前端入口**（卡 D2）：审批卡片加「审计轨迹」弹层，消费既有 `GET /api/approvals/events`；不新增接口、不改后端；可见性仍由 `can_view_request` 决定，前端不过滤 | 队长（AI 辅助） |
| 2026-11-30 | **§16.1a 走班/分层（班内分组）+ §18 按班导出含全部下级**（卡 A1）：classes 的「上级」可写本文件更靠前的班 → 三层嵌套（年级→班→分组）；students「班级」可填分组名；判定引擎**零改动**（分组是不同对象，走班同节 0 冲突；全班课与走班课同节仍报冲突）；导出按班时范围 = 该班全部下级、班级列写班名。纯追加 | 队长（AI 辅助） |
| 2026-11-30 | **新增 §22 对象不可用时段**（卡 B）：`GET/POST/DELETE /api/unavailability`（当天位掩码 / `periods` 别名、直接生效、审计写 `ops_events`）；冲突侧并入 `reason="unavailable"` 条目（不改 occupancy.py，无记录时零开销）；消解侧只挪与该对象相关的日程（同日换节次 / 跨天撤原+补一次）；改到不可用时段一律 409。纯追加 | 队长（AI 辅助） |
| 2026-11-30 | **新增 §23 补课**（卡 C）：`schedules.makeup_of`（ADD COLUMN + PRAGMA 迁移）+ `POST /api/schedules` 可选 `makeup_of`；补课必须是一次性活动；冲突自然生效；导出「课程」列加「（补课）」标记（不加列，表头冻结）。纯追加 | 队长（AI 辅助） |
| 2026-12-06 | **新增 §24 求解器软约束参数配置**（卡 feat/solver-soft-params）：`org_settings(org_id,key,value)` + `GET|PUT /api/settings`；四项键（`daily_limit` 1..16 / 两个布尔 / `weights` JSON）白名单 + 值域，非法一律 400 且整批不落库；部分更新、空表 = 默认值（6/true/true/{}）→ 求解结果与改造前逐字一致；读点在唯一构造点 `m2.build_context()`。纯追加，§1–§23 未改；同批给 doctor 白名单补登记两条路由 | 队长（AI 辅助） |
