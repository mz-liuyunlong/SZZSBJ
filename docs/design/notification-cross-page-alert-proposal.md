# 通知规则中心 V2 ·「跨界面告警配置」可行性方案（只读提案）

| 项 | 内容 |
|---|---|
| 文档 | `docs/design/notification-cross-page-alert-proposal.md` |
| 日期 | 2026-12-24 |
| 提出 | proposal-architect（方案架构，AgentTeams 任务 t2） |
| 性质 | **只读调研提案：未实施、未改代码、仅供参考** |
| 范围 | 仅本文件；未改 `backend/`、`frontend/`、`old-system/` 的任何代码或测试 |
| 依据 | 2026-12-24 工作区只读代码与文档（所有 `文件:行` 均指该工作区） |

> 结论先行：**截至本文，跨界面告警配置尚未实施，未改任何代码，仅供参考。** 能不能做、怎么做，先取决于「跨界面」到底指什么（§1，不替用户拍板）。按最可能的定义（同一业务对象跨页面字段组合）的答案是：**现状通知规则中心 V2 的规则模型不支持，不能只靠前端加字段实现；有一个成本中等的推荐方向（新增「跨页复合数据源注册」），但必须先过 AGENTS.md §11.1 的数据源决策门，且只能一案一议；不建议通用查询式规则引擎。**

## 0. 结论摘要

1. **「跨界面」没有现成定义**。至少有 4 种可能含义（§1）：D1 同一业务对象跨页面字段组合、D2 跨日期/跨页聚合、D3 多页规则合成、D4 跨页面汇总视图。它们的技术含义和成本差一个数量级，**必须先由用户/负责人确认定义（Q-01）再谈设计**。
2. 按最可能的 D1 看，现状是**硬约束**而不是配置缺口：一份规则只有一个页面键 `Spec.k`（`studio_sources.py:208,229`），`conditions[].key` 只在 `DATA[spec.k]` 里查（`studio_sources.py:256-258,280`），`evaluate(spec,row)` 只吃一行、只看 `DATA[spec.k]`（`studio_sources.py:274-294`），`collect` 只发一条 `scoped_source(spec.k, spec.scope)` 的查询（`studio_runtime.py:312`），`ops_notice_states` 的唯一键是 `(rule_id,version,object_key)`（`20261218_0125_notice_studio.py:23-27`）。8 个页面的 `object_key`、粒度、`observed` 列、`scope` 维度还各不相同（§2.5、§3）。
3. 三个候选方案（§4）：**A 多规则组合的轻量支持**（成本最低，但不做同键 join，回答不了 D1）；**B 新增跨页复合指标/复合数据源注册**（唯一推荐方向，前提是逐对通过数据源决策门）；**C 通用查询式规则引擎**（可行性最低、风险最高，不建议）。另附 D「跨页面告警汇总视图」作为 D4 的对照。
4. **推荐最小可行路线**（§5）：先确认定义（Q-01）→ 选 **1 个**候选页面 + 字段组合，写《接口数据源决策》并获负责人批准（批准前状态只能是 `BLOCKED_BY_OWNER_DECISION`，不得写接口代码）→ PRP → 才做「复合数据源注册」的最小实现：只加一个代码内复合 `DATA`/`QUERIES`/`SCOPES` 条目，复用 `Spec`/`evaluate`/`collect`/`ops_notice_states`/outbox，建议 0 新表 0 迁移。分期、验收、回滚见 §5.2–§5.4。
5. 在定义确认前，**不写任何代码**；不改现有 8 个页面的 `DATA`/`QUERIES`。现成的变通只是「分别建几条单页规则」，它们各自独立、不会关联同一对象，不能叫跨界面告警。
6. **声明：本文未实施、未改代码、仅供参考。**

## 1. 「跨界面」的几种可能含义（需用户确认）

### 1.1 候选含义

| 编号 | 含义 | 用户会举的例子 | 需要的新能力 | 现状能否 |
|---|---|---|---|---|
| D1 | **同一业务对象、同一时点的跨页面字段组合**（同键 join） | 「同一个 SKU，Listing 页的『近7天销量』> X **且** 每日销售页的『日销售额』< Y 才告警」 | 跨页同键 join、同一粒度/时点对齐、统一的缺失/过期语义 | 不能（§2） |
| D2 | **跨日期 / 跨页聚合** | 「近 7 天平均销量 < X」「把两个页面的销量加总」 | 时间窗口聚合 / 复合聚合指标（sum/avg/count） | 不能：现无聚合运算，evaluate 只看一行（§2.3） |
| D3 | **多页规则合成** | 「把 A 页的规则和 B 页的规则合成一条 / 合成一次通知」 | 规则编排（规则集）、组级汇总；若要「同对象 AND」则回到 D1 | 部分：只能分开建多条单页规则，各发各的 |
| D4 | **跨页面统一告警视图 / 汇总收件箱** | 「在一个地方看所有页面的告警」「每天汇总所有页面告警」 | 只读汇总 `ops_notice_outbox` / `ops_notice_states` | 可做，不改判定（方案 D） |
| D5 | 跨页面跳转 / 联动链接 | 「通知里点一下跳到另一个页面」 | 正文链接 / 深链（文案层） | 与条件无关，属小文案需求 |

> 注意：用户同一条诉求里的「选择前端映射的数据源页面后，字段下拉未覆盖该页面列表全部字段」是**同一页面内的字段覆盖**问题（另一任务），**不是**本提案的「跨界面」。两者不要混同。

### 1.2 必须让用户确认的定义（Q-01，原样可发）

> 「跨界面告警」您指的是哪一种？
> (a) **同一业务对象**（同一 SKU / 同一订单行）**同时**满足两个不同页面上的字段条件（例：Listing 的「近7天销量」> X 且 每日销售的「日销售额」< Y）——需要跨页面同键 join；
> (b) **跨日期或跨页面的汇总/聚合**（例：近 7 天累计销量 < X）；
> (c) 把多个页面的单页规则**合成一条告警**（规则编排）；
> (d) 在一个页面里**汇总查看**所有页面的告警（视图/汇总）；
> 选定前，通知规则中心 V2 仍只能按现状「一条规则选一个数据源页面」配置。

**本提案的工作定义**：以下 §2–§5 默认按 **D1**（同一业务对象、同一时点、跨页面字段组合，同键 join）评估——它是成本最高、也最可能被用户称为「跨界面」的一种。若用户的答案是 D3/D4，直接看 §4 的方案 A / D 即可，不需要新数据源；若是 D2，需要另做聚合口径的数据源决策，不能拿本提案的 D1 路线代替。

## 2. 现状约束（只读证据）

以下行号按 2026-12-24 工作区文件逐行核对。不重复抄代码，只引结论与 `文件:行`。

### 2.1 `spec.k` 是单一页面键

- `Spec.k: str`（`backend/app/modules/notification_rules/studio_sources.py:208`）；`validate_config` 直接 `if self.k not in DATA ...` 拒绝未知 key（`studio_sources.py:229`）。
- `DATA` 是封闭的「页面 key → 字段 key → Parameter」字典（`studio_sources.py:34-108`，外加 `:162-168` 的 `warehouse_inventory_alert` 别名副本，共 8 个页面；常量 `PMC` / `TASK` 在 `:32-33`）；`studio()` 原样 `pages=DATA`（`studio_api.py:189`）。
- `k` 是全链路唯一的页面依据：`SCOPES[self.k]`（`:238`）、`DATA[self.k]`（`:242,245,256`）、`evaluate` 的 `DATA[spec.k][c.key]`（`:280`）、`render` 的 `DATA[spec.k]`（`studio_runtime.py:194`）、`TITLES[spec.k]`（`studio_runtime.py:195`）、`scoped_source(spec.k, spec.scope)`（`studio_runtime.py:312`）。
- `messageFields` 与正文变量也是 `DATA[self.k]` 的子集（`studio_sources.py:240-247`；`studio_runtime.py:194-207`）。
- `Strict` 是 `extra="forbid", strict=True`（`studio_sources.py:11-12`）：不存在可从前端塞进去的「多页面」字段，扩模型必改代码。
- 前端：数据源页面下拉来自 `navigation` 分组过滤 `data.pages[p.key]`（`frontend/src/pages/settings/NotificationStudio.tsx:392-397`、`:1262-1271`）；条件字段下拉是 `fields(k) = Object.keys(data.pages[key])`（`NotificationStudio.tsx:413`、`:1354`）——只有一个 `k`。

### 2.2 `conditions[].key` 只在 `DATA[k]` 查

- `Condition` 是 `{key, op, value}`（`studio_sources.py:179-182`），`Spec.conditions` 1–12 条（`:215`）。
- 校验：`field = DATA[self.k].get(c.key)`，`if not field: raise ValueError("invalid page field")`（`:255-258`）；枚举值集合来自 `field.choices`、数值运算符来自 `OPS`（`:259-268`）。`evaluate` 直接 `DATA[spec.k][c.key]`（`:280`）——不在本页 `DATA[k]` 的键不存在可达路径。
- 字段 key 无页面前缀。**跨页同名冲突真实存在**：`sales_amount` / `sales_qty` / `order_count` / `return_qty` 同时在 `sales_daily_sales`（`studio_sources.py:69-72`）与 `sales_order_profit`（`:79-83`）里有；`wfs_available_quantity` 同见 Listing（`:61`）与每日销售（`:75`）。→ 跨页方案必须做 key 命名空间，不能把两页字段平铺。

### 2.3 `evaluate(spec, row)` 单行单页

- 签名 `def evaluate(spec: Spec, row: dict[str, Any]) -> bool | None`（`studio_sources.py:274-294`）。只读 `row.get(c.key)`（`:279`）与 `DATA[spec.k][c.key]`（`:280`），**无 DB、无子查询、无聚合**。
- 三值：`row.get("admitted") is False` → `False`（`:275-276`）；枚举标签解析不出或值非数值 → `None`（`:283-285`、`:287-293`）；否则 all / any（`:294`）。`match` 只有 `全部满足`/`任一满足`（`:214`），没有 count/sum/window 等聚合算子。
- `collect` 对每一行只调一次 `evaluate(spec, row)`（`studio_runtime.py:353`），`hit is None` 时 `reason = "MISSING_FACTS"` 并跳过（`:354-356`）→「缺失不当 0」已有语义，可沿用。
- 已有「汇总」只是发送层：每小时/每日按 target 把多条对象消息拼成一条（`studio_runtime.py:394-415`），**不是条件计算**。

### 2.4 `scoped_source` / `collect` 单源查询

- `scoped_source(page, scope)`（`studio_runtime.py:248-275`）：只取 `QUERIES[page]` 一条 SQL（`:250`），`... CROSS JOIN LATERAL ({query}) data {join}`（`:272-275`）；`owner` scope 的额外 join 是 `dwd_lingxing_sku_product_info_current`（`:252-262`），与「跨页」无关。只接受一个 `page`。
- `collect` 的唯一数据入口：`WITH src AS ({scoped_source(spec.k, spec.scope)}) ...` 的一次 `db.execute`（`studio_runtime.py:310-337`，`:312`）。参数只有 `refs=sorted(bound(spec.account))`（`:324-325`）、`business_day` / `previous_day`（`:295-296,331-332`，仅供 sales 系列）。
- `QUERIES` 每页一条完整 SELECT 字面量（`studio_sources.py:111-161`），必须显式产出 `obj, label, observed`（如 `:113-119` PMC）。**没有 UNION、没有第二页、没有通用查询层**。
- `scoped_source` 的派生列 `scope_code` 来自 `data.store_id::text` / `owner_uid::text` / `data.local_sku`（`studio_runtime.py:263-271`）；`scope_label` 同（`:272-274`）——各页列名本身不完全一致（见 §3）。

### 2.5 `scope` / `selections` 各页不同

- `SCOPES`（`studio_sources.py:185-194`）：

| 页面 key | 可用 scope |
|---|---|
| `pmc_purchase_board` / `products_listing_management` / `warehouse_inventory_alert` | `store`, `owner`, `sku` |
| `data_center_task_center` | `[]`（只能 `all`） |
| `sales_daily_sales` | `store`, `sku` |
| `sales_order_profit` | `sku` |
| `warehouse_wfs_fee_alert` | `store` |
| `products_product_management` | `sku` |

- 校验：`scope != "all"` 时 `scope not in SCOPES[self.k]` 或 `selections` 为空 → ValueError（`studio_sources.py:235-239`）；`ScopeItem {ref,code,label}`（`:197-200`）、最多 100 项（`:211`）。
- `choices()`（`studio_api.py:114-145`）按 `SCOPES.get(page, [])` 限 kind（`:122-123`）、用 `rt.scoped_source(page, kind)`（`:128`）、`LIMIT 101`（`:135`）。`bind_rule` 要求 `choices(...)` 的条数**恰好等于** `len(spec.selections)`（`studio_api.py:153-157`），否则 422 `NOTICE_SCOPE_INVALID`。
- 取数过滤：`EXISTS (SELECT 1 FROM jsonb_to_recordset(CAST(:chosen AS jsonb)) pick(ref text,code text) WHERE pick.ref=src.origin AND pick.code=src.scope_code)`（`studio_runtime.py:319-321`）。
- 结论：跨页规则只能用**交集维度**（如 `sales_order_profit` 没有 `store`，`warehouse_wfs_fee_alert` 没有 `sku`），不能照搬单页的 `SCOPES`。

### 2.6 `ops_notice_states` 按 rule + object

- 表定义：`ops_notice_states(rule_id uuid, version int, object_key text, matched boolean, notified_at timestamptz, observed_at timestamptz, PRIMARY KEY(rule_id, version, object_key))`（`backend/alembic/versions/20261218_0125_notice_studio.py:23-27`）。**没有 page 列，也没有「第二个对象」的概念。**
- 读：`LEFT JOIN ops_notice_states s ON s.rule_id=:rid AND s.version=:v AND s.object_key = CASE WHEN :legacy THEN src.obj ELSE jsonb_build_array(src.origin,src.obj)::text END`（`studio_runtime.py:315-317`；`scoped_key` 见 `:313`）。写：`INSERT ... ON CONFLICT(rule_id,version,object_key) DO UPDATE`（`:418-424`）。
- `object_key` 的形状由每页 `QUERIES` 的 `obj` 决定（`studio_sources.py`）：PMC `jsonb_build_array(order_sn,order_item_id,plan_key)`（`:113`）、TASK `id::text`（`:121`）、Listing/库存 `jsonb_build_array(store_id,item_id)`（`:128`）、每日销售 `jsonb_build_array(business_date_la,store_id,item_id)`（`:134`）、订单利润 `jsonb_build_array(business_date_la,local_sku)`（`:141`）、WFS `jsonb_build_array(store_id,report_key,fee_type)`（`:149`）、产品管理 `p.identity_id::text`（`:154`）。
- → **8 页的 object_key 互不同构、互不为子集**。跨页规则必须自己定义「复合对象键」，还要回答以哪侧为准、1:N 怎么办。状态按 `(rule_id,version,object_key)` 隔离：**别的 rule 的 state 不能复用**，所以「多页规则合成」不能白蹭已有状态。`cooldown` 也依赖同表的 `notified_at`（`studio_runtime.py:341-343,357-364`）。

### 2.7 `accounts()` / 权限

- `accounts(db, actor)`（`studio_runtime.py:119-126`）：`actor.isdecimal()` → `RbacRepository.get_user` → 要求 `is_active` 且 `is_super_admin` → `repo.list_configured_source_account_refs()`。后者是 `select distinct source_account_ref from gov_integration_sync_configs where source_account_ref <> ''`（`backend/app/modules/iam/rbac_repository.py:488-499`）→ **所有超管拿到同一个「全公司已配置账号」集合**；没有按页面、按用户的细分数据权限。
- 所有 studio 端点用 `write_perm = Annotated[Principal, Depends(require_super_admin)]`（`backend/app/modules/notification_rules/router.py:45`；`studio_api.py:164,217,267,292,324`）；`require_super_admin` 要求 `"*" in principal.permissions`（`backend/app/core/permissions.py:65-70`）→ 现在只有超管可用。**当前没有 page 级权限分流**，若未来开放给非超管，跨页复合页需要另定义权限（Q-05）。
- 账号边界：`can_run`（`studio_runtime.py:129-136`，`bound(spec.account) <= accounts(db, actor)`）；`change` 的 `NOTICE_ACCOUNT_DENIED`（`studio_api.py:231-232`）；`bind_rule`（`:149-151`）；`studio()` 过滤（`:175`）；`versions()`（`:285`）。投递前 `dispatch` 再查 `accounts(db, item["actor"])`（`studio_runtime.py:443-445`）并复核 active 版本与 `can_run`（`:447-459`）→ 新权限维度也必须在这里复查。

### 2.8 `SCAN_LIMIT` 10000 与 `maxAge`

- `... ORDER BY src.observed,src.origin,src.obj LIMIT 10001`（`studio_runtime.py:322`）+ `if len(rows) > 10000: mark("SCAN_LIMIT"); return`（`:338-340`）→ **触顶就整条规则这一轮放弃**，不会截断后照发。跨页 join 的 fan-out 会先吃光这个预算。`choices` 候选也只 `LIMIT 101`（`studio_api.py:135`）。
- `maxAge`：`Spec.maxAge: int | None = Field(default=None, ge=1, le=10080)`（`studio_sources.py:212`，分钟，上限 7 天）；`require_send` 要求非试发必须给 `maxAge`（`studio_api.py:99-100`，否则 `NOTICE_AGE_REQUIRED` 422）；`can_run` 也要求 `spec.maxAge`（`studio_runtime.py:131`）。
- 取数窗口：`lower = max(head["created_at"], now - timedelta(minutes=spec.maxAge or 0))`（`studio_runtime.py:308`）+ `WHERE src.observed BETWEEN :lower AND :now`（`:318`）。`head["created_at"]` 是版本创建时间 → 改版后只看新版之后的数据（`:308`）。
- **`observed` 每页来源不同**：PMC / listing / 每日销售 / 订单利润 / 产品管理是 `calculated_at`（`studio_sources.py:115,129,135,142,155`），TASK 是 `finished_at`（`:121`），WFS 是 `refreshed_at`（`:150`）。跨页没有统一时钟，需定义（Q-04）。
- 已有 unknown 语义：`evaluate` 返回 `None` → `MISSING_FACTS`（`studio_runtime.py:354-356`）；`if row["observed_at"] and row["observed_at"] > row["observed"]: continue`（`:351-352`）防旧观测回写；`admitted is False` → `False`（`studio_sources.py:275-276`，PMC 独有谓词见 `:118-119`）。

### 2.9 其它相关约束（成本/边界）

- `run_studio_tick` 逐 rule 循环（`studio_runtime.py:536-562`），由 `business_connectors.notification_tick` 每分钟调度（`backend/app/modules/business_connectors/tasks.py:19-34`）；每条规则只对它自己的 `CURRENT` spec 调一次 `collect`（`:562`）。
- 其它上限：`conditions` 1–12（`:215`）、`messageFields` ≤24（`:223`）、`body` ≤600（`:224`）、`to` ≤10（`:216`）、`limit` 1–1000（`:221`）、`selections` ≤100（`:211`）→ 跨页组合要重新评估这些上限。
- 正文 `{页面}` 取 `TITLES[spec.k]` 一个固定页面（`studio_runtime.py:195`）；`render` 只从 `DATA[spec.k]` 取中文 label（`:194-207`）→ 跨页消息的「页面」/label 需新设计。
- `admitted` 之类 per-page 硬谓词（PMC 的 `:118-119`）不能直接通用。
- 开关：`delivery_enabled`（`studio_runtime.py:46-55`）与 `require_send`（`studio_api.py:96-111`）的试发/上线分离不变。

### 2.10 约束一览（一句话 + 证据）

| # | 约束 | 证据（文件:行） | 对跨页的含义 |
|---|---|---|---|
| C1 | `spec.k` 单一页面键 | `studio_sources.py:208,229`；`studio_runtime.py:194-195,312` | 一份规则只能绑定一页、一套字段 |
| C2 | `conditions[].key` 只在 `DATA[k]` 查 | `studio_sources.py:256-258,280` | 第二页字段会 `invalid page field` |
| C3 | `evaluate(spec,row)` 单行单页 | `studio_sources.py:274-294`；`studio_runtime.py:353-356` | 无 join / 无聚合 / 三值 unknown 可复用 |
| C4 | `scoped_source` / `collect` 单源查询 | `studio_runtime.py:248-275,310-337` | 一次只有一条 `QUERIES[page]` |
| C5 | `scope` / `selections` 各页不同 | `studio_sources.py:185-194,235-239`；`studio_api.py:114-145,153-157` | 只能取 scope 交集 |
| C6 | `ops_notice_states` 按 `(rule,version,object)` | `20261218_0125_notice_studio.py:23-27`；`studio_runtime.py:315-317,418-424` | 对象键 8 页互不同构，需复合键 |
| C7 | `accounts()` / 仅超管 | `studio_runtime.py:119-136`；`router.py:45`；`permissions.py:65-70` | 无页面级权限可复用；跨页权限需新定义 |
| C8 | `SCAN_LIMIT` 10000 | `studio_runtime.py:322,338-340` | join 放大直接整规则放弃 |
| C9 | `maxAge` 及 observed 异源 | `studio_sources.py:212`；`studio_runtime.py:308,318`；`studio_sources.py:115-155` | 时效对齐是核心难点 |

## 3. 数据粒度 / 同键 join 初查（只读观察，不是结论）

| 页面 key | object_key 组成（`studio_sources.py`） | observed 列 | `SCOPES` | 该页 SQL 里可作公共键的列 |
|---|---|---|---|---|
| `pmc_purchase_board` | `(order_sn, order_item_id, plan_key)` :113 | `calculated_at` :115 | store/owner/sku | `store_id`, `local_sku`（`sku AS local_sku` :114）, `owner_uid` :115 |
| `data_center_task_center` | `id::text` :121 | `finished_at` :121 | 无 | 无（只有 `id`） |
| `products_listing_management` | `(store_id, item_id)` :128 | `calculated_at` :129 | store/owner/sku | `store_id`, `local_sku` :131 |
| `warehouse_inventory_alert` | 同 Listing（QUERIES 复用 :165） | 同 Listing | store/owner/sku | 同 Listing |
| `sales_daily_sales` | `(business_date_la, store_id, item_id)` :134 | `calculated_at` :135 | store, sku | `store_id`, `local_sku` :136 |
| `sales_order_profit` | `(business_date_la, local_sku)` :141 | `calculated_at` :142 | sku | `local_sku` :143（无 store_id） |
| `warehouse_wfs_fee_alert` | `(store_id, report_key, fee_type)` :149 | `refreshed_at` :150 | store | `store_id` :151 |
| `products_product_management` | `p.identity_id::text` :154 | `p.calculated_at` :155 | sku | `local_sku`（`i.lingxing_sku_code AS local_sku` :156） |

只读观察：

- 唯一在所有页面都存在的是 `origin`（`boundary.ref AS origin`，`studio_runtime.py:272`）——它只是账号（账号边界），**定不到同一个业务对象**。
- `local_sku` 出现在 6/8 页（缺 TASK 与 WFS），`store_id` 出现在 5/8 页（缺 TASK、order_profit、product_management）；`business_date_la` 只在 daily/order_profit 的 `obj` 串里（:134,141），**不是 SELECT 列**；`item_id` 只在 listing/daily 的 obj 里，**不是 SELECT 列**；`owner_uid` 只有 PMC 是 SELECT 列（:115），其余页 owner 是 `scoped_source` 的派生 join（`studio_runtime.py:252-262`），不是数据列。
- `local_sku` 的来源列各页不同（`local_sku` / `sku AS local_sku` / `i.lingxing_sku_code AS local_sku`，:114,131,156）→ 是否同一规范化值、是否唯一、空值多少，**没有证据**。
- **粒度可能 1:N**：`sales_daily_sales` 的 obj 有日 + store + item（:134），`sales_order_profit` 的 obj 有日 + local_sku（:141），listing 是 `current` 快照、无日期；`products_product_management` 用 `identity_id`。直接 join 会 fan-out。要声明「同一业务日 / 同一时点快照」的语义（Q-03），未证明前不得假设。
- **结论（也只到这里）**：**不存在全页面通用的 join 键**；只能逐对候选、逐对核实唯一性/覆盖率/时点。本提案没有执行任何 SQL，也不对「join 一定成立」作承诺——这必须由《接口数据源决策》的调查证据与负责人确认。

候选对（仅为待验证提议，不是结论）：

- 候选 P-A：`products_listing_management` × `sales_daily_sales`，候选键 `origin + store_id + local_sku`（两页 SQL 均有该列：:129-131 与 :136-137）。listing 是 current 快照、daily 有 `business_date_la` → 需定义业务日/时点。
- 候选 P-B：`sales_daily_sales` × `sales_order_profit`，候选键 `origin + business_date_la + local_sku`（`business_date_la` 目前只在 obj 串内，需新增 SELECT 列 :134,141）。
- 候选 P-C：`products_listing_management` × `products_product_management`，候选键 `origin + local_sku`。

## 4. 方案对比（至少 3 案）

### 4.1 方案 A — 多规则组合的轻量支持（编排层，不做同对象 join）

**思路**：不改判定。仍是一条规则一个 `spec.k`；新增「告警组 / 规则包」= 把 2+ 条现有单页规则归到一个组（A1 只是 UI 归类；A2 同一组同一目标合并成一条汇总消息）。**不要**把「A 组内 AND」当真：跨规则共享 state 不成立（§2.6 C6），要 AND 就变成方案 B。

- 可行性：**最高**（0 改 Spec/evaluate/collect）。
- 数据粒度/同键 join：**无 join** → 只回答 D3/D4，**回答不了 D1**。必须向用户明确「这不是同一对象组合」。
- 时效与缺失：各自单页语义不变（§2.8）。
- 权限：现有 `require_super_admin` + `accounts()`（§2.7）不变。
- 成本（接口/表/迁移）：低。只做 UI 分组可以 0 接口 0 表 0 迁移；若要持久化 group → 一列/一张表 + 一个接口（建议不进本期）。**不触发** 11.1 数据源决策门（无新数据源）。
- 风险：**语义误导**（用户以为「跨界面同对象」被支持）；同事件两条规则会重复通知；无数据正确性风险。

### 4.2 方案 B — 新增「跨页复合指标 / 复合数据源」注册（唯一推荐方向）

**思路**：在代码内新增一个封闭的「复合数据源」注册项，当成一个新 `spec.k`（例如 `composite_listing_daily_sales_sku_v1`）进 `DATA` / `QUERIES` / `SCOPES` 三张表：(a) 声明涉及页面与 join 键；(b) 一段**封闭 SQL**（不接受用户 SQL）；(c) 输出字段（字段 key 需带页命名空间，见 §2.2 重名）；(d) 统一 `observed` 与 `maxAge` 判定；(e) 缺失/过期/冲突策略；(f) `scope` 取交集与候选值。规则仍是 `spec.k` 单键指向「复合数据源」；`evaluate`（单行）、`collect`、`ops_notice_states`、outbox、`render` 全部**复用**，不改三值语义。

- 可行性：**中**。技术落点就是 `studio_sources.py` 的 `DATA`/`QUERIES`/`SCOPES` 各加一条 + `TITLES`（`studio_runtime.py:28-43`）+ 前端可选页面清单（现在只认 `navigation` 分组过滤：`NotificationStudio.tsx:392-397`——新页不在导航里显示不出来，需要改这里/改 `groups`，列为 Q-07）；但**难点不是代码，是数据源决策**：同键 join 要先有证据（§3），要逐对确认（§5.1）。
- 数据粒度能否对齐：**只在逐对确认「唯一/全覆盖/同时点」后才成立**——不是对每页都成立。没有证据前不能写。
- 时效与缺失（unknown）：必须定义「两侧 observed 都落在 maxAge 窗口才判；任一侧缺 / null / 过期 → `evaluate` 返回 `None` → `MISSING_FACTS`，**不得当 0**」。单条 SQL 可为新 `observed` 取两侧的 `least(...)`（或 CASE），并在 `WHERE ... BETWEEN :lower AND :now` 里过滤。阈值/时区（Walmart 业务日 America/Los_Angeles）由负责人确认（Q-04）。
- 权限：复合页是「新页面」，需定义它要什么权限。现状仅超管（§2.7）；若开给非超管，建议取**所涉页面 permission key 的交集**（每个底层页面都要有 view）；数据范围仍按 `accounts()`。**不能默默继承某一页**。列为 Q-05。
- 成本（接口/表/迁移）：**中**。接口：`Studio.pages` 会自动多一个键（`studio_api.py:189`，无新 API 也可以）；`choices` 的 scope 候选要新 `SCOPES` 条目（`studio_api.py:114-145`）。表/迁移：**建议 0 新表 0 迁移**——复用 `ops_notice_states`，`object_key` 用复合 key 的 `jsonb_build_array(...)::text`（`studio_runtime.py:313-317`）。另需 1 份《接口数据源决策》+ 1 份 PRP。每加一对页面都要手写 SQL/测试/决策 → 只能小步。
- 风险：粒度/时点错配（误报/漏报）；fan-out 触发 `SCAN_LIMIT`（§2.8）；两侧 observed 不同源（§2.8）；标签重名（§2.2）；`admitted` 等 PMC 独有谓词不能通用；回滚见 §5.4。

### 4.3 方案 C — 通用查询式规则引擎

**思路**：给用户一个通用 DSL/查询构造器：自选数据集/字段/join 关系/filters/sum、count、avg、window；后端编译成 SQL 或查中间层。理论上能回答 D1–D2 的所有变体。

- 可行性：**低**。与现有明确原则正面冲突：文件首行 `"""Closed page adapters. A client never supplies SQL, columns or recipient addresses for a scan."""`（`studio_sources.py:1`）；要新语法、schema 目录、语义层、查询编译/校验、超时与成本护栏、审计——远超一个任务；现有三函数不能复用，要新建表/迁移。
- 数据粒度/同键 join：由目录定义才能对齐；目前没有 join 元数据，要先建数据目录。
- 时效与缺失（unknown）：要自建一套，复刻不了现有 `None→MISSING_FACTS` 的简单语义（`studio_runtime.py:354-356`）。
- 权限：任意多表 join 扩大行/列可见范围，要列级/行级/全链路权限，易越权。
- 成本（接口/表/迁移）：**很高**（多个接口、多张表、大迁移、前端大改、长期维护）。
- 风险：**最高**（SQL 生成注入、`SCAN_LIMIT` 失效、大表打爆、口径不可审计）。**不建议**；长期若确有多场景需求，另立独立架构 PRP。

### 4.4 方案 D — 跨页面告警汇总视图（只读，判定不变）

**思路**：只读已有 `ops_notice_outbox`（`20261218_0125_notice_studio.py:28-36`）与 `ops_notice_states`，把多个页面的规则命中收到一个页面/一条定时汇总；不改任何判定。对应 D4 的诉求。`GET /deliveries` 已返回最近 200 条（`studio_api.py:323-335`）。

- 可行性：高。 | 粒度：无 join | 时效：沿用 | 权限：同现状 | 成本：低（只读接口 + UI，0 迁移）| 风险：同样容易被误认为「跨页条件」。
- 只作为对 D4 的补充，**不是 D1 的答案**。

### 4.5 方案对比总表

| 维度 | A 多规则组合 | **B 跨页复合数据源注册** | C 通用查询式引擎 | D 汇总视图 |
|---|---|---|---|---|
| 可行性 | 高 | 中 | 低 | 高 |
| 数据粒度 / 同键 join | 不 join；只能并列 | **可，但必须先逐对证明同键**（§3） | 理论可，要先建 join 目录 | 不 join |
| 时效与缺失（unknown） | 沿用各页 | 新定义：任一侧缺/过期→None→MISSING_FACTS，不当 0 | 自建一套 | 沿用 |
| 权限 | 不变（超管+accounts） | 需定义复合页权限（建议底层页权限交集） | 行/列级难、易越权 | 同现状 |
| 改造成本（接口/表/迁移） | 低：0 接口 0 表 0 迁移（持久化 group 才 +1） | 中：无新 API、0 新表 0 迁移、需 1 决策 + 1 PRP | 高：多接口、多表、大迁移 | 低：1 只读接口、0 表 0 迁移 |
| 风险 | 语义误导、重复通知 | 口径/粒度/时效错配、fan-out 10000 | SQL 注入、性能、越权 | 语义误导 |
| 是否推荐 | 仅 D3/D4 的补充 | **推荐（唯一能做 D1 的方向）** | 不建议 | 仅 D4 |

> 也即：**A 最便宜但做不到同对象；B 是唯一能做到 D1 的方向但不便宜（要先过决策门）；C 不做；D 是 D4 的答案。**

## 5. 推荐路线（最小可行 + 分期）

前提：用户/负责人先在 Q-01 选 D1。以下仅在 D1 成立时适用。

### 5.1 必要的数据源决策门（AGENTS.md §11.1）

必须按 `docs/delivery/backend-data-source-decision-gate.md` 的强制顺序：只读证据调查 → 接口数据源决策 → 负责人确认 → 接口 PRP → 实现（`backend-data-source-decision-gate.md:37-47`）。原文要点（`AGENTS.md:285-290`）：

- 「后端业务接口开发前，必须先完成《接口数据源决策》，未完成不得编写接口代码。」（`AGENTS.md:287`）
- 「数据源决策必须先于接口 PRP；接口 PRP 必须引用决策文件和最终结论。」（`AGENTS.md:288`）
- 「`NEED_OWNER_DECISION` 是阻塞状态，未由项目负责人解决前不得编写接口代码或进入实现。」（`AGENTS.md:289`）

对本案的落地：

- 跨页组合属于「修改数据源 / 修改字段来源 / 修改聚合逻辑 / 修改数据新鲜度 / 修改会影响页面展示含义的数据契约」的任一（`backend-data-source-decision-gate.md:11-19`）→ **必须新建一份**《接口数据源决策》，文件放在 `docs/data-sources/decisions/{module}-{interface}-decision.md`（`backend-data-source-decision-gate.md:69-80`），文件内「接口总体状态」只取 `READY_FOR_PRP` / `BLOCKED_BY_OWNER_DECISION`（`:99-106`）。
- 现有 `docs/data-sources/decisions/notification-studio.md:1-17` 只覆盖现 8 页既有用途，没有任何跨页条款 → **不能拿它当跨页数据源决策**，必须另立。
- 未取得负责人批准前，决策只能写 `BLOCKED_BY_OWNER_DECISION`，且**不得写接口代码**（`backend-data-source-decision-gate.md:47`）。
- 决策必须逐数据集/字段组分类（不能用 MIXED，`:95,131`）、列数据血缘（`:133-139`）、写清短期/长期与退出条件（`:125-132`）、强制前置调查表（`:51-67`）。

### 5.2 推荐最小可行路线（分期）

| 期 | 做什么 | 产出 / 出口 | 不做什么 |
|---|---|---|---|
| P0（现在，0 代码） | 拿 Q-01 问用户定定义；确认是否 D1 | 一句书面定义；如否，转 A/D | 不写代码 |
| P1（只读文档） | 选 **1** 个候选对（§3 的 P-A/P-B/P-C 之一）+ 该对的 join 键，写《接口数据源决策》初稿 | 决策文件：逐字段血缘、粒度/唯一性证据、时区/新鲜度、缺失策略；状态先 `BLOCKED_BY_OWNER_DECISION` → 负责人决定 → 改 `READY_FOR_PRP`；再写 PRP 并引用 | 不写接口、不建表 |
| P2（最小实现，获批准后） | **只加 1 个复合 `DATA`/`QUERIES`/`SCOPES` 条目**（`studio_sources.py`）+ `TITLES`（`studio_runtime.py:28-43`）+ 前端可选页面（`NotificationStudio.tsx:392-397`；Q-07） | 1 个复合 `spec.k` 可配置、可试发；evaluate/render/collect 复用；0 新表 0 迁移；补单测 | 不做泛化、不做第二对 |
| P3（扩面，逐对） | 每加一对，各自重走 P1（新决策 + 新 PRP） | 逐对上线 | 不合并成通用引擎 |

**最小可行 = P0 → P1 → P2 的一个纵向切片，不得先写代码。** 若负责人只接受「轻量」：走 4.1 的 A1/A2（只是分组/汇总，不叫跨界面条件）。若答案是 D4：走 4.4。

### 5.3 验收（未来实现时）

- [ ] 流程：Q-01 定义有负责人书面确认；数据源决策总体状态 `READY_FOR_PRP`（无残留 `NEED_OWNER_DECISION`）；PRP 引用决策文件（`AGENTS.md:288`）。
- [ ] 数据结构：`GET studio` 的 `pages[复合key]` 只暴露获批字段；`Object.keys(data.pages[k])` 可取；字段 key 命名空间无重名；`messageFields`/正文变量可用（`studio_sources.py:240-247`）。
- [ ] 校验：未注册的跨页 key → `invalid page field`（`studio_sources.py:256-258`）；scope 不在 `SCOPES[复合key]` → 拒；`selections` 必须精确匹配（`studio_api.py:153-157`）。
- [ ] 判定真值：两侧都满足 → True；任一侧缺/null/过期 → `None` → `MISSING_FACTS`（不是 0，`studio_runtime.py:354-356`）；超出 maxAge 的行不参与；同对象无重复行（无 fan-out）；`>10000 → SCAN_LIMIT` 不发送（`studio_runtime.py:338-340`）。
- [ ] 回归：现 8 页 `DATA`/`QUERIES` 不变；`test_studio.py` 既有基线通过；无 alembic 迁移；不动 `old-system/`；不连生产库。
- [ ] 交付物：实现报告、更新 `docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`（若属该范围）与 `frontend/public/help/notification-studio.html`（按前序字段覆盖任务的约定）。

### 5.4 回滚

- 本提案**未改任何东西**，无回滚事项。
- 未来 P2 回滚（建议）：① 先关总停发/自动开关（`studio_runtime.py:46-55`）并停 worker；② 用现有 API 把 `spec.k`=复合键的规则 `暂停`（`studio_api.py:233-236`）并导出；③ **注意**：回滚代码后旧版 `Spec` 的 `k not in DATA`（`studio_sources.py:229`）会让 `studio()` 里 `RuleOut(**row["spec"])` 构造抛错 →「回滚前必须把这些规则的数据导出并从读取路径隔离」（可复用既有隔离/回滚文档思路）；至少先把它们的版本记录移走；④ 代码回到上版；⑤ 复核现 8 页正常。回滚的详细维护脚本在 PRP 内定义，不自动运行。
- 无 DB schema 迁移（建议 0 迁移）→ 无需 alembic downgrade；`ops_notice_states` 的既有数据不受影响。若后续选了有迁移的方案，must 写 downgrade 条件。

## 6. 风险清单与缓解

| ID | 风险 | 级别 | 缓解 |
|---|---|---|---|
| R-01 | 定义未确认就开工，做错方向 | blocker | Q-01 阻塞；先定义后设计（§1） |
| R-02 | 同键 join 不成立（重复/未覆盖/空值）→ 误报漏报 | high | 逐对《数据源决策》取证；无证据不实现（§5.1）；只上 1 对 |
| R-03 | join fan-out 把 >10000 行 → `SCAN_LIMIT` 整规则放弃 | high | 先做聚合/去重；选小 cardinality；做 row 上限单测（`studio_runtime.py:338-340`） |
| R-04 | 时效错配：各页 observed 字段不同（§2.8），跨日/跨时点 | high | 定义同一业务日/时点和窗口；任一侧过期→unknown；负责人确认（Q-03/Q-04） |
| R-05 | 权限：复合页跨过页面权限边界；现有仅超管 | medium | 仅超管现状，开非超管时用底层页面权限交集；`dispatch` 也复查（§2.7） |
| R-06 | 字段重名（`sales_amount` 等）| medium | 字段 key 加页命名空间、label 去重（§2.2）；正文 token 同步 |
| R-07 | 改共享 `DATA` 伤到现 8 页 | medium | 只追加新的复合 key；不改原条目；回归测试 |
| R-08 | 每对都手写 SQL → 长期膨胀 | medium | 只做 1 对已批；不做通用引擎；每次新数据源决策 |
| R-09 | 把 A（轻量）当成 B 卖给用户 | medium | 文案硬写「非同一对象联动」；§4 对比表 |
| R-10 | 回滚后旧代码不认复合 k 导致列表 500 | medium | §5.4 三步：先停、导出隔离、再回代码 |

## 7. 待负责人决策的问题

| 编号 | 问题 | 选项/建议 | 为什么必须答 |
|---|---|---|---|
| Q-01 | 「跨界面」定义是哪一种？ | D1 / D2 / D3 / D4（§1）；建议先答这个 | 决定走哪条路，成本差 10 倍 |
| Q-02 | 首个候选对与字段？（若 D1） | 候选 P-A/P-B/P-C（§3），或用户指定 | 决定《数据源决策》的调查范围 |
| Q-03 | 同键 join 的键与粒度/时点？ | 如 `origin+store_id+local_sku`、同一业务日（America/Los_Angeles）/同一快照？是否接受 1:0/1:N？ | 未确认前不能假设可 join；需证据 |
| Q-04 | 缺失/过期 policy 与阈值？ | 任一侧 null/过期→unknown 不告警；`maxAge` 取多少；用哪个 observed | 现 `maxAge` 1–10080（`studio_sources.py:212`）没有跨页语义 |
| Q-05 | 权限：仍只超管？若开给非超管，复合页权限怎么算？ | 建议 = 底层页面 permission key 的交集 | 现无 page 级权限（§2.7） |
| Q-06 | 允许的 `scope` / `selections`？ | 取底层 SCOPES 交集（如 only sku） | `SCOPES` 各页不同（§2.5） |
| Q-07 | 复合数据源在 UI 上如何出现？ | 新「复合数据源」分组，不塞导航；需改 `NotificationStudio.tsx:392-397` 的 groups 过滤 | 页面下拉只认 `navigation` |
| Q-08 | 是否批准新建《接口数据源决策》与 PRP，是否接受「0 新表 0 迁移」的复用 `ops_notice_states`？ | 是/否；模板见 gate 文档 | 11.1 强制门 |
| Q-09 | 是否接受先只做 1 对，不做通用引擎？ | 建议是（方案 B 最小路径） | 控制范围与成本 |
| Q-10 | 生产不做、真实外发不启用，是否明确？ | 本提案不涉生产；未来实现仍走原开关 | 最高规则 4 / 安全边界 |

## 8. 明确声明

- **本文件是只读调研提案；未实施、未改代码、未改测试、未改配置，仅供参考。**
- 本次任务只新增 `docs/design/notification-cross-page-alert-proposal.md`；未改 `backend/`、`frontend/`、`old-system/` 的任何文件。
- 未连接数据库，未调用外部 API，未做生产部署，未提交。
- 文中所有「成本」「分期」是提案估计，不是承诺；所有候选 join 说法只是待验证候选。

## 9. 引用索引（文件:行）

- `backend/app/modules/notification_rules/studio_sources.py:1,11-12,32-33,34-108,111-161,164-168,179-182,185-194,197-200,207-224,226-271,274-294`
- `backend/app/modules/notification_rules/studio_runtime.py:46-55,119-136,192-207,248-275,278-340,341-356,394-425,443-459,536-562`
- `backend/app/modules/notification_rules/studio_api.py:96-111,114-145,148-158,161-212,215-262,265-287,290-320,323-335`
- `backend/alembic/versions/20261218_0125_notice_studio.py:23-27,28-36`
- `backend/app/modules/notification_rules/router.py:45`
- `backend/app/core/permissions.py:65-70`
- `backend/app/modules/iam/rbac_repository.py:488-499`
- `backend/app/modules/business_connectors/tasks.py:19-34`
- `frontend/src/pages/settings/NotificationStudio.tsx:392-397,413,1262-1271,1354`
- `AGENTS.md:285-290`
- `docs/delivery/backend-data-source-decision-gate.md:11-19,37-47,51-80,99-106,125-139`
- `docs/data-sources/decisions/notification-studio.md:1-17`

（完）
