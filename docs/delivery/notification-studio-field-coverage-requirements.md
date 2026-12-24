# 通知规则字段覆盖需求规格

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FC-REQ-001 |
| 任务 | t1 — 通知规则字段覆盖：现状审计与需求规格（只读） |
| 团队 | notification-studio-field-coverage |
| 作者 | requirements-analyst（需求分析 / 只读审计） |
| 日期 | 2026-12-24 |
| 状态 | 需求规格（待评审）。只读审计产物，不是实施授权；本轮未改任何生产代码、测试、数据库或配置 |
| 唯一交付 | `docs/delivery/notification-studio-field-coverage-requirements.md` |

**结论先行**：选择数据源页面后「条件字段」下拉的选项，逐字等于 `Object.keys(data.pages[k])`（`frontend/src/pages/settings/NotificationStudio.tsx:413`、`:1352-1360`），而 `data.pages` 就是后端 `GET /api/business-rules/notification-studio` 原样返回的 `studio_sources.DATA`（`backend/app/modules/notification_rules/studio_api.py:188-189`）。缺口的根因不是前端漏渲染，而是后端**手写的 `DATA` 字段白名单只有 56 个字段**，与 8 个页面自己的列表列目录（`*ColumnFields`）严重不对齐；`QUERIES` 的 SELECT 投影也只选了这 56 个字段。要修，必须**同页同源、同时补 `DATA` 与 `QUERIES`**；前端只在「条件字段」Select 上补 `showSearch` 等可用性小改即可（新增字段会自动出现，不改前端字段清单也会显示）。

---

## 0. 阅读指引（本文件怎么用）

- §1：现状审计——8 个数据源页面、逐跳数据通路（文件:行）与根因。
- §2：逐页「页面列表列 → DATA 字段」覆盖矩阵（必需交付 1）。
- §3：缺失字段逐项台账——建议键/标签/类型/来源列/单位/示例/初值/运算符/是否纳入及理由（必需交付 2）。
- §4：编号需求清单 `R-01` 起 + 可复现验收示例（字段+条件）（必需交付 4）。
- §5：拟改文件白名单、文档更新清单与不得改的边界（必需交付 5）。
- §6：风险、待确认与未验证项。

**口径声明**：本文件是**静态只读审计**：只读取工作区文件，不运行应用、不连接数据库、不访问生产、不改 `backend/`、`frontend/`、`old-system/`。所有 `文件:行` 均按 2026-12-24 的工作区快照（`git` 工作树）标注；若后续实现改动行号，以符号名（`DATA`、`fields(k)` 等）定位为准。

---

## 1. 现状审计：数据通路与根因

### 1.1 8 个数据源页面 = `DATA` 的 8 个 key（与 navigation 一一对应）

`navigation.ts` 的 `page(groupKey, key, ...)` 把页面 key 拼成 `${groupKey}_${key}`（`frontend/src/config/navigation.ts:110-129`，`key` 字段（即 `${groupKey}_${key}`）在第 117 行）。8 个页面定义与后端 `DATA` 的块位置如下（`set(DATA) == set(QUERIES)` 且 `len(DATA) == 8` 有既有测试断言：`backend/tests/modules/notification_rules/test_studio.py:43-44`）：

| # | 页面 key | 页面标题 | navigation 定义行 | `DATA` 块（studio_sources.py） | 页面列表列目录（审计依据） |
|---|---|---|---|---|---|
| 1 | `pmc_purchase_board` | 采购看板 | `navigation.ts:315` | `:35-44` | `purchaseBoardTypes.ts:311-331`（`purchaseBoardColumnFields`，19 列） |
| 2 | `data_center_task_center` | 任务中心 | `navigation.ts:395` | `:45-59` | `SyncTaskTable.tsx:70-198`（同步任务总控 9 列）+ `SyncTaskLogDrawer.tsx:410-471`（运行记录 8 列） |
| 3 | `products_listing_management` | Listing管理 | `navigation.ts:159` | `:60-67` + `:166-168` | `listingManagementData.ts:132-169`（`listingColumnFields`，36 列） |
| 4 | `sales_daily_sales` | 每日销售 | `navigation.ts:177` | `:68-76` | `dailySalesTypes.ts:92-132`（`dailySalesColumnFields`，39 列含「操作」） |
| 5 | `sales_order_profit` | 订单利润 | `navigation.ts:178` | `:77-86` | `orderProfitTypes.ts:124-171`（`orderProfitColumnFields`，37 列含「操作」） |
| 6 | `warehouse_wfs_fee_alert` | WFS费用异常 | `navigation.ts:192` | `:87-92` | `wfsFeeAlertTypes.ts:125-149`（`wfsFeeAlertColumnFields`，23 列） |
| 7 | `products_product_management` | 产品管理 | `navigation.ts:158` | `:93-107` | `productManagementTypes.ts:152-167`（`productColumnFields`，14 列）+ `ProductManagementTable.tsx:128-421` 的 `allColumns` 22 列（其中 8 列被 `hiddenProductColumnKeys` 隐藏） |
| 8 | `warehouse_inventory_alert` | 库存预警 | `navigation.ts:191` | `:162-165`（= `DATA[LISTING].copy()`） | **无自有页面组件**（路由兜底 `ComingSoonPage`，`frontend/src/router/routes.tsx:183-257` 无该页分支、`:256-257` 兜底）；按 `docs/data-sources/decisions/notification-studio.md:10`「库存预警使用 Listing 同粒度当前快照」复用 Listing 管理列目录（36 列） |

> 列目录是前端「列设置」所用的 `*ColumnFields` 常量（例如 `dailySalesTypes.ts:92` 起、`listingManagementData.ts:132` 起）。「操作」列不是数据列，下文覆盖统计不计。产品管理 `productColumnFields` 只列 14 个可选列；`ProductManagementTable.allColumns` 另有 `tags/productGrade/suggestedPrice/minimumPrice/wfsDeliveryFee/linkedPlatformSkuCount/dataCompleteness/updatedAt` 8 个隐藏列（`ProductManagementPage.tsx:61-79` 的 `hiddenProductColumnKeys`）——它们不进入「列设置」列目录，但仍会在表格出现，单独在 §2.7 说明。

### 1.2 完整数据通路（逐跳，文件:行）

1. **页面 key 生成**：`frontend/src/config/navigation.ts:110-129` 的 `page()` 用 `key` 字段（即 `${groupKey}_${key}`）（第 117 行）拼出上述 8 个 key。
2. **API 响应模型**：`Studio.pages: dict[str, dict[str, Parameter]]`（`backend/app/modules/notification_rules/studio_api.py:33`；`Studio` 类 32-42）。`Parameter` 的字段是 `label/unit/choices/sample/initial/op`（`backend/app/modules/notification_rules/studio_sources.py:15-21`；前端同名结构见 `frontend/src/api/notificationStudio.ts:2-9`）。
3. **GET 端点**：`@router.get("", response_model=SuccessEnvelope[Studio, None])` 在 `studio_api.py:161`，`studio()` 在 162-212；关键一行 `data=Studio(pages=DATA, ...)` 在 **188-189**（`pages` 就是原样的 `DATA`，没有过滤/裁剪）。
4. **DATA 定义**：`studio_sources.py:34` `DATA = {` 到 `:108`；8 个块：`:35-44` PMC、`:45-59` TASK、`:60-67` LISTING、`:68-76` DAILY、`:77-86` ORDER、`:87-92` WFS、`:93-107` PRODUCT；`:162-168` 再设 `INVENTORY = "warehouse_inventory_alert"`、`DATA[INVENTORY] = DATA[LISTING].copy()`（164）并 `DATA[LISTING].update(average_rating=..., review_count=...)`（166-168）。
5. **前端取数**：`fetchStudio` 在 `frontend/src/api/notificationStudio.ts:59-60`（`backendRequest<Studio>(base).data`；`base` 见同文件 `:58`）。
6. **「数据源页面」是 data.pages 过滤 navigation 得到的**：`NotificationStudio.tsx:392-397` 的 `groups = navigation.map(... children: g.children.filter((p) => data.pages[p.key]))`（过滤条件在 395）。所以视觉上可选的「数据源页面」= `navigation` ∩ `data.pages`，实际就是 `DATA` 的 8 个 key（不多不少）。
7. **字段选项的唯一来源**：`sources`（398-412）从 `data.pages` 的 `Object.entries` 构造，`defs = sources[k][2]`（549）；**`fields = (key: string) => Object.keys(data.pages[key])` 在 413 行**；「条件字段」Select 的 `options={fields(k).map((value) => ({value, label: defs[value].label}))}` 在 **1352-1360**（`aria-label="条件字段"` 1353）。同理：消息展示字段 `fields(k)` → 1568-1581、插入变量 `fields(k)` → 785-795 与 1602-1609、模拟验证 `fields(k)` → 799-805、默认草稿前两条条件 `fields(key).slice(0,2)` → 435-437。
8. **提交校验（后端白名单闭环）**：`Spec.validate_config` 在 `studio_sources.py:226-271`：
   - `if self.k not in DATA ... raise ValueError("invalid source...")` — `:229-230`
   - `messageFields` 必须 `<= DATA[self.k].keys()` — `:240-244`
   - 正文变量 `{...}` 的 label 必须来自 `{业务对象,页面,规则名称} | {f.label for f in DATA[self.k].values()}` — `:245-247`
   - **条件字段**：`field = DATA[self.k].get(c.key); if not field: raise ValueError("invalid page field")` — `:255-258`；枚举必须 `op in (属于,不属于)` 且 `value ⊆ choices 的显示值` — `:259-266`；数值必须 `op in OPS` 且 `value` 非 list — `:267-268`。
9. **评估/渲染**：`evaluate(spec,row)` 在 `:274-294`：`v = row.get(c.key)`、`field = DATA[spec.k][c.key]`（279-280）；list → `field.choices.get(...)`，判 `label in c.value == (c.op == "属于")`（281-285）；数值 → `OPS[c.op](Decimal(str(v)), Decimal(str(c.value)))`（286-291）；否则 `return None`（292-293）。`studio_runtime.collect` 在 `:353` 调 `evaluate(spec,row)`，`hit is None` 时 `reason = "MISSING_FACTS"` 并跳过（`:353-356`）。`render` 用 `DATA[spec.k]` 的 `label/unit/choices` 拼消息（`:192-207`，`values[f.label] = ...` 在 199）。
10. **查询投影**：`scoped_source(page,scope)` 在 `studio_runtime.py:248-275`，核心是把 `QUERIES[page].replace(":account","boundary.ref")` 嵌进 `CROSS JOIN LATERAL ({query}) data`（`:250`、`:272-275`）；`collect` 的 SQL 是 `WITH src AS ({scoped_source(...)}) SELECT src.* ...`（`:312-322`）。**只有 QUERIES 的 SELECT 列会成为 `row` 的键**；如果 DATA 有而 SELECT 没有 → `row.get(key)` 为 None → `evaluate` 返回 None → `MISSING_FACTS`；如果 SELECT 有而 DATA 没有 → `Spec.validate_config` 先报 `invalid page field`。`QUERIES` 全文 `studio_sources.py:111-161`（逐页：PMC 112-120、TASK 121-126、LISTING 127-132、DAILY 133-139、ORDER 140-147、WFS 148-153、PRODUCT 154-160；INVENTORY 复用 LISTING 的 QUERIES，见 165）。
11. **TITLES**：`studio_runtime.py:28-43` 的 `TITLES = dict(zip(DATA, (...8 个中文标题...)))`，要求 `DATA` 的 8 个 key 与顺序不变（不要重排或增删 key）。

### 1.3 根因（三条，均可引用）

1. **直接原因（字段白名单手工裁剪、与页面列目录无自动关系）**：`DATA`（`studio_sources.py:34-108`）是一份手写的「通知可用的受控字段清单」，只有 56 个字段：PMC 8、TASK 8、LISTING 8（6 个在 60-67 的 dict + 166-168 追加 2 个）、DAILY 7、ORDER 8、WFS 4、PRODUCT 7、INVENTORY 6（`DATA[LISTING].copy()` 发生在 `LISTING.update()` 之前，所以 INVENTORY 没拿到 average_rating/review_count —— 见 1.4 附注）。而各页列表列目录（`purchaseBoardColumnFields` 19、`listingColumnFields` 36、`dailySalesColumnFields` 39、`orderProfitColumnFields` 37、`wfsFeeAlertColumnFields` 23、`productColumnFields` 14 等）**从未被后端读取**：全仓库没有把 `*ColumnFields` 与 `DATA` 关联的生成器或断言。两个手工维护的集合自然漂移 → 下拉只显示 `Object.keys(DATA[k])`，页面列表上大量列找不到对应可条件字段。
2. **配套原因（投影同样只覆盖白名单）**：每页 `QUERIES` 的 SELECT 只列了同名 56 个字段（`studio_sources.py:111-161`）。所以「只在 DATA 加 key」会让 `row.get(key)` 永远 None → `evaluate` 返回 None（`:292-293`）→ `collect` 记 `MISSING_FACTS`（`:353-356`）→ 规则永远不命中；「只在 QUERIES 加列」又会先被 `Spec.validate_config` 的 `invalid page field`（`:255-258`）拒绝。必须**同时改 `DATA` 与 `QUERIES`**。
3. **附带缺陷**：`warehouse_inventory_alert` 的 `DATA[INVENTORY] = DATA[LISTING].copy()`（`:164`）在 `DATA[LISTING].update(average_rating=..., review_count=...)`（`:166-168`）**之前**，复制体只有 6 个字段；Listing 同源快照已有 average_rating / review_count。这是 `warehouse_inventory_alert` 少 2 个可选字段的直接原因，需要同步修复（见 R-08）。
4. **不是前端/展示 bug**：`fields(k)` 是 `Object.keys(data.pages[k])`（413），没有前端硬编码字段清单、没有本地白名单；`sources`/`defs` 也全来自 API（398-412、549）。前端的选项就是服务端白名单的忠实投影，因此**改前端不能凭空多出字段**。

### 1.4 前端是否直接消费 `data.pages`？（是——不改前端也能显示新字段）

**是，直接消费**。逐点证据：

- `data.pages`（`Studio` 响应）→ `groups` 过滤（`NotificationStudio.tsx:392-397`）→ `sources`（398-412，逐字段读 `label/unit/choices/sample/initial/op`）→ `defs`（549）→ `fields(k)=Object.keys(data.pages[key])`（413）。
- 条件字段下拉：`options={fields(k).map(value => ({value, label: defs[value].label}))}`（1352-1360）。
- 消息展示字段：`options={fields(k).map(...)}`（1568-1581，已带 `showSearch` 1572-1573 / `optionFilterProp="label"` 1573）。
- 插入变量：`Object.keys(variables)` 来自 `fields(k).map(id => [defs[id].label,...])`（785-795、1602-1609）。
- 模拟验证字段：`simulationFields` 由 `fields(k)` 过滤 body 引用的字段（799-805、1625-1644）。
- 默认草稿：`draft(key,id).conditions = fields(key).slice(0,2).map(x => condition(key,x))`（435-437）；`condition()` 用 `sources[key][2][id]` 的 `op/choices/initial`（414-423）。
- 提交前 body 变量校验的 `allowed` 集合也来自 `Object.values(data.pages[x.k]).map(f => f.label)`（663-668）。

**结论**：新增 `DATA[k][newkey]` 后，下一轮 GET 的 JSON 里就有它——条件字段、消息展示字段、插入变量、模拟验证全部自动出现（后端 `Spec.validate_config` 和 `evaluate` 也会认）。**不改前端字段清单也能显示新字段**；前端不需要、也不应该再维护第二份字段表。唯一需要的前端改动是**选项变多后的可用性**（§1.5）与测试。

> 附注（必须同时处理的既有不一致）：`DATA[INVENTORY]` 因 `.copy()` 时机（164 vs 166-168）缺 `average_rating`、`review_count`（LISTING 有 8 个、INVENTORY 只有 6 个）。修复时对 INVENTORY 也要补齐这两个既有 Listing 字段（R-08），否则库存预警页仍比 Listing 少「评分」「评论数」两个选项。

### 1.5 大选项量对下拉可用性的影响（是否需 showSearch 等）

- 现状每页选项数 = `len(DATA[k])`：PMC 8、TASK 8、LISTING 8、DAILY 7、ORDER 8、WFS 4、PRODUCT 7、INVENTORY 6。**「条件字段」Select 现在没有 `showSearch`**：`NotificationStudio.tsx:1352-1360` 的 `<Select aria-label="条件字段" options={...} value={c.key} onChange={...} />` 没有 `showSearch`/`optionFilterProp`（对比消息展示字段 Select 1568-1581 已有 `showSearch` 1572 与 `optionFilterProp="label"` 1573；插入变量 1604 也有 `showSearch`）。Ant Design 单选的 `showSearch` 默认 false（关闭）→ 只能滚轮逐项找。
- 本轮按 §3 建议补齐后，单页选项最大值将到 **约 30**（DAILY 7→30、ORDER 8→24、LISTING 8→16、PMC 8→15 等；全部新增 68 个，56→124——精确数字以 §2.9 为准）。此时手滚找「广告费」很费力；**必须（R-09）给「条件字段」Select 加 `showSearch` 与 `optionFilterProp="label"`**（label 是中文，value 是英文 snake_key；不设 `optionFilterProp` 会搜 value 的英文 key，用户搜「广告费」搜不到）。建议同时保留 `aria-label="条件字段"`；可候选：按 `label` 做 `filterOption`（默认按 option.label 的字符串包含即可）。`消息展示字段`/`插入变量` 已具备 showSearch，不必重复改。
- 数量本身不会造成性能问题：Ant Design `Select` 默认 `virtual` 虚拟滚动（antd 5），< 100 个 option 的 DOM/交互无压力；后端 GET 一次返回所有 8 页 `pages`（当前 56 字段，补后 124 字段）仍是同一响应，序列化增量可忽略（见 `studio_api.py:189`）。**不需要改分页、懒加载或接口结构**。
- **顺序/默认值**：`Object.keys(data.pages[k])` 的顺序 = Python dict 插入顺序（JSON 对象保序）。`draft()` 用 `fields(key).slice(0,2)` 作为默认条件（435-437）——新增字段**必须追加在每个 page dict 的现有 key 之后**，否则会改写新建规则的默认条件字段（旧行为破坏）。这条也写进 R-04/R-09。
- 另一个 UI 细节：字段 `label` 必须在 same page 内唯一（`render` 用 `values[f.label]` 作 dict key，`studio_runtime.py:199`；`body` 变量允许集用 label 集合，`:245-247`）。新字段中文标签勿与同 page 现 label 重名（§3 已检查）。

---

## 2. 逐页「页面列表列 → DATA 字段」覆盖矩阵

**判定口径（全节一致）**

- **列目录**：取该页前端列设置使用的 `*ColumnFields` 常量（§1.1）；`操作` 列不是数据列，只列一行「—」。产品管理另列 `allColumns` 隐藏列（§2.7）。任务中心因 `DATA` 取 `gov_integration_sync_runs` 的**单次运行**事实，主对照取 `SyncTaskLogDrawer.tsx:410-471` 的「运行记录」列，`SyncTaskTable.tsx:70-198` 的「同步任务总控」列另表列示（只作透明度，不是该适配器的行粒度）。
- **当前是否可选**：`是` = 存在一个现有 `DATA[k]` 字段与该列**语义直接对应**（该键在 `Object.keys(data.pages[k])` 中，即可在「条件字段」下拉中直接选）；`部分` = 只能用心有字段的片段/子指标拼出，不构成该列的完整可条件字段；`否` = 没有对应字段（缺失）。
- **缺失**：`本轮补 M-xxx` = 在 §3.1 有完整建议并将被 R-01 采纳；`不纳入（类型）` = 不可条件化或本轮不做，逐项理由在 §3.2；`已覆盖` = 无缺口。
- **类型**只用题目要求的五类：`数值`（含可比较的金额/计数）、`枚举`（有限取值，`属于/不属于`）、`文本`（含标识/链接/数组文本）、`日期`（日期/时间）、`派生`（SQL/算式派生）。
- 当前 `DATA[k]` 全量（审计起点，`studio_sources.py:34-108` 原样）：PMC 8、TASK 8、LISTING 8、DAILY 7、ORDER 8、WFS 4、PRODUCT 7、INVENTORY 6，**合计 56**；`fields(k)` 就等于这 56 个键（无其它来源，§1.4）。

### 2.1 `pmc_purchase_board` — 采购看板（19 列）

列目录：`frontend/src/pages/pmc/purchase-board/purchaseBoardTypes.ts:311-331`（`purchaseBoardColumnFields`）；渲染列见 `components/PurchaseBoardTable.tsx:89-256`。`DATA`：`studio_sources.py:35-44`。


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | purchaseOrderSn | 采购单号 | 否 | — | 缺失 → 不纳入（文本） |
| 2 | draftNo | 草稿号 | 否 | — | 缺失 → 不纳入（文本） |
| 3 | sku | SKU / 产品 | 否 | — | 缺失 → 不纳入（文本；监控范围 scope=sku 可限定） |
| 4 | store | 店铺 | 否 | — | 缺失 → 不纳入（文本；监控范围 scope=store 可限定） |
| 5 | itemId | ItemID 归属 | 否 | — | 缺失 → 不纳入（文本/复合） |
| 6 | gtin | GTIN | 否 | — | 缺失 → 不纳入（文本） |
| 7 | owner | 负责人 | 否 | — | 缺失 → 不纳入（文本；监控范围 scope=owner 可限定） |
| 8 | orderDate | 下单日期 | 否 | — | 缺失 → 不纳入（日期） |
| 9 | quantity | 采购量 | 是 | quantity_allocated（已分配数量） | 已覆盖（列渲染 row.quantityAllocated，PurchaseBoardTable.tsx:163） |
| 10 | progress | 收货进度 | 部分 | quantity_received、quantity_allocated | 部分 → 本轮补 M-PMC-07 progress_percent（派生） |
| 11 | arrivalDate | 到仓日期 | 否 | — | 缺失 → 不纳入（日期） |
| 12 | purchaseCycleDays | 采购交期 | 否 | — | 缺失 → 本轮补 M-PMC-01 purchase_cycle_days |
| 13 | skuCycle | 实际采购交期 | 否 | — | 缺失 → 本轮补 M-PMC-02 sku_cycle_days；子指标 M-PMC-03 sku_cycle_unstable |
| 14 | approvalCycleDays | 审批周期 | 否 | — | 缺失 → 本轮补 M-PMC-04 approval_cycle_days |
| 15 | stage | 状态 | 是 | stage_code（采购阶段）；wfs_not_ready（WFS未就绪） | 已覆盖（StageCell 的 WFS 待转换标签，PurchaseBoardCells.tsx:48） |
| 16 | overdue | 逾期 | 是 | overdue_days（逾期天数） | 已覆盖（OverdueCell，PurchaseBoardCells.tsx:21-31） |
| 17 | amountAllocated | 金额 | 否 | — | 缺失 → 本轮补 M-PMC-05 amount_allocated |
| 18 | unitPrice | 单价 | 否 | — | 缺失 → 本轮补 M-PMC-06 unit_price |
| 19 | planSn | 计划号 | 否 | — | 缺失 → 不纳入（文本） |


> 既有 DATA 无主表同名列（保留、不改）：`quantity_total`（采购数量，详情「单总量」）、`remaining_quantity`（剩余数量）、`threshold_days`（预警阈值天数，超时表阈值提示）。“采购量”这一列在 `PurchaseBoardTable.tsx:163` 渲染的是 `row.quantityAllocated`，不是 `quantity_total`，所以本矩阵把 quantity 记到 `quantity_allocated`。

### 2.2 `data_center_task_center` — 任务中心

**2.2.1 运行记录列表（主对照，`SyncTaskLogDrawer.tsx:410-471` 的 `logColumns`）**

`DATA[data_center_task_center]`（`studio_sources.py:45-59`）取 `gov_integration_sync_runs` 一行 = 一次已结束运行（QUERIES 121-126：`status IN ('failed','succeeded')`）。本页的「列表列」逐项：


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | runAt | 执行时间 | 否 | — | 缺失 → 不纳入（日期） |
| 2 | triggerType | 触发 | 否 | — | 缺失 → 本轮补 M-TASK-01 trigger_type |
| 3 | status | 状态 | 部分 | status（运行状态） | 部分覆盖：DATA choices 只有 失败/成功（QUERIES WHERE failed/succeeded，studio_sources.py:125-126） |
| 4 | duration | 耗时 | 是 | elapsed（运行时长，分钟） | 已覆盖（elapsed） |
| 5 | stage | 失败阶段 | 否 | — | 缺失 → 不纳入（派生，由 errorSummary 文本判定） |
| 6 | errorSummary | 错误码 | 否 | — | 缺失 → 不纳入（文本 error_code） |
| 7 | requestId | 请求ID | 否 | — | 缺失 → 不纳入（文本） |
| 8 | actions | 操作 | — | — | 非数据列，不判 |


**2.2.2 同步任务总控列表（`SyncTaskTable.tsx:70-198` 的 `baseColumns`；配置/任务定义行，不是 DATA 的行粒度）**


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | taskName | 任务名称 | 否 | — | 不属于 run 行；interface_key 只枚举采购计划/采购单/采购入库三项（DATA 45-59），不能代表全部 taskName → 不纳入 |
| 2 | module | 模块 | 否 | — | 缺失；在配置表（非当前 QUERIES）→ 不纳入 |
| 3 | autoSync | 自动同步 | 否 | — | 缺失；配置表/布尔 → 不纳入 |
| 4 | frequency | 同步频率 | 否 | — | 缺失 → 不纳入（文本） |
| 5 | nextRunAt | 下次同步时间 | 否 | — | 缺失 → 不纳入（日期） |
| 6 | lastStatus | 最近状态 | 部分 | status（status 仅 failed/succeeded 的运行） | 部分；任务状态的 已调度/运行中/部分成功/超时/已停用 未覆盖 → 不纳入（需新字段/新投影） |
| 7 | lastRunAt | 最近同步时间 | 否 | — | 缺失 → 不纳入（日期） |
| 8 | todayResult | 今日成功/失败 | 否 | — | 缺失 → 不纳入（派生聚合，todaySuccess/todayFailed） |
| 9 | actions | 操作 | — | — | 非数据列，不判 |


**2.2.3 工作项列表（`SyncTaskLogDrawer.tsx:473-...` 的 workItemColumns）**：`批次`、`请求类型`、`状态`、`尝试次数`、`响应数量`、`错误码`、`错误说明`、`HTTP`、`上游返回码`、`上游说明` 等属 `gov_integration_sync_run_work_items` 子表，不在当前 `QUERIES`；非本轮。另，`DATA` 8 个字段里 `work_items_total/failed/succeeded`、`records_seen/written` 在运行记录详情/摘要里可见，但 `logColumns` 的 8 列没有单独列名——它们属于「运行结果汇总」而非列表列；已是既有可选字段，保留。

**数据口径附注**：`DATA` 的 `status` choices 是 `failed=失败, succeeded=成功`（`studio_sources.py:46`）；`interface_key` 3 个 choice（47-52）。页面「状态」列还显示 已调度/运行中/已停用 等（`syncTaskTypes.ts:4-5`），那些值 QUERIES 已过滤掉，不会出现——属于部分覆盖，不是新字段可解决的问题。

### 2.3 `products_listing_management` — Listing管理（36 列）

列目录：`frontend/src/pages/products/listingManagementData.ts:132-169`（`listingColumnFields`，36 个 key，含 `sales90Days` 特殊拼写但标题是「近30天销量」）。`DATA`：`studio_sources.py:60-67` 的 6 个 key + `:166-168` 的 `average_rating`/`review_count` = 8 个。字段映射见 `listingManagementApi.ts:290-347`。


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | image | 图片 | 否 | — | 缺失 → 不纳入（文本/媒体） |
| 2 | productIdName | 商品ID/品名 | 否 | — | 缺失 → 不纳入（文本） |
| 3 | skuMsku | SKU/MSKU | 否 | — | 缺失 → 不纳入（文本） |
| 4 | storeOwner | 店铺/负责人 | 否 | — | 缺失 → 不纳入（文本；scope=store/owner 已可限定） |
| 5 | title | 标题 | 否 | — | 缺失 → 不纳入（文本） |
| 6 | imageCount | 图片数量 | 否 | — | 缺失 → 不纳入（需 monitor 投影，当前 QUERIES 无） |
| 7 | wooListingLinks | 独立站 | 否 | — | 缺失 → 不纳入（文本/链接） |
| 8 | listPrice | 划线价 | 否 | — | 缺失 → 本轮补 M-LST-01 strike_price_amount |
| 9 | hasStrikethrough | 有无划线价 | 否 | — | 缺失 → 不纳入（需 monitor 投影 monitor_has_strikethrough） |
| 10 | salePrice | 在售价 | 否 | — | 缺失 → 本轮补 M-LST-02 sale_price_amount |
| 11 | category | 类目 | 否 | — | 缺失 → 不纳入（文本） |
| 12 | wfsAvailableInventory | WFS可售库存 | 是 | wfs_available_quantity | 已覆盖 |
| 13 | inboundInventory | 在途库存 | 是 | inbound_quantity | 已覆盖 |
| 14 | listedAt | 上架时间 | 否 | — | 缺失 → 不纳入（日期；且需 first_wfs_available_date 非本表） |
| 15 | sales90Days | 近30天销量 | 是 | sales_30d（近30天销量） | 已覆盖（key 名含 90Days 是历史拼写，标题/语义=近30天，listingManagementApi.ts:312） |
| 16 | adSpend30Days | 近30天广告费 | 否 | — | 缺失 → 本轮补 M-LST-03 ad_spend_30d_amount |
| 17 | lifecycle | 生命周期 | 否 | — | 缺失 → 本轮补 M-LST-04 lifecycle_status |
| 18 | productGrade | listing等级 | 否 | — | 缺失 → 本轮补 M-LST-05 product_grade |
| 19 | listingStatus | Listing状态 | 否 | — | 缺失 → 不纳入（派生：normalizeListingStatus，listingManagementApi.ts:242-262，多列+monitor） |
| 20 | adEnabled | 广告状态 | 否 | — | 缺失 → 不纳入（需 monitor 投影 ad_enabled） |
| 21 | buyBoxStatus | 购物车状态 | 否 | — | 缺失 → 本轮补 M-LST-06 buybox_status（choices 用 normalizeBuyBoxStatus 映射，listingManagementApi.ts:264-288） |
| 22 | brand | 品牌 | 否 | — | 缺失 → 不纳入（文本） |
| 23 | walmartSeller | Walmart卖家 | 否 | — | 缺失 → 不纳入（文本） |
| 24 | sellerOfferCount | 卖家数量 | 否 | — | 缺失 → 不纳入（需 monitor 投影） |
| 25 | sellerNames | 卖家列表 | 否 | — | 缺失 → 不纳入（数组文本；需 monitor） |
| 26 | resold | 是否被跟卖 | 否 | — | 缺失 → 本轮补 M-LST-07 is_hijacked（true=是,false=否） |
| 27 | checkedAt | 监控日期 | 否 | — | 缺失 → 不纳入（日期；需 monitor monitor_checked_at） |
| 28 | rating | 评分 | 是 | average_rating（平均评分） | 已覆盖（`listingManagementApi.ts:327`） |
| 29 | reviewCount | 评论数 | 是 | review_count（评论数） | 已覆盖 |
| 30 | keyFeatures | 五点描述 | 否 | — | 缺失 → 不纳入（数组文本，monitor） |
| 31 | tags | 标签 | 否 | — | 缺失 → 不纳入（文本/JSON） |
| 32 | productTags | 产品标签 | 否 | — | 缺失 → 不纳入（文本/JSON） |
| 33 | fulfillmentMethod | 发货方式 | 否 | — | 缺失 → 本轮补 M-LST-08 fulfillment_type_name |
| 34 | gtin | GTIN | 否 | — | 缺失 → 不纳入（文本） |
| 35 | gptAnalysis | GPT分析 | 否 | — | 缺失 → 不纳入（文本/链接） |
| 36 | archiveReason | 归档原因 | 否 | — | 缺失 → 不纳入（文本；需 archive 表 join） |


> 既有 DATA 无主表同名列（保留）：`sales_7d`（近7天销量）、`sales_14d`（近14天销量）、`available_quantity`（可用库存）——`listingColumnFields` 里没有对应列名（但有的是筛选项/详情值），仍是既有可选字段，不影响矩阵。本轮新增列表列之外的任何 `model` 列都不在本表（只补列表列对照出来的缺口）。

### 2.4 `sales_daily_sales` — 每日销售（39 列，含「操作」）

列目录：`frontend/src/pages/sales/dailySalesTypes.ts:92-132`（`dailySalesColumnFields`）；字段映射 `dailySalesApi.ts:189-264`。`DATA`：`studio_sources.py:68-76`（7 个）。


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | image | 图片 | 否 | — | 缺失 → 不纳入（文本） |
| 2 | date | 日期 | 否 | — | 缺失 → 不纳入（日期） |
| 3 | store | 店铺 | 否 | — | 缺失 → 不纳入（文本；scope=store） |
| 4 | owner | 负责人 | 否 | — | 缺失 → 不纳入（文本；本页 SCOPES 无 owner） |
| 5 | sevenDaySales | 前7天销量趋势 | 否 | — | 缺失 → 不纳入（派生数组） |
| 6 | mskuProductId | 商品ID/品名 | 否 | — | 缺失 → 不纳入（文本） |
| 7 | skuProductName | SKU/MSKU | 否 | — | 缺失 → 不纳入（文本） |
| 8 | platform | 平台 | 否 | — | 缺失 → 不纳入（枚举候选 platform_code，本轮不做） |
| 9 | salesVolume | 销量 | 是 | sales_qty（销量） | 已覆盖 |
| 10 | orderCount | 订单量 | 是 | order_count（订单量） | 已覆盖 |
| 11 | salesAmount | 销售额 | 是 | sales_amount（日销售额） | 已覆盖 |
| 12 | averagePrice | 平均售价 | 否 | — | 缺失 → 本轮补 M-DAY-01 average_price（派生） |
| 13 | sampleQuantity | 送样量 | 否 | — | 缺失 → 本轮补 M-DAY-02 sample_qty |
| 14 | sampleExcludedAmount | 送样金额 | 否 | — | 缺失 → 本轮补 M-DAY-03 sample_amount |
| 15 | returnCount | 退货量 | 是 | return_qty（退货数量） | 已覆盖 |
| 16 | refundLossAmount | 退款金额 | 否 | — | 缺失 → 本轮补 M-DAY-04 refund_amount |
| 17 | returnRate30Days | 退货率30天 | 否 | — | 缺失 → 本轮补 M-DAY-05 return_rate_30d |
| 18 | adSpend | 广告费 | 否 | — | 缺失 → 本轮补 M-DAY-06 ad_spend_amount |
| 19 | semAdSpend | SEM费用 | 否 | — | 缺失 → 本轮补 M-DAY-07 sem_ad_spend_amount |
| 20 | totalAdSpend | 总广告费 | 否 | — | 缺失 → 本轮补 M-DAY-08 total_ad_spend_amount（派生） |
| 21 | adRatio | 广告占比 | 否 | — | 缺失 → 本轮补 M-DAY-09 ad_ratio |
| 22 | wfsDeliveryFee | WFS总配送费 | 否 | — | 缺失 → 本轮补 M-DAY-10 wfs_fee_total_amount |
| 23 | wfsLowPriceSurcharge | 低价配送附加费 | 否 | — | 缺失 → 本轮补 M-DAY-11 wfs_low_price_surcharge_amount |
| 24 | wfsDeliveryUnitPrice | WFS配送单价 | 否 | — | 缺失 → 本轮补 M-DAY-12 wfs_fee_unit_amount |
| 25 | commission | 佣金 | 否 | — | 缺失 → 本轮补 M-DAY-13 commission_fee_amount |
| 26 | purchaseCost | 采购总成本 | 否 | — | 缺失 → 本轮补 M-DAY-14 purchase_cost_total_usd |
| 27 | purchaseUnitPriceCny | 采购单价 | 否 | — | 缺失 → 本轮补 M-DAY-15 purchase_cost_unit_cny |
| 28 | firstLegCost | 头程总成本 | 否 | — | 缺失 → 本轮补 M-DAY-16 first_leg_cost_total_usd |
| 29 | firstLegUnitPriceCny | 头程单价 | 否 | — | 缺失 → 本轮补 M-DAY-17 first_leg_cost_unit_cny |
| 30 | storageFee | 总仓储费 | 否 | — | 缺失 → 本轮补 M-DAY-18 storage_fee_total_amount |
| 31 | storageUnitPrice | 仓储单价 | 否 | — | 缺失 → 本轮补 M-DAY-19 storage_fee_unit_amount |
| 32 | wfsAvailableInventory | WFS可售库存 | 是 | wfs_available_quantity（WFS可售库存） | 已覆盖 |
| 33 | orderProfit | 订单利润 | 否 | — | 缺失 → 本轮补 M-DAY-20 gross_profit_amount |
| 34 | profitMargin | 利润率 | 否 | — | 缺失 → 本轮补 M-DAY-21 gross_margin |
| 35 | roi | ROI | 否 | — | 缺失 → 本轮补 M-DAY-22 roi |
| 36 | costStatus | 成本状态 | 否 | — | 缺失 → 本轮补 M-DAY-23 cost_status（枚举） |
| 37 | systemOperationLog | 系统运营日志 | 否 | — | 缺失 → 不纳入（文本） |
| 38 | operationLog | 运营日志 | 否 | — | 缺失 → 不纳入（文本） |
| 39 | actions | 操作 | — | — | 非数据列，不判 |


> 既有 DATA 无主表同名列（保留、不改）：`gross_sales_qty`（毛销量）、`gross_order_count`（毛订单量）——页面列目录无「毛销量/毛订单量」列（API 有字段），不影响矩阵。

### 2.5 `sales_order_profit` — 订单利润（37 列，含「操作」）

列目录：`frontend/src/pages/sales/orderProfitTypes.ts:124-171`（`orderProfitColumnFields`）；字段映射 `orderProfitApi.ts:251-314`。`DATA`：`studio_sources.py:77-86`（8 个）。


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | image | 图片 | 否 | — | 缺失 → 不纳入（文本） |
| 2 | productIdName | 商品ID/品名 | 否 | — | 缺失 → 不纳入（文本） |
| 3 | skuMsku | SKU/MSKU | 否 | — | 缺失 → 不纳入（文本） |
| 4 | platform | 平台 | 否 | — | 缺失 → 不纳入（枚举候选，本轮不做） |
| 5 | store | 店铺 | 否 | — | 缺失 → 不纳入（文本；scope=store 不在本页 SCOPES） |
| 6 | owner | 负责人 | 否 | — | 缺失 → 不纳入（文本） |
| 7 | salesVolume | 销量 | 是 | sales_qty（销量） | 已覆盖 |
| 8 | orderCount | 订单量 | 是 | order_count（订单量） | 已覆盖 |
| 9 | salesAmount | 销售额 | 是 | sales_amount（日销售额） | 已覆盖 |
| 10 | averagePrice | 平均售价 | 否 | — | 缺失 → 本轮补 M-ORD-01 average_price（派生） |
| 11 | sampleQuantity | 送样量 | 否 | — | 缺失 → 不纳入（mart_order_profit_sku_day 无 sample_qty 列） |
| 12 | sampleAmount | 送样金额 | 否 | — | 缺失 → 不纳入（无来源列） |
| 13 | refundQuantity | 退货量 | 是 | return_qty（退货数量） | 已覆盖 |
| 14 | refundLossAmount | 退款金额 | 是 | refund_amount（退款金额） | 已覆盖 |
| 15 | returnRate30Days | 退货率30天 | 否 | — | 缺失 → 不纳入（模型无 return_rate_30d 列） |
| 16 | adSpend | 广告费 | 否 | — | 缺失 → 本轮补 M-ORD-02 ad_spend_amount |
| 17 | semAdSpend | SEM费用 | 否 | — | 缺失 → 本轮补 M-ORD-03 sem_ad_spend_amount |
| 18 | totalAdSpend | 总广告费 | 否 | — | 缺失 → 本轮补 M-ORD-04 total_ad_spend_amount（派生） |
| 19 | adRatio | 广告占比 | 否 | — | 缺失 → 本轮补 M-ORD-05 ad_ratio（派生） |
| 20 | wfsDeliveryFee | WFS总配送费 | 否 | — | 缺失 → 本轮补 M-ORD-06 wfs_fee_total_amount |
| 21 | wfsLowPriceSurcharge | 低价配送附加费 | 否 | — | 缺失 → 本轮补 M-ORD-07 wfs_low_price_surcharge_amount |
| 22 | wfsDeliveryUnitPrice | WFS配送单价 | 否 | — | 缺失 → 不纳入（模型无 wfs_fee_unit_amount 列） |
| 23 | commission | 佣金 | 否 | — | 缺失 → 本轮补 M-ORD-08 commission_fee_amount |
| 24 | purchaseCost | 采购总成本 | 否 | — | 缺失 → 本轮补 M-ORD-09 purchase_cost_total_usd |
| 25 | purchaseUnitPriceCny | 采购单价 | 否 | — | 缺失 → 不纳入（模型无 unit 列） |
| 26 | firstLegCost | 头程总成本 | 否 | — | 缺失 → 本轮补 M-ORD-10 first_leg_cost_total_usd |
| 27 | firstLegUnitPriceCny | 头程单价 | 否 | — | 缺失 → 不纳入（模型无 unit 列） |
| 28 | storageFee | 总仓储费 | 否 | — | 缺失 → 本轮补 M-ORD-11 storage_fee_total_amount |
| 29 | storageUnitPrice | 仓储单价 | 否 | — | 缺失 → 不纳入（模型无 unit 列） |
| 30 | wfsAvailableInventory | WFS可售库存 | 否 | — | 缺失 → 不纳入（模型无 wfs_available_quantity 列） |
| 31 | totalCost | 总成本 | 否 | — | 缺失 → 本轮补 M-ORD-12 total_cost_amount（派生） |
| 32 | orderProfit | 订单利润 | 是 | gross_profit_amount（日毛利） | 已覆盖（页面 orderProfit → orderProfitApi.ts:310） |
| 33 | averageProfitPerOrder | 平均利润/单 | 否 | — | 缺失 → 本轮补 M-ORD-13 average_profit_per_order（派生） |
| 34 | profitMargin | 利润率 | 否 | — | 缺失 → 本轮补 M-ORD-14 gross_margin |
| 35 | roi | ROI | 否 | — | 缺失 → 本轮补 M-ORD-15 roi |
| 36 | costStatus | 成本状态 | 否 | — | 缺失 → 本轮补 M-ORD-16 cost_status（枚举） |
| 37 | actions | 操作 | — | — | 非数据列，不判 |


> 既有 DATA 无主表同名列（保留）：`store_count`（店铺数）、`item_count`（商品数）——不在 `orderProfitColumnFields`。

### 2.6 `warehouse_wfs_fee_alert` — WFS费用异常（23 列）

列目录：`frontend/src/pages/warehouse/wfsFeeAlertTypes.ts:125-149`（`wfsFeeAlertColumnFields`）。`DATA`：`studio_sources.py:87-92`（4 个：`status/lingxing_rows/report_rows/row_gap`，取自 `mart_walmart_wfs_fee_checks`，QUERIES 148-153）。**关键发现：这 4 个字段都是「费用核对表」的字段（`核对状态` 等），在本页的 `wfsFeeAlertColumnFields` 里没有同名同义列；本页 `status` 列是「Case状态」（`WfsFeeAlertCaseStatus`，wfsFeeAlertTypes.ts:3/34），`DATA` 的 `status` 是「核对状态」（studio_sources.py:88）→ 同名不同义，不能算覆盖。本页列目录 22 个数据列对 `DATA` 的直接覆盖为 0。** 要支持本页须另接 `ops_wfs_fee_anomaly_cases` 等 WFS 案件表并过数据源决策（§6）。本轮不新增 WFS 字段。


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | image | 图片 | 否 | — | 缺失 → 不纳入（文本） |
| 2 | productIdName | 商品ID/品名 | 否 | — | 缺失 → 不纳入（文本） |
| 3 | skuMsku | SKU/MSKU | 否 | — | 缺失 → 不纳入（文本） |
| 4 | store | 店铺 | 否 | — | 缺失 → 不纳入（文本；scope=store） |
| 5 | owner | 负责人 | 否 | — | 缺失 → 不纳入（文本） |
| 6 | orders | 受影响销量 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源，本轮不做） |
| 7 | productUnitWfsFee | 基础WFS费用 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 8 | unitStandard | 单件应收费用 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 9 | unitCharged | 单价实收费用 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 10 | chargedFee | 估算实收费用 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 11 | standardFee | 估算应收费用 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 12 | overFee | 预计追回 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 13 | unitOverFee | 单件多收 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 14 | latestSettlementDate | 最新结算 | 否 | — | 缺失 → 不纳入（日期；需 WFS 案件数据源） |
| 15 | reason | 异常原因 | 否 | — | 缺失 → 不纳入（文本） |
| 16 | level | 优先级 | 否 | — | 缺失 → 不纳入（枚举；需 WFS 案件数据源） |
| 17 | status | Case状态 | 否 | — | 缺失 → 不纳入（与 DATA 的 核对状态 同名不同义；需 WFS 案件数据源） |
| 18 | caseNo | Case编号 | 否 | — | 缺失 → 不纳入（文本） |
| 19 | caseOpenedAt | 立案时间 | 否 | — | 缺失 → 不纳入（日期） |
| 20 | nextFollowAt | 下次跟进 | 否 | — | 缺失 → 不纳入（日期） |
| 21 | recoveredAmount | 已追回金额 | 否 | — | 缺失 → 不纳入（需 WFS 案件数据源） |
| 22 | latestFollow | 最新跟进 | 否 | — | 缺失 → 不纳入（文本） |
| 23 | actions | 操作 | — | — | 非数据列，不判 |


> **现存 DATA 4 字段与本页列的关系**：`lingxing_rows`（领星行数）、`report_rows`（报表行数）、`row_gap`（行数差绝对值）来自 `mart_walmart_wfs_fee_checks`（财务 WFS 费用核对表，见 `docs/api/finance-wfs-fees.md:23`），本页 `wfsFeeAlertColumnFields` 无这几列；`status` 的 label「核对状态」 (studio_sources.py:88, choices diff/lx_only/report_only/ok) 不是本页的 Case状态。**这是 `docs/data-sources/decisions/notification-studio.md:6`「WFS费用异常 mart_walmart_wfs_fee_checks 使用核对状态与行数」与实际页面列不符的问题** → 列入文档更新/待负责人决策（§4 R-12、§6 D-01），本轮不动 WFS 页面字段。

### 2.7 `products_product_management` — 产品管理

**2.7.1 `productColumnFields`（列设置目录，14 列，`productManagementTypes.ts:152-167`）**

`DATA`：`studio_sources.py:93-107`（7 个）；映射见 `productManagementApi.ts:240-313`。


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | image | 图片 | 否 | — | 缺失 → 不纳入（文本） |
| 2 | sku | SKU | 否 | — | 缺失 → 不纳入（文本；scope=sku） |
| 3 | productName | 产品名称 | 否 | — | 缺失 → 不纳入（文本） |
| 4 | ownerName | 负责人 | 否 | — | 缺失 → 不纳入（文本） |
| 5 | developerName | 开发人 | 否 | — | 缺失 → 不纳入（文本） |
| 6 | developmentDate | 开发日期 | 否 | — | 缺失 → 不纳入（日期） |
| 7 | category | 类目 | 否 | — | 缺失 → 不纳入（文本） |
| 8 | purchasePrice | 产品采购价 | 否 | — | 缺失 → 不纳入（需非 pricing 表来源列 purchase_cost_cny，本轮不做） |
| 9 | firstLegFreight | 头程运费 | 否 | — | 缺失 → 本轮补 M-PRD-01 first_leg_fee_cny |
| 10 | purchaseLeadTime | 采购交期 | 否 | — | 缺失 → 不纳入（无 pricing 列；需其它表） |
| 11 | sourceTags | 标签 | 否 | — | 缺失 → 不纳入（文本数组） |
| 12 | wfsFee | WFS费用 | 是 | wfs_fulfillment_fee_usd（WFS履约费） | 已覆盖（productManagementApi.ts:283） |
| 13 | clearancePrice | 清仓售价 | 是 | clearance_price_usd（清仓价） | 已覆盖（productManagementApi.ts:286） |
| 14 | storageFee | 每日仓储费 | 否 | — | 缺失 → 本轮补 M-PRD-02 daily_storage_fee_per_unit_usd（productManagementApi.ts:282） |


**2.7.2 `ProductManagementTable.allColumns` 隐藏列（8 个，不进 `productColumnFields`/列设置，但表格可见）**

| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| H-1 | tags | 标签 | 否 | — | 缺失 → 不纳入（文本） |
| H-2 | productGrade | 产品等级 | 否 | — | 缺失 → 本轮补 M-PRD-03 product_grade（枚举，A/B/C/exception → A级/B级/C级/异常，productManagementApi.ts:178-183） |
| H-3 | suggestedPrice | 建议售价 | 是 | suggested_price_usd | 已覆盖（DATA 有该键，只是非 `productColumnFields` 列） |
| H-4 | minimumPrice | 最低售价 | 是 | minimum_price_usd | 已覆盖 |
| H-5 | wfsDeliveryFee | WFS履约费 | 是 | wfs_fulfillment_fee_usd | 已覆盖 |
| H-6 | linkedPlatformSkuCount | 关联平台SKU数 | 否 | — | 缺失 → 不纳入（需计算聚合） |
| H-7 | dataCompleteness | 数据完整度 | 否 | — | 缺失 → 不纳入 |
| H-8 | updatedAt | 更新时间 | 否 | — | 缺失 → 不纳入（日期） |

> 既有 DATA 不含 `productColumnFields` 列的还有 `calculation_status`（测算状态）、`suggested_price_usd`、`minimum_price_usd`、`wfs_fulfillment_fee_usd`、`estimated_storage_fee_usd`（预计仓储费）、`clearance_price_usd`、`package_volume_cuft`（包装体积）——不是本页 14 个列设置目录里的列（或在 H 组），保留原样；其中 `estimated_storage_fee_usd` 不是「每日仓储费」（后者是 `daily_storage_fee_per_unit_usd`，见 API 222-237/282），不要混用。

### 2.8 `warehouse_inventory_alert` — 库存预警（无自有页面组件）

- 该 key 在 `navigation.ts:191` 有菜单，但 routes 的 `renderPage` 分支（`frontend/src/router/routes.tsx:183-257`）没有它 → 落 `:256-257` 的 `ComingSoonPage`；`docs/design/notification-metrics-registry.md:44` 也记载 4 个库存页当前都是占位。**它没有自己的列表列目录**。
- 按 `docs/data-sources/decisions/notification-studio.md:10`「库存预警使用 Listing 同粒度当前快照」及 `studio_sources.py:162-165`（`DATA[INVENTORY] = DATA[LISTING].copy(); QUERIES[INVENTORY] = QUERIES[LISTING]`），其「页面列表列」口径**完全同 §2.3 的 `listingColumnFields` 36 列**（同列 key、同列标题）。
- 差异只在 DATA 快照时点：`DATA[LISTING].update(average_rating=..., review_count=...)` 在 copy 之后（166-168），所以 INVENTORY 现为 6 个（缺 average_rating/review_count）。**同源口径下 INVENTORY 的覆盖矩阵 = §2.3 的 36 行，但 `rating`、`reviewCount` 两行由「是」变为「否 → 本轮补 M-INV-09/M-INV-10」；其余同 §2.3（`wfsAvailableInventory/ inboundInventory/ sales90Days` 3 个是；8 个 M-LST 候选同样适用=本轮补；其余不纳入）。**


| # | 列 key | 列标题 | 当前是否可选 | 对应当前 DATA 字段 | 缺失 / 处置 |
|---|---|---|---|---|---|
| 1 | image | 图片 | 否 | — | 缺失 → 不纳入（文本） |
| 2 | productIdName | 商品ID/品名 | 否 | — | 缺失 → 不纳入（文本） |
| 3 | skuMsku | SKU/MSKU | 否 | — | 缺失 → 不纳入（文本） |
| 4 | storeOwner | 店铺/负责人 | 否 | — | 缺失 → 不纳入（文本） |
| 5 | title | 标题 | 否 | — | 缺失 → 不纳入（文本） |
| 6 | imageCount | 图片数量 | 否 | — | 缺失 → 不纳入（需 monitor 投影，本轮不做） |
| 7 | wooListingLinks | 独立站 | 否 | — | 缺失 → 不纳入（文本） |
| 8 | listPrice | 划线价 | 否 | — | 缺失 → 本轮补 M-LST-01 strike_price_amount（同 §2.3） |
| 9 | hasStrikethrough | 有无划线价 | 否 | — | 缺失 → 不纳入（需 monitor 投影） |
| 10 | salePrice | 在售价 | 否 | — | 缺失 → 本轮补 M-LST-02 sale_price_amount（同 §2.3） |
| 11 | category | 类目 | 否 | — | 缺失 → 不纳入（文本） |
| 12 | wfsAvailableInventory | WFS可售库存 | 是 | wfs_available_quantity | 已覆盖（copy 包含） |
| 13 | inboundInventory | 在途库存 | 是 | inbound_quantity | 已覆盖（copy 包含） |
| 14 | listedAt | 上架时间 | 否 | — | 缺失 → 不纳入（日期） |
| 15 | sales90Days | 近30天销量 | 是 | sales_30d | 已覆盖（copy 包含） |
| 16 | adSpend30Days | 近30天广告费 | 否 | — | 缺失 → 本轮补 M-LST-03 ad_spend_30d_amount（同 §2.3） |
| 17 | lifecycle | 生命周期 | 否 | — | 缺失 → 本轮补 M-LST-04 lifecycle_status（同 §2.3） |
| 18 | productGrade | listing等级 | 否 | — | 缺失 → 本轮补 M-LST-05 product_grade（同 §2.3） |
| 19 | listingStatus | Listing状态 | 否 | — | 缺失 → 不纳入（派生） |
| 20 | adEnabled | 广告状态 | 否 | — | 缺失 → 不纳入（需 monitor 投影） |
| 21 | buyBoxStatus | 购物车状态 | 否 | — | 缺失 → 本轮补 M-LST-06 buybox_status（同 §2.3） |
| 22 | brand | 品牌 | 否 | — | 缺失 → 不纳入（文本） |
| 23 | walmartSeller | Walmart卖家 | 否 | — | 缺失 → 不纳入（文本） |
| 24 | sellerOfferCount | 卖家数量 | 否 | — | 缺失 → 不纳入（需 monitor） |
| 25 | sellerNames | 卖家列表 | 否 | — | 缺失 → 不纳入（文本） |
| 26 | resold | 是否被跟卖 | 否 | — | 缺失 → 本轮补 M-LST-07 is_hijacked（同 §2.3） |
| 27 | checkedAt | 监控日期 | 否 | — | 缺失 → 不纳入（日期） |
| 28 | rating | 评分 | 否 | — | 缺失 → 本轮补 M-INV-09 average_rating（Listing 已有、copy 丢失；同源对称） |
| 29 | reviewCount | 评论数 | 否 | — | 缺失 → 本轮补 M-INV-10 review_count（Listing 已有、copy 丢失；同源对称） |
| 30 | keyFeatures | 五点描述 | 否 | — | 缺失 → 不纳入（数组文本） |
| 31 | tags | 标签 | 否 | — | 缺失 → 不纳入（文本） |
| 32 | productTags | 产品标签 | 否 | — | 缺失 → 不纳入（文本） |
| 33 | fulfillmentMethod | 发货方式 | 否 | — | 缺失 → 本轮补 M-LST-08 fulfillment_type_name（同 §2.3） |
| 34 | gtin | GTIN | 否 | — | 缺失 → 不纳入（文本） |
| 35 | gptAnalysis | GPT分析 | 否 | — | 缺失 → 不纳入（文本） |
| 36 | archiveReason | 归档原因 | 否 | — | 缺失 → 不纳入（文本；需 archive join） |


### 2.9 逐页覆盖统计（按上表口径，计数不含「操作」列）

| 页面 key | 列目录列数 | 当前可直接选（是） | 部分 | 缺失（列） | 其中本轮补（M） | 本轮后可选数 |
|---|---:|---:|---:|---:|---:|---:|
| pmc_purchase_board | 19 | 3 | 1 | 15 | 7 | 15 |
| data_center_task_center（运行记录） | 8 | 1（elapsed） | 1（status） | 6 | 1 | 9 |
| products_listing_management | 36 | 5 | 0 | 31 | 8 | 16 |
| sales_daily_sales | 38 | 5 | 0 | 33 | 23 | 30 |
| sales_order_profit | 36 | 6 | 0 | 30 | 16 | 24 |
| warehouse_wfs_fee_alert | 22 | 0 | 0 | 22 | 0 | 4（不变） |
| products_product_management | 14 | 2 | 0 | 12 | 3 | 10 |
| warehouse_inventory_alert（同 Listing 口径） | 36 | 3 | 0 | 33 | 10 | 16 |
| **合计** | **209** | **25** | **2** | **182** | **68** | **124** |

> 说明：`data_center_task_center` 主表（SyncTaskTable 的 8 个数据列）未计入上表（其行粒度不是 run，见 §2.2.2）。`products_product_management` 的隐藏列未计入（另见 §2.7.2）。上表「本轮后可选数」= 原 DATA 数 + 本轮新增数（PMC 8+7=15、TASK 8+1=9、LISTING 8+8=16、DAILY 7+23=30、ORDER 8+16=24、WFS 4+0=4、PRODUCT 7+3=10、INVENTORY 6+10=16）；合计原 56 + 68 = 124。列数合计 209 = 19+8+36+38+36+22+14+36（按本表口径含运行记录不含主表、不含隐藏）。

---

## 3. 缺失字段逐项台账（建议键 / 标签 / 类型 / 来源列 / 单位 / 示例 / 初值 / 运算符 / 是否纳入 / 理由）

### 3.1 本轮纳入（`本轮=是`）的 68 个新增字段（t3 可直接照抄的字段目录）

格式说明：`示例` 是 `Parameter.sample`、`初值` 是 `Parameter.initial`、`建议运算符` 是新建条件的默认 `Parameter.op`（数值 5 则：大于/大于等于/等于/小于/小于等于；枚举 2 则：属于/不属于；由现有 UI `NotificationStudio.tsx:1361-1376` 的 options 决定，`Parameter.op` 只是初始默认）。**示例/初值只是 UI 合成演示值（不是业务阈值承诺）**，与现有 `num(label,unit,sample,threshold,op)` 的用法一致。所有「来源列」都是**现 `QUERIES` 未 SELECT、需加入 SELECT**；`（派生）` 行的来源是同一行的既有列/表达式，不需新表。新增键一律**追加在该页 DATA dict 现有 key 之后**（§1.5、R-04）；新 label 已与同页现有 label 去重（R-03）。 **是否纳入本轮**：本节 §3.1.1–§3.1.8 列出的 68 条全部为「是」，理由见每行最后一列「纳入理由」；§3.2 的反向清单全部为「否」。

#### 3.1.1 pmc_purchase_board（7）


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列（现 QUERIES 未 SELECT → 需新增） | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-PMC-01 | pmc_purchase_board | purchaseCycleDays / 采购交期 | purchase_cycle_days | 采购交期 | 数值 | dws_purchase_board.purchase_cycle_days（新增 SELECT；gate3_models.py:289） | 天 | 7 | 7 | 大于 | 页面列 purchaseCycleDays 直接来自该列（purchaseBoardApi.ts:343/362）；同表同粒度 int，可直接数值比较 |
| M-PMC-02 | pmc_purchase_board | skuCycle / 实际采购交期 | sku_cycle_days | 实际采购交期 | 数值 | dws_purchase_board.sku_cycle_days（新增 SELECT；gate3_models.py:291） | 天 | 7 | 7 | 大于 | 页面 skuCycle.valueDays（PurchaseBoardCells.tsx:76-93）；同表同粒度 decimal |
| M-PMC-03 | pmc_purchase_board | skuCycle / 实际采购交期（子标签） | sku_cycle_unstable | 实际采购交期不稳定 | 枚举 | dws_purchase_board.sku_cycle_unstable（新增 SELECT；gate3_models.py:294，bool） | — | 是 | 0 | 属于 | 页面 skuCycle.unstable 的「不稳定」Tag（PurchaseBoardCells.tsx:90）；bool 用 choices true=是,false=否（同 wfs_not_ready 写法 studio_sources.py:38） |
| M-PMC-04 | pmc_purchase_board | approvalCycleDays / 审批周期 | approval_cycle_days | 审批周期 | 数值 | dws_purchase_board.approval_cycle_days（新增 SELECT；gate3_models.py:290） | 天 | 3 | 3 | 大于 | 页面列 approvalCycleDays（PurchaseBoardTable.tsx:197-203）直接读该 int 列（null → MISSING_FACTS） |
| M-PMC-05 | pmc_purchase_board | amountAllocated / 金额 | amount_allocated | 金额 | 数值 | dws_purchase_board.amount_allocated（新增 SELECT；gate3_models.py:297） | USD | 120 | 100 | 大于 | 页面列 amountAllocated（PurchaseBoardTable.tsx:237-244）；同表原值、同币种 currency_code 原表示 |
| M-PMC-06 | pmc_purchase_board | unitPrice / 单价 | unit_price | 单价 | 数值 | dws_purchase_board.unit_price（新增 SELECT；gate3_models.py:296） | USD | 12 | 10 | 大于 | 页面列 unitPrice（PurchaseBoardTable.tsx:215-222）；同表原值 |
| M-PMC-07 | pmc_purchase_board | progress / 收货进度（分子/分母与百分比） | progress_percent | 收货进度 | 派生 | dws_purchase_board.progress_ratio → round(progress_ratio*100) AS progress_percent（新增 SELECT；gate3_models.py:281） | % | 40 | 50 | 小于 | 页面 progressText 用 `progressRatio*100` 显示（purchaseBoardDisplay.tsx:68-71）；同表已有 progress_ratio 列，纯派生不新建表 |


#### 3.1.2 data_center_task_center（1）


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列（现 QUERIES 未 SELECT → 需新增） | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-TASK-01 | data_center_task_center | triggerType / 触发 | trigger_type | 触发 | 枚举 | gov_integration_sync_runs.trigger_type（新增 SELECT；integration_sync/models.py:218；CHECK 值见 :33） | — | 自动 | 0 | 属于 | 页面 logColumns「触发」列来自 triggerType，映射 retry→重试、schedule→自动、其余→手动（integrationSyncTaskApi.ts:142-143）；choices 只放 schedule=自动、retry=重试、manual=手动（其它 raw 值 evaluate→None 不误判） |


#### 3.1.3 products_listing_management（8）


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列（现 QUERIES 未 SELECT → 需新增） | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-LST-01 | products_listing_management | listPrice / 划线价 | strike_price_amount | 划线价 | 数值 | mart_listing_management_current.strike_price_amount（新增 SELECT；data_pages/models.py:905） | USD | 19.99 | 20 | 小于 | 页面 listPrice（listingManagementApi.ts:303）；同表价列，币种 strike_price_currency_code 原表 |
| M-LST-02 | products_listing_management | salePrice / 在售价 | sale_price_amount | 在售价 | 数值 | mart_listing_management_current.sale_price_amount（新增 SELECT；models.py:907） | USD | 16.99 | 15 | 小于 | 页面 salePrice（listingManagementApi.ts:304）；同表价列 |
| M-LST-03 | products_listing_management | adSpend30Days / 近30天广告费 | ad_spend_30d_amount | 近30天广告费 | 数值 | mart_listing_management_current.ad_spend_30d_amount（新增 SELECT；models.py:921） | USD | 25 | 20 | 大于 | 页面 adSpend30Days（listingManagementApi.ts:313）；同表已存列（ad_spend_30d_amount IS NULL OR >=0 CHECK） |
| M-LST-04 | products_listing_management | lifecycle / 生命周期 | lifecycle_status | 生命周期 | 枚举 | mart_listing_management_current.lifecycle_status（新增 SELECT；models.py:910） | — | 稳定期 | 0 | 属于 | 页面 lifecycle（listingManagementApi.ts:306）；枚举值取 listingLifecycleOptions 9 档（listingManagementData.ts:120-130） |
| M-LST-05 | products_listing_management | productGrade / listing等级 | product_grade | listing等级 | 枚举 | mart_listing_management_current.product_grade（新增 SELECT；models.py:896） | — | A级 | 0 | 属于 | 页面 productGrade（listingManagementApi.ts:344）；值 A/B/C/exception→A级/B级/C级/异常（productManagementApi.ts:178-183） |
| M-LST-06 | products_listing_management | buyBoxStatus / 购物车状态 | buybox_status | 购物车状态 | 枚举 | mart_listing_management_current.buybox_status（新增 SELECT；models.py:923） | — | 购物车丢失 | 0 | 属于 | 页面 buyBoxStatus=normalizeBuyBoxStatus(buybox_status)（listingManagementApi.ts:323）；choices 按 listingManagementApi.ts:264-288 的归一化表，原值大小写不敏感 |
| M-LST-07 | products_listing_management | resold / 是否被跟卖 | is_hijacked | 是否被跟卖 | 枚举 | mart_listing_management_current.is_hijacked（新增 SELECT；models.py:925，bool） | — | 是 | 0 | 属于 | 页面 resold ← is_hijacked（listingManagementApi.ts:325）；bool 用 choices true=是,false=否；NULL→MISSING_FACTS |
| M-LST-08 | products_listing_management | fulfillmentMethod / 发货方式 | fulfillment_type_name | 发货方式 | 枚举 | mart_listing_management_current.fulfillment_type_name（新增 SELECT；models.py:912；回退 fulfillment_type :911） | — | WFS | 0 | 属于 | 页面 fulfillmentMethod = fulfillment_type_name \|\| fulfillment_type（listingManagementApi.ts:307） |


#### 3.1.4 sales_daily_sales（23）


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列（现 QUERIES 未 SELECT → 需新增） | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-DAY-01 | sales_daily_sales | averagePrice / 平均售价 | average_price | 平均售价 | 派生 | mart_daily_sales_item_day.sales_amount / nullif(sales_qty,0)（同表列，SQL 派生；dailySalesApi.ts:223） | USD | 25 | 20 | 小于 | 页面 averagePrice（dailySalesApi.ts:223）为 sales_amount/sales_qty；同表两列已在 QUERIES，可 SQL 派生 |
| M-DAY-02 | sales_daily_sales | sampleQuantity / 送样量 | sample_qty | 送样量 | 数值 | mart_daily_sales_item_day.sample_qty（新增 SELECT；models.py:697） | 件 | 12 | 10 | 大于 | 页面 sampleQuantity（dailySalesApi.ts:217）；同表 int/Decimal |
| M-DAY-03 | sales_daily_sales | sampleExcludedAmount / 送样金额 | sample_amount | 送样金额 | 数值 | mart_daily_sales_item_day.sample_amount（新增 SELECT；models.py:699） | USD | 120 | 100 | 大于 | 页面 sampleExcludedAmount（dailySalesApi.ts:224）；同表 nullable |
| M-DAY-04 | sales_daily_sales | refundLossAmount / 退款金额 | refund_amount | 退款金额 | 数值 | mart_daily_sales_item_day.refund_amount（新增 SELECT；models.py:702） | USD | 24 | 20 | 大于 | 页面 refundLossAmount（dailySalesApi.ts:227）；同表 |
| M-DAY-05 | sales_daily_sales | returnRate30Days / 退货率30天 | return_rate_30d | 退货率30天 | 数值 | mart_daily_sales_item_day.return_rate_30d（新增 SELECT；models.py:704）→ round(x*100,2) AS return_rate_30d | % | 25 | 20 | 大于 | 页面=return_rate_30d*100（dailySalesApi.ts:228）；须换算成百分数口径；0–1 原值 |
| M-DAY-06 | sales_daily_sales | adSpend / 广告费 | ad_spend_amount | 广告费 | 数值 | mart_daily_sales_item_day.ad_spend_amount（新增 SELECT；models.py:705） | USD | 25 | 20 | 大于 | 页面 adSpend（dailySalesApi.ts:229）；同表 |
| M-DAY-07 | sales_daily_sales | semAdSpend / SEM费用 | sem_ad_spend_amount | SEM费用 | 数值 | mart_daily_sales_item_day.sem_ad_spend_amount（新增 SELECT；models.py:706） | USD | 25 | 20 | 大于 | 页面 semAdSpend（dailySalesApi.ts:230）；同表 |
| M-DAY-08 | sales_daily_sales | totalAdSpend / 总广告费 | total_ad_spend_amount | 总广告费 | 派生 | ad_spend_amount + sem_ad_spend_amount AS total_ad_spend_amount（同表列派生；dailySalesApi.ts:231） | USD | 50 | 40 | 大于 | 页面 totalAdSpend（dailySalesApi.ts:231）；无存储列，但=两已存列之和（service.py:366 相同算式） |
| M-DAY-09 | sales_daily_sales | adRatio / 广告占比 | ad_ratio | 广告占比 | 数值 | mart_daily_sales_item_day.ad_ratio（新增 SELECT；models.py:710）→ round(x*100,2) AS ad_ratio | % | 10 | 5 | 大于 | 页面 adRatio=ad_ratio*100（dailySalesApi.ts:232）；同表 |
| M-DAY-10 | sales_daily_sales | wfsDeliveryFee / WFS总配送费 | wfs_fee_total_amount | WFS总配送费 | 数值 | mart_daily_sales_item_day.wfs_fee_total_amount（新增 SELECT；models.py:713） | USD | 12 | 10 | 大于 | 页面 wfsDeliveryFee（dailySalesApi.ts:233）；同表 |
| M-DAY-11 | sales_daily_sales | wfsLowPriceSurcharge / 低价配送附加费 | wfs_low_price_surcharge_amount | 低价配送附加费 | 数值 | mart_daily_sales_item_day.wfs_low_price_surcharge_amount（新增 SELECT；models.py:714） | USD | 3 | 2 | 大于 | 页面 wfsLowPriceSurcharge（dailySalesApi.ts:234）；同表 |
| M-DAY-12 | sales_daily_sales | wfsDeliveryUnitPrice / WFS配送单价 | wfs_fee_unit_amount | WFS配送单价 | 数值 | mart_daily_sales_item_day.wfs_fee_unit_amount（新增 SELECT；models.py:712） | USD | 1.5 | 1 | 大于 | 页面 wfsDeliveryUnitPrice（dailySalesApi.ts:235）；同表 |
| M-DAY-13 | sales_daily_sales | commission / 佣金 | commission_fee_amount | 佣金 | 数值 | mart_daily_sales_item_day.commission_fee_amount（新增 SELECT；models.py:747） | USD | 12 | 10 | 大于 | 页面 commission（dailySalesApi.ts:241）；同表 |
| M-DAY-14 | sales_daily_sales | purchaseCost / 采购总成本 | purchase_cost_total_usd | 采购总成本 | 数值 | mart_daily_sales_item_day.purchase_cost_total_usd（新增 SELECT；models.py:725） | USD | 100 | 80 | 大于 | 页面 purchaseCost（dailySalesApi.ts:242）；同表 |
| M-DAY-15 | sales_daily_sales | purchaseUnitPriceCny / 采购单价 | purchase_cost_unit_cny | 采购单价 | 数值 | mart_daily_sales_item_day.purchase_cost_unit_cny（新增 SELECT；models.py:724） | CNY | 20 | 15 | 大于 | 页面 purchaseUnitPriceCny（dailySalesApi.ts:243）；同表 |
| M-DAY-16 | sales_daily_sales | firstLegCost / 头程总成本 | first_leg_cost_total_usd | 头程总成本 | 数值 | mart_daily_sales_item_day.first_leg_cost_total_usd（新增 SELECT；models.py:730） | USD | 50 | 40 | 大于 | 页面 firstLegCost（dailySalesApi.ts:244）；同表 |
| M-DAY-17 | sales_daily_sales | firstLegUnitPriceCny / 头程单价 | first_leg_cost_unit_cny | 头程单价 | 数值 | mart_daily_sales_item_day.first_leg_cost_unit_cny（新增 SELECT；models.py:729） | CNY | 5 | 4 | 大于 | 页面 firstLegUnitPriceCny（dailySalesApi.ts:245）；同表 |
| M-DAY-18 | sales_daily_sales | storageFee / 总仓储费 | storage_fee_total_amount | 总仓储费 | 数值 | mart_daily_sales_item_day.storage_fee_total_amount（新增 SELECT；models.py:735） | USD | 10 | 8 | 大于 | 页面 storageFee（dailySalesApi.ts:246）；同表 |
| M-DAY-19 | sales_daily_sales | storageUnitPrice / 仓储单价 | storage_fee_unit_amount | 仓储单价 | 数值 | mart_daily_sales_item_day.storage_fee_unit_amount（新增 SELECT；models.py:734） | USD | 0.5 | 0.4 | 大于 | 页面 storageUnitPrice（dailySalesApi.ts:247）；同表 |
| M-DAY-20 | sales_daily_sales | orderProfit / 订单利润 | gross_profit_amount | 订单利润 | 数值 | mart_daily_sales_item_day.gross_profit_amount（新增 SELECT；models.py:750） | USD | 20 | 10 | 小于 | 页面 orderProfit（dailySalesApi.ts:250）；同表 |
| M-DAY-21 | sales_daily_sales | profitMargin / 利润率 | gross_margin | 利润率 | 数值 | mart_daily_sales_item_day.gross_margin（新增 SELECT；models.py:752）→ round(x*100,2) | % | 15 | 10 | 小于 | 页面 profitMargin（dailySalesApi.ts:251）=gross_margin*100；同表 |
| M-DAY-22 | sales_daily_sales | roi / ROI | roi | ROI | 数值 | mart_daily_sales_item_day.roi（新增 SELECT；models.py:753）→ round(x*100,2) | % | 50 | 30 | 小于 | 页面 roi（dailySalesApi.ts:252）=roi*100；同表 |
| M-DAY-23 | sales_daily_sales | costStatus / 成本状态 | cost_status | 成本状态 | 枚举 | mart_daily_sales_item_day.cost_status（新增 SELECT；models.py:754；CHECK :658） | — | 待补齐 | 0 | 属于 | 页面 costStatus（dailySalesApi.ts:260）映射 complete→已完成/partial→部分缺失/missing→待补齐（dailySalesApi.ts:179-187）；choices 用三显示值 |

#### 3.1.5 sales_order_profit（16）


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列（现 QUERIES 未 SELECT → 需新增） | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-ORD-01 | sales_order_profit | averagePrice / 平均售价 | average_price | 平均售价 | 派生 | sales_amount / nullif(sales_qty,0)（同表列派生；orderProfitApi.ts:278） | USD | 25 | 20 | 小于 | 页面 averagePrice（orderProfitApi.ts:278）；同表 sales_amount,sales_qty |
| M-ORD-02 | sales_order_profit | adSpend / 广告费 | ad_spend_amount | 广告费 | 数值 | mart_order_profit_sku_day.ad_spend_amount（新增 SELECT；models.py:813） | USD | 25 | 20 | 大于 | 页面 adSpend（orderProfitApi.ts:288）；同表 |
| M-ORD-03 | sales_order_profit | semAdSpend / SEM费用 | sem_ad_spend_amount | SEM费用 | 数值 | mart_order_profit_sku_day.sem_ad_spend_amount（新增 SELECT；models.py:814） | USD | 25 | 20 | 大于 | 页面 semAdSpend（orderProfitApi.ts:289）；同表 |
| M-ORD-04 | sales_order_profit | totalAdSpend / 总广告费 | total_ad_spend_amount | 总广告费 | 派生 | ad_spend_amount + sem_ad_spend_amount（同表派生；orderProfitApi.ts:290、service.py:505） | USD | 50 | 40 | 大于 | 页面 totalAdSpend；两列之和，service 同算式（service.py:505） |
| M-ORD-05 | sales_order_profit | adRatio / 广告占比 | ad_ratio | 广告占比 | 派生 | round(total_ad_spend_amount / nullif(sales_amount,0) * 100, 2)（同表派生；orderProfitApi.ts:291） | % | 10 | 5 | 大于 | 页面 adRatio=ad_ratio*100；模型无 ad_ratio 存储列（data_pages/models.py:800-831），按 service.py:505 同式派生 |
| M-ORD-06 | sales_order_profit | wfsDeliveryFee / WFS总配送费 | wfs_fee_total_amount | WFS总配送费 | 数值 | mart_order_profit_sku_day.wfs_fee_total_amount（新增 SELECT；models.py:818） | USD | 12 | 10 | 大于 | 页面 wfsDeliveryFee（orderProfitApi.ts:293）；同表 |
| M-ORD-07 | sales_order_profit | wfsLowPriceSurcharge / 低价配送附加费 | wfs_low_price_surcharge_amount | 低价配送附加费 | 数值 | mart_order_profit_sku_day.wfs_low_price_surcharge_amount（新增 SELECT；models.py:819） | USD | 3 | 2 | 大于 | 页面 wfsLowPriceSurcharge（orderProfitApi.ts:294）；同表 |
| M-ORD-08 | sales_order_profit | commission / 佣金 | commission_fee_amount | 佣金 | 数值 | mart_order_profit_sku_day.commission_fee_amount（新增 SELECT；models.py:817） | USD | 12 | 10 | 大于 | 页面 commission（orderProfitApi.ts:297）；同表 |
| M-ORD-09 | sales_order_profit | purchaseCost / 采购总成本 | purchase_cost_total_usd | 采购总成本 | 数值 | mart_order_profit_sku_day.purchase_cost_total_usd（新增 SELECT；models.py:822） | USD | 100 | 80 | 大于 | 页面 purchaseCost（orderProfitApi.ts:299）；同表 |
| M-ORD-10 | sales_order_profit | firstLegCost / 头程总成本 | first_leg_cost_total_usd | 头程总成本 | 数值 | mart_order_profit_sku_day.first_leg_cost_total_usd（新增 SELECT；models.py:823） | USD | 50 | 40 | 大于 | 页面 firstLegCost（orderProfitApi.ts:302）；同表 |
| M-ORD-11 | sales_order_profit | storageFee / 总仓储费 | storage_fee_total_amount | 总仓储费 | 数值 | mart_order_profit_sku_day.storage_fee_total_amount（新增 SELECT；models.py:824） | USD | 10 | 8 | 大于 | 页面 storageFee（orderProfitApi.ts:305）；同表 |
| M-ORD-12 | sales_order_profit | totalCost / 总成本 | total_cost_amount | 总成本 | 派生 | sales_amount - gross_profit_amount（service.py:405-409 的同式；同表列） | USD | 80 | 100 | 大于 | 页面 totalCost（orderProfitApi.ts:309）；service 由该两列计算 total_cost_amount（:405-409） |
| M-ORD-13 | sales_order_profit | averageProfitPerOrder / 平均利润/单 | average_profit_per_order | 平均利润/单 | 派生 | gross_profit_amount / nullif(order_count,0)（service.py:410-416 的同式；同表列） | USD | 6.8 | 5 | 大于 | 页面 averageProfitPerOrder（orderProfitApi.ts:311）；service 同式 :410-416 |
| M-ORD-14 | sales_order_profit | profitMargin / 利润率 | gross_margin | 利润率 | 数值 | mart_order_profit_sku_day.gross_margin（新增 SELECT；models.py:827）→ round(x*100,2) | % | 15 | 10 | 小于 | 页面 profitMargin（orderProfitApi.ts:312）=gross_margin*100；同表 |
| M-ORD-15 | sales_order_profit | roi / ROI | roi | ROI | 数值 | mart_order_profit_sku_day.roi（新增 SELECT；models.py:828） | % | 50 | 30 | 小于 | 页面 roi（orderProfitApi.ts:313）；同表；页面原值（该接口未×100），按原值 |
| M-ORD-16 | sales_order_profit | costStatus / 成本状态 | cost_status | 成本状态 | 枚举 | mart_order_profit_sku_day.cost_status（新增 SELECT；models.py:829） | — | 待补齐 | 0 | 属于 | 页面 costStatus（orderProfitApi.ts:314）costStatusLabel: complete→已完成/partial→部分缺失/missing→待补齐（:191-199） |


#### 3.1.6 warehouse_wfs_fee_alert（0）

本轮无新增字段。原因：本页 22 个数据列全部缺失，但现 `QUERIES` 的 `mart_walmart_wfs_fee_checks` 与本页 `WfsFeeAlertRow` 不是同一数据源/粒度（见 §2.6 与 §6 D-01）；按数据源决策门（`AGENTS.md §11.1`、`docs/delivery/backend-data-source-decision-gate.md`）须先另做数据源决策，不能凭本页列名造字段。现状 4 个 DATA 字段是「费用核对表」的，并非本页列，保留不删；它们与本页的关系列为文档更正项 R-12。

#### 3.1.7 products_product_management（3）


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列（现 QUERIES 未 SELECT → 需新增） | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-PRD-01 | products_product_management | firstLegFreight / 头程运费 | first_leg_fee_cny | 头程运费 | 数值 | dws_product_management_pricing_current.first_leg_fee_cny（新增 SELECT；product_management/models.py:310） | CNY | 12 | 10 | 大于 | 页面 firstLegFreight（productManagementApi.ts:274）；同表同粒度 |
| M-PRD-02 | products_product_management | storageFee / 每日仓储费 | daily_storage_fee_per_unit_usd | 每日仓储费 | 数值 | dws_product_management_pricing_current.daily_storage_fee_per_unit_usd（新增 SELECT；models.py:305） | USD | 0.5 | 0.4 | 大于 | 页面 storageFee ← getDailyStorageFeePerUnitUsd（productManagementApi.ts:282、222-237）；不是 estimated_storage_fee_usd 的别名 |
| M-PRD-03 | products_product_management | productGrade / 产品等级（allColumns 隐藏列） | product_grade | 产品等级 | 枚举 | dws_product_management_pricing_current.product_grade（新增 SELECT；models.py:322） | — | A级 | 0 | 属于 | 页面 allColumns productGrade（ProductManagementTable.tsx:238-245；被 hiddenProductColumnKeys 隐藏）；值 A/B/C/exception（productManagementApi.ts:178-183） |


#### 3.1.8 warehouse_inventory_alert（10：复用 Listing 8 + 对称恢复 2）


**同源复用**：`warehouse_inventory_alert` 的 `DATA` 是 `DATA[LISTING].copy()`、`QUERIES` 同一张表（studio_sources.py:164-165）。下列 8 个 **M-INV-01…08 与 M-LST-01…08 用完全相同的字段键、标签、类型、来源列、单位、示例、初值、运算符、理由**（只是挂在 `DATA[INVENTORY]` 下）：`M-INV-01=strike_price_amount 划线价`、`02=sale_price_amount 在售价`、`03=ad_spend_30d_amount 近30天广告费`、`04=lifecycle_status 生命周期`、`05=product_grade listing等级`、`06=buybox_status 购物车状态`、`07=is_hijacked 是否被跟卖`、`08=fulfillment_type_name 发货方式`。


| 编号 | 页面 | 对应页面列 | 建议字段键 | 中文标签 | 类型 | 数据来源列 | 单位 | 示例 | 初值 | 建议运算符 | 纳入理由 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| M-INV-09 | warehouse_inventory_alert | rating / 评分 | average_rating | 平均评分 | 数值 | mart_listing_management_current.average_rating（现有 QUERIES[LISTING] 已 SELECT，QUERIES[INVENTORY] 同；仅 DATA[INVENTORY] 缺） | 分 | 3 | 4 | 小于 | LISTING 的 DATA 有 average_rating（studio_sources.py:166-168 update），但 copy 在 update 前（:164 vs :167）→ INVENTORY 缺失；把同键补进 DATA[INVENTORY] 即可同源对称（无需改 QUERIES） |
| M-INV-10 | warehouse_inventory_alert | reviewCount / 评论数 | review_count | 评论数 | 数值 | mart_listing_management_current.review_count（现有 QUERIES[LISTING] 已 SELECT，QUERIES[INVENTORY] 同；仅 DATA[INVENTORY] 缺） | 条 | 24 | 20 | 小于 | LISTING 的 DATA 有 review_count（:167），INVENTORY copy 丢失 → 同键补 DATA[INVENTORY] |


**合计**：本轮新增 `DATA` 条目 68 条 = PMC 7 + TASK 1 + LISTING 8 + DAILY 23 + ORDER 16 + PRODUCT 3 + INVENTORY 10（其中 8 条是 M-LST 的同源复用）。`DATA` 总条目 56 → 124。所有新键都在同页原有键之后追加。

### 3.2 不可条件化 / 本轮不纳入的缺失字段逐项原因

**是否纳入本轮：以下各项全部为「否」**。判别规则（适用于本表所有项；每项在 §2 对应页的「缺失 / 处置」列已逐行给出同项）：

- **文本**：`Condition.value` 只有 `FiniteFloat | list[str]`（`studio_sources.py:182`），`evaluate` 的数值分支只接受 `float/int/Decimal`（`:286-291`），其余返回 `None`（`:292-293`）；`OPS` 只有五个数值比较（`:170-176`），**没有字符串比较运算符** → 文本/标识/链接/数组文本列不可条件化。若要做，需另立需求改 Spec 类型/运算符，超出本轮。
- **日期**：同上无日期类型/比较器（`Condition.value` 不能承载 date/time，Decimal(date) 也不成立）→ 本轮不纳入。未来可做「距今天数」派生字段另议。
- **派生 / 复合**：不是单列存储值，或跨列/跨表口径未定，本轮不纳入；只登记（本轮纳入的派生只有 §3.1 明确算式者）。
- **需 monitor / 其它表 join**：当前 `QUERIES` 取 `mart_listing_management_current` 等表不含该列（如 monitor 的 `monitor_*` 列），补=新增 join/新数据源决策，本轮不纳入。
- **需新数据源**：`warehouse_wfs_fee_alert` 全页（§2.6、§6 D-01）——当前 QUERIES 的 `mart_walmart_wfs_fee_checks` 不是本页 WFS 案件数据，须另过数据源决策，本轮不纳入。

**逐项（按页，列 key（列标题）→ 原因；均已在 §2 的矩阵中标注）**

- `pmc_purchase_board`：`purchaseOrderSn`（采购单号）、`draftNo`（草稿号）、`sku`（SKU / 产品）、`store`（店铺）、`itemId`（ItemID 归属）、`gtin`（GTIN）、`owner`（负责人）、`planSn`（计划号）→ 文本（sku/store/owner 可改用监控范围 scope 限定）；`orderDate`（下单日期）、`arrivalDate`（到仓日期）→ 日期。
- `data_center_task_center`（运行记录）：`runAt`（执行时间）→ 日期；`stage`（失败阶段）→ 派生（由 errorSummary 文本判定）；`errorSummary`（错误码）、`requestId`（请求ID）→ 文本。主表：`module`（模块）、`autoSync`（自动同步）、`frequency`（同步频率）、`nextRunAt`（下次同步时间）、`lastRunAt`（最近同步时间）、`todayResult`（今日成功/失败）→ 非 run 行/配置/派生；`taskName`（任务名称）、`lastStatus`（最近状态）→ 仅部分/非同一粒度（详见 §2.2.2）。
- `products_listing_management`：`image`（图片）、`productIdName`（商品ID/品名）、`skuMsku`（SKU/MSKU）、`storeOwner`（店铺/负责人）、`title`（标题）、`wooListingLinks`（独立站）、`category`（类目）、`brand`（品牌）、`walmartSeller`（Walmart卖家）、`sellerNames`（卖家列表）、`keyFeatures`（五点描述）、`tags`（标签）、`productTags`（产品标签）、`gtin`（GTIN）、`gptAnalysis`（GPT分析）、`archiveReason`（归档原因）→ 文本；`listedAt`（上架时间）、`checkedAt`（监控日期）→ 日期；`listingStatus`（Listing状态）→ 派生（normalizeListingStatus 多列）；`imageCount`（图片数量）、`hasStrikethrough`（有无划线价）、`adEnabled`（广告状态）、`sellerOfferCount`（卖家数量）→ 需 monitor 投影；`sellerNames` 同上。
- `sales_daily_sales`：`image`（图片）、`mskuProductId`（商品ID/品名）、`skuProductName`（SKU/MSKU）、`platform`（平台，枚举候选但本轮不做）、`systemOperationLog`（系统运营日志）、`operationLog`（运营日志）→ 文本；`date`（日期）→ 日期；`sevenDaySales`（前7天销量趋势）→ 派生数组。`store`/`owner` → 范围/文本。
- `sales_order_profit`：`image`、`productIdName`、`skuMsku`、`platform`、`store`、`owner` → 文本；`sampleQuantity`（送样量）、`sampleAmount`（送样金额）、`returnRate30Days`（退货率30天）、`wfsDeliveryUnitPrice`（WFS配送单价）、`purchaseUnitPriceCny`（采购单价）、`firstLegUnitPriceCny`（头程单价）、`storageUnitPrice`（仓储单价）、`wfsAvailableInventory`（WFS可售库存）→ 无当前模型来源列（data_pages/models.py:800-831），本轮不纳入；无其它未列项（其余见 §2.5/§3.1）。
- `warehouse_wfs_fee_alert`：除「操作」外全部 22 列 → 本轮不纳入（需新 WFS 案件数据源，§2.6、§6 D-01）。
- `products_product_management`：`image`、`sku`、`productName`、`ownerName`、`developerName`、`category`、`sourceTags` → 文本；`developmentDate` → 日期；`purchasePrice`（产品采购价，需非 pricing 表来源）、`purchaseLeadTime`（采购交期，无 pricing 列）→ 无当前来源；`purchasePrice` 也同；隐藏列 `tags`（文本）、`linkedPlatformSkuCount`（缺计算）、`dataCompleteness`（缺）、`updatedAt`（日期）→ 不纳入（§2.7.2）。
- `warehouse_inventory_alert`：同 §2.3 的非纳入名单（与 Listing 同列目录）；仅其 rating/reviewCount 从「已覆盖」变为本轮补（M-INV-09/10）。

### 3.3 关于类别、示例/初值与运算符的统一说明

- `类型` 的五类判法：`数值` = `Parameter.choices == {}` 且 `evaluate` 走 `OPS`（`studio_sources.py:286-291`）；`枚举` = `Parameter.choices` 非空，`evaluate` 走 `field.choices.get(...)` 的 label 比较（`:281-285`；`validate_config` 强制 `op ∈ {属于,不属于}` 且 value ⊆ choices 显示值 `:259-266`）；`文本`/`日期` = 当前不可条件化（§3.2）；`派生` = 在 QUERIES 的 SELECT 用同表已有列算式得出（无须新表）。
- `建议运算符`：数值字段 UI 自动给「大于/大于等于/等于/小于/小于等于」五则（`NotificationStudio.tsx:1361-1376`），`Parameter.op` 只是新建条件默认值（`condition()` 读 `f.op`，`NotificationStudio.tsx:414-423`）；枚举字段固定「属于/不属于」，choices 传 **显示值**（中文）而非源 raw code（`validate_config:259-266`，`evaluate:281-285` 会 `choices.get(raw)` 成 label 再比较）。§3.1「建议运算符」是推荐默认，不代表只能用它。
- `示例/初值`：均为 `Parameter.sample` / `Parameter.initial`，是 UI「模拟验证」示例与阈值输入框初值，**不是业务审批阈值**（`docs/data-sources/decisions/notification-studio.md:2`：未获批阈值不进入运行值）。建议直接沿用现有 `num(...)` 的保守合成值；上线前由业务确认。
- 所有新键的 `label` 必须同页唯一（`render` 用 `values[f.label]` 为键 `studio_runtime.py:199`；`body` 变量 white list 用 `f.label` 集合 `:245-247`）；§3.1 的标签已避让。


---

## 4. 编号需求清单（R-01 …）与可复现验收示例

### 4.1 编号需求清单（全部为 t3 的「必须」；验收列可逐条复跑）

| 编号 | 需求 | 验收标准（可复现） |
|---|---|---|
| R-01 | 按 §3.1 的 68 条候选（PMC 7、TASK 1、LISTING 8、DAILY 23、ORDER 16、PRODUCT 3、INVENTORY 10）在 `studio_sources.DATA` 加入字段定义；`DATA` 56→124（PMC 15、TASK 9、LISTING 16、DAILY 30、ORDER 24、WFS 4、PRODUCT 10、INVENTORY 16）。不得新增 §3.1 以外的字段。 | `GET /api/business-rules/notification-studio` 的 `data.pages[k]` 键集合 = 原 56 + §3.1 keys；对各页 `len(DATA[k])` 等于上列数；逐条都能 `value in Object.keys(data.pages[k])`；原始 56 个键的 `label/unit/choices/sample/initial/op` 字节不变。 |
| R-02 | 同页同源补 `QUERIES[k]` 的 SELECT：按 §3.1「数据来源列」把列/表达式加进 SELECT（所有新增列都是既有表既有列，**不加表、不加 join**；派生按 §3.1 的算式）。 | 用 §4.2 的 `evaluate` 样例（对应源列造 row）可判 True/False/None；`collect` SQL 执行成功（`studio_runtime.py:312-322`）；`QUERIES[k]` 中包含 §3.1 每个来源列；没有 `SELECT *`；不做字符串拼接。 |
| R-03 | 每个新 `Parameter` 的 `label`（中文）、`unit`、`choices`、`sample`、`initial`、`op` 与 §3.1 一致；枚举 `choices` 必须用**页面显示值**作值且 key=源 raw（见 §3.1 的映射）；同页 `label` 不得重复。 | 对 §3.1 所有字段的 `DATA[k][key]` 断言 `label/unit/choices/sample/initial/op`；`Spec.validate_config` 对用新枚举 values 的条件通过（:259-266）；对不在 choices 的值报 `invalid choices`。 |
| R-04 | 兼容性：既有 56 个 `DATA` 键、顺序、label/unit/sample/initial/op/choices 不改；新键**追加在每页 dict 现有键之后**（不要插队/重排，`draft` 的 `fields(key).slice(0,2)` 默认条件 435-437 及 `TITLES` 的 8-key 顺序 28-43 依赖它）；`DATA` 8 个 key 与 `QUERIES` 8 个 key 仍相等；`len(DATA)==8` 保持。 | `list(DATA)==list(QUERIES)`（8）；`list(DATA[k])[:old_len] == old_keys` 旧断言全绿；新 draft 的默认两条条件不变（UI 测试）。 |
| R-05 | `Spec.validate_config` 接受新字段（`DATA[k].get` 命中）、`messageFields` 接受新键、`body` 变量接受新 label；未知字段/非法值仍报 `invalid page field`/`invalid choices`/`invalid numeric condition`。 | 正：`Spec.model_validate(rule(k, condition=new_key...))` 不抛；负：`k` 未知词抛 `ValueError`；`conditions[0].key="not_a_field"` 仍抛。`test_studio.py` 既有异常断言保持。 |
| R-06 | `evaluate(spec,row)` 对新数值/枚举/派生字段可用：数值走 `OPS`（Decimal）、枚举走 `choices.get(raw)` label、`None` / 缺值 → `None` → `collect` 记 `MISSING_FACTS`（不得当 0）。 | §4.2 AC-01…AC-11 逐条：`evaluate(...) is True/False/None`；`evaluate(spec,{}) is None`，不 KeyError、不 False。 |
| R-07 | `render`/`messageFields` 对新字段：`messageFields` 可含新键（`~DATA[k].keys()`）、body `{新label}` 可通过 label 校验、`render` 输出带 `unit` 与枚举显示值、缺值「暂无数据」。 | `render(spec,row)` 含新 label 与单位；`messageFields=["strike_price_amount"]` 被 `validate_config` 接受（:240-244）；`body="{划线价}"` 被接受（:245-247）。 |
| R-08 | 修 `warehouse_inventory_alert` 的 copy 时点缺陷：`DATA[INVENTORY]` 必须含 `average_rating`、`review_count`（M-INV-09/10）且与 LISTING 同键同 metadata；并按 §3.1.8 同用 LISTING 的 8 个 M-LST 键（M-INV-01…08）。不得另造不同的 label/单位。 | `set(DATA["warehouse_inventory_alert"].keys()) == set(DATA["products_listing_management"].keys())`（16=16）；`DATA[INV]["average_rating"].label=="平均评分"`；`DATA[INV]["review_count"].label=="评论数"`；GET 两页 keys 相等。 |
| R-09 | 前端可用性（只此一处行为改动）：`NotificationStudio.tsx:1352-1360` 的「条件字段」`<Select>` 加 `showSearch` 与 `optionFilterProp="label"`（可选：`filterOption` 按 label 包含，大小写不敏感）；`aria-label="条件字段"` 保留；**不改** `fields(k)=Object.keys(data.pages[k])` 的数据来源（413）、sources/defs 构造（398-412）、消息展示字段/插入变量的既有 showSearch（1572-1573、1604）。 | 前端单测：新字段存在时「条件字段」options 含 `label`；`showSearch` 生效：输入「广告」能筛到「广告费」；旧字段仍在；`npm run build` / `npx vitest run src/pages/settings/NotificationStudio.test.tsx` 通过。 |
| R-10 | 测试补齐（不修改既有断言口径）：`backend/tests/modules/notification_rules/test_studio.py` 增/改 catalog + `evaluate` 用例（每页至少一个 §4.2 AC）；新增 `frontend/src/pages/settings/NotificationStudio.test.tsx`（condition fields options 覆盖新字段 + showSearch）。基线须保持「>= 7 passed / 2 skipped」→ 实现后全绿。 | `cd backend && .venv\Scripts\python.exe -m pytest tests/modules/notification_rules/test_studio.py -q -p no:cacheprovider` exit 0，passed >= 7 + 新增；`cd frontend && npx vitest run src/pages/settings/NotificationStudio.test.tsx` 通过。 |
| R-11 | 文档同步：`docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`（= 唯一 V2 用户 SOP，`docs/sop/README.md:41` 指向）、`docs/delivery/notification-studio-field-coverage-implementation.md`（新增）。详见 §5.2。 | 各文档有本轮字段覆盖说明/新增示例；决策文档有新日期条目；help 有「条件字段可搜索」；实施报告含 files/commands/tests/risk/acceptance。 |
| R-12 | 更正 `docs/data-sources/decisions/notification-studio.md:6` 对 `warehouse_wfs_fee_alert` 的「mart_walmart_wfs_fee_checks 使用核对状态与行数」与真实 `WfsFeeAlertPage` 列不符：本轮不改 WFS 字段，登记待数据源决策（§6 D-01），并把该句标注「待重审」。 | 文档 diff 有此项；不改 `studio_sources.DATA["warehouse_wfs_fee_alert"]` 现状 4 字段；不新增该页字段。 |
| R-13 | 边界：只改 §5.1 白名单文件；**不改** `old-system/`、`backend/alembic/`（无迁移）、`.env*`、`backend/app/modules/notification_rules/{studio_api.py,studio_runtime.py}`（无需行为改）、`frontend/src/config/navigation.ts`、`frontend/src/api/notificationStudio.ts`；不新增表/接口/权限/队列、不连生产库/不部署。 | `git diff --name-only` ⊆ §5.1；`git diff old-system` 空；无 alembic 新文件；无 .env；无外部调用。 |
| R-14 | 不为「文本/日期」列新增 Spec 类型/运算符（本轮范围外，§3.2 已逐项理由）；不把无来源的 `warehouse_wfs_fee_alert` 列硬塞 `DATA`；不把 `monitor_*` 等需 join 的列凭空加入。 | §3.2 清单的列均不在新增 `DATA`；`grep` 新增 keys ⊆ §3.1 集合；无新增 `OPS`/无 `Condition.value` 类型改。 |
| R-15 | 追溯：在 §3.1 每条候选的「来源列」保留；实现报告的 files changed/commands/tests/risk check/acceptance checklist 按 AGENTS.md §17 格式；把 §2.9 的「前/后」counts 写进报告；记录未验证项。 | `docs/delivery/notification-studio-field-coverage-implementation.md` 含 Done/Files changed/Commands run/Tests run/Context/Risk check/Acceptance checklist/Next step。 |

### 4.2 可复现验收示例（字段 + 条件）

**统一复现方式（只读，不落库）**：

1. 读接口：`GET /api/business-rules/notification-studio`（`studio_api.py:161`，需现有管理权限）→ `data.pages[k][newkey]` 应返回如下 `Parameter` JSON（例：`{"label":"采购交期","unit":"天","choices":{},"sample":7,"initial":7,"op":"大于"}`）；`Object.keys(data.pages[k])` 应包含 `newkey`（等价 `fields(k)` 413）。
2. 静态校验：用 `studio_sources.Spec.model_validate({...rule, k, conditions:[{key:newkey,op:...,value:...}], ...})` 成功；`studio_sources.evaluate(spec, { ...row... })` 返回下表期望。
3. 负例：`conditions[0].key="not_a_field"` → `ValueError("invalid page field")`（:255-258）；枚举值不在 choices → `invalid choices`；数值用 `属于` → `invalid numeric condition`。
4. 完整 spec 可用 `backend/tests/modules/notification_rules/test_studio.py:26-41` 的 `rule()` helper（把 `k`、`conditions` 换成下表）。不要真的发消息：这些是纯 `evaluate` 单测（无网络、无 DB）。

| AC 编号 | 页面 | 字段（新键） | 条件（op / value） | 合成 row | `evaluate` 期望 |
|---|---|---|---|---|---|
| AC-01 | pmc_purchase_board | purchase_cycle_days | 大于 / 7 | `{"purchase_cycle_days": 8}`；`{"purchase_cycle_days": 3}`；`{}` | True；False；None |
| AC-02 | pmc_purchase_board | sku_cycle_unstable | 属于 / ["是"] | `{"sku_cycle_unstable": true}`；`{"sku_cycle_unstable": false}` | True；False |
| AC-03 | pmc_purchase_board | progress_percent | 小于 / 50 | `{"progress_percent": 40}`；`{"progress_percent": 60}` | True；False |
| AC-04 | data_center_task_center | trigger_type | 属于 / ["自动"] | `{"trigger_type": "schedule"}`；`{"trigger_type": "manual"}` | True；False |
| AC-05 | products_listing_management | sale_price_amount | 小于 / 15 | `{"sale_price_amount": 12}`；`{"sale_price_amount": 20}` | True；False |
| AC-06 | products_listing_management | lifecycle_status | 属于 / ["稳定期"] | `{"lifecycle_status": "稳定期"}`；`{"lifecycle_status": "测品期"}` | True；False |
| AC-07 | sales_daily_sales | ad_spend_amount | 大于 / 100 | `{"ad_spend_amount": 150}`；`{"ad_spend_amount": 20}` | True；False |
| AC-08 | sales_daily_sales | return_rate_30d | 大于 / 20 | `{"return_rate_30d": 25}`；`{"return_rate_30d": 5}` | True；False |
| AC-09 | sales_order_profit | gross_margin | 小于 / 10 | `{"gross_margin": 5}`；`{"gross_margin": 15}` | True；False |
| AC-10 | sales_order_profit | cost_status | 属于 / ["待补齐"] | `{"cost_status": "missing"}`；`{"cost_status": "complete"}` | True；False |
| AC-11 | products_product_management | daily_storage_fee_per_unit_usd | 大于 / 1 | `{"daily_storage_fee_per_unit_usd": 2}`；`{"daily_storage_fee_per_unit_usd": 0.5}` | True；False |
| AC-12 | warehouse_inventory_alert | average_rating | 小于 / 4 | `{"average_rating": 3}`；`{"average_rating": 4.5}` | True；False |
| AC-13 | warehouse_wfs_fee_alert | status（现状既有，不改） | 属于 / ["差异"] | `{"status": "diff"}`；`{"status": "ok"}` | True；False（回归基线） |
| AC-14 | 任意页 | `not_a_field` | — | — | `ValueError: invalid page field`（回归） |

**可复制的最小断言（pytest 风格）**：

```python
from app.modules.notification_rules.studio_sources import DATA, Spec, evaluate

assert len(DATA["pmc_purchase_board"]) == 15
f = DATA["pmc_purchase_board"]["purchase_cycle_days"]
assert (f.label, f.unit, f.sample, f.initial, f.op) == ("采购交期", "天", 7, 7, "大于")
assert DATA["pmc_purchase_board"]["sku_cycle_unstable"].choices == {"true": "是", "false": "否"}
assert len(DATA["warehouse_inventory_alert"]) == 16
assert DATA["warehouse_inventory_alert"]["average_rating"].label == "平均评分"

s = Spec.model_validate(dict(rule(), k="pmc_purchase_board",
                             conditions=[dict(key="purchase_cycle_days", op="大于", value=7)]))
assert evaluate(s, {"purchase_cycle_days": 8}) is True
assert evaluate(s, {"purchase_cycle_days": 3}) is False
assert evaluate(s, {}) is None
```

> `rule()` 是 `backend/tests/modules/notification_rules/test_studio.py:26-41` 的既有 helper（返回必填字段齐全的 dict，样板 k=`data_center_task_center` → 需改 k）；不改变其语义。

**可复现的「接口=前端」闭环断言（不改前端字段清单也能见）**：以真实 `GET` 响应喂给前端逻辑，`Object.keys(data.pages['pmc_purchase_board'])` 包含 `purchase_cycle_days` → 1352-1360 的 options 含 `{value:"purchase_cycle_days", label:"采购交期"}`；`defs["purchase_cycle_days"].unit == "天"`。若无后端环境，可用现有 `frontend/e2e/notification-studio.spec.ts:15-27` 的 `pages` mock 中加入新字段即可复现（该文件是 mock 字段夹具，不在本轮修改范围）。

---

## 5. 拟改文件白名单、文档更新清单与边界

### 5.1 拟改文件白名单（建议 t3 实现只动这些文件；t1 自身只写本文件）

| 顺位 | 文件 | 允许的改动 | 备注 |
|---|---|---|---|
| 必改 | `backend/app/modules/notification_rules/studio_sources.py` | `DATA` 新增 §3.1 的 68 条；`QUERIES` 逐页补 SELECT 列/表达式；无其它行为 | 唯一生产代码改动点（R-01/R-02/R-03/R-08） |
| 必改 | `backend/tests/modules/notification_rules/test_studio.py` | 增补 catalog/evaluate/validate 断言（§4.2 AC）；不改既有断言 | 可另建同目录新测试文件，但不得删旧用例 |
| 必改 | `frontend/src/pages/settings/NotificationStudio.tsx` | 仅 `1352-1360` 条件字段 Select 加 `showSearch` / `optionFilterProp="label"`（R-09）；不改字段来源 | 不改其它 Select |
| 必改 | `frontend/src/pages/settings/NotificationStudio.test.tsx`（新） | options 含新字段、showSearch 过滤的 vitest | 现无该文件，可新建 |
| 可选 | `frontend/src/pages/settings/NotificationStudio.css` | 若下拉宽度需要（非必需） | 不要改设计 token |
| 必改文档 | `docs/api/notification-studio.md` | 字段目录说明、新字段/搜索说明 | 见 §5.2 |
| 必改文档 | `docs/data-sources/decisions/notification-studio.md` | 新增「2026-12-24 字段覆盖」条目；更正 WFS 表述 (R-12) | 不新增决策（同源字段沿用 12-19「各页新增同一来源…」） |
| 必改文档 | `frontend/public/help/notification-studio.html` | 用户 SOP/help：条件字段可搜索、新字段可用 | 也是 `docs/sop/README.md:41` 的 V2 SOP 指向 |
| 必改交付 | `docs/delivery/notification-studio-field-coverage-implementation.md`（新） | t3 实施报告（AGENTS.md §17 格式） | 不在 t1 |
| 本轮（t1）唯一产出 | `docs/delivery/notification-studio-field-coverage-requirements.md` | 本文件 | 已写；无其它文件改动 |

### 5.2 需同步更新的文档清单（按类别）

| 类别 | 文件 | 现在的问题/要加什么 | 验收 |
|---|---|---|---|
| API 文档 | `docs/api/notification-studio.md`（第 13 行 `spec` 段、第 41 行 `messageFields` 段） | 第 13 行说「spec 字段包括…conditions（1 至 12 个 key/op/value）」未说明可用 `pages[k]` 的哪些字段；第 41 行只举 `{近7天销量}`。→ 加一段「字段目录为 `GET` 返回 `data.pages[k]`，字段来自服务端 `studio_sources.DATA` 受控白名单；本轮新增 §3.1；字段 label/unit/choices 见 `pages`；条件字段支持 label 搜索；不改协议」+ 指向本文件/决策。 | 文档里写明「字段以 GET pages 为准，前端不硬编码」；示例用新字段一个（如 `{采购交期}`）。 |
| 数据源决策 | `docs/data-sources/decisions/notification-studio.md`（第 10 行 2026-12-19 通知编辑调整） | 现句「各页新增同一来源的数量、销量、状态或费用字段，条件和消息共用受控字段清单」是本次的授权依据，但没有列具体页/字段；第 6 行 WFS 表述与实际页面列不符（R-12）。→ 追记「2026-12-24 通知规则字段覆盖补齐」：列出 8 页新增（§3.1 key 摘要）、同一来源/同表/无新表/无迁移、未过决策的 WFS 不进；并把第 6 行 WFS 标「待重审」。 | 新日期段存在并引用本规格；无新表/无迁移声明；WFS 仍 `NEED_OWNER_DECISION` 项在档。 |
| SOP | `docs/sop/README.md:41` → `frontend/public/help/notification-studio.html`（V2 当前唯一用户 SOP，无单独 md） | 新增「条件字段下拉新增大量页面列表字段，可直接在条件字段搜索框输入中文名筛选」；可用字段以页面为准；不写数量承诺。 | html 的「创建一条规则」第 2 条（第 5 行）增加搜索提示。 |
| 页面 help | `frontend/public/help/notification-studio.html`（5 行「添加该页面支持的条件…」） | 同上（SOP 与 help 是同一文件）。 | 同 SOP。 |
| 数据接口登记（可选） | `docs/data-registry/DATA_INTERFACE_REGISTRY.md:784-791` | 第 788 行已泛指「逐页字段见 decisions」→ 无需改；如加，只改指向本规格，不新增接口。 | 不改也可。 |

**不该改的文档**：`docs/design/notification-metrics-registry.md`（另一套 P1 指标草稿设计，未实施，不可与 V2 DATA 混同）、`docs/design/notification-cross-page-alert-proposal.md`（他人 t2 方案，不属本轮）、`docs/api/notification-metrics-catalog.md` 等。**不得把本轮字段写进 P1 目录**。

### 5.3 不得改的边界（硬边界）

- **不得改 `old-system/`**（AGENTS.md §2/§4）：不得读改、格式化、复制代码。
- **不得改生产代码或测试（本条 t1）**：本轮只写 `docs/delivery/notification-studio-field-coverage-requirements.md`；`backend/`、`frontend/`、`old-system/` 均未动。
- **无数据库迁移**：不得新增 `backend/alembic/versions/*`、不得改表/列/索引、不得改 `ops_notice_*` 结构；本轮为同表既有列，不需要数据迁移；不连数据库。
- **不得改 `studio_api.py`/`studio_runtime.py` 的行为**：`pages=DATA`（studio_api 188-189）、`scoped_source`（runtime 248-275）、`evaluate`（sources 274-294）都无需改。若将来要改，另立需求。
- **不得改前端字段来源**：`fields(k)=Object.keys(data.pages[k])`（413）、`sources`（398-412）不动；只在 1352-1360 的 Select 加 `showSearch/optionFilterProp`。
- **不得改 `frontend/src/config/navigation.ts`**（8 个页面 key 是不变量）、`frontend/src/api/notificationStudio.ts`（`Parameter/Studio` 类型已是泛型 `Record`，无需改）、`frontend/src/pages/settings/NotificationStudio.tsx` 以外的页面文件。
- **不得加新表/新接口/新权限/新队列**；不调外部 API；不写 `.env`/密钥；不连接生产库；不做生产部署。
- **不得为不可条件化类型扩 Spec 能力**（`Condition.value`、`OPS`、`evaluate` 的分类）——见 R-14；本轮只补「已可用类型」的字段。
- **不得改输出协议**：`Studio.pages` 结构 `dict[str,dict[str,Parameter]]`（studio_api.py:33）不变；不新建 `pages` 接口；不改 response envelope。
- **不得越权改与本工作无关的文档/计划/团队状态**：`.agent-teams/` 只读诊断（never edit）；不动其它 t2-t6 的交付物。

### 5.4 本次 t1 自身的合规声明

- 只读：未执行任何会写入 `backend/`、`frontend/`、`old-system/` 的命令（未改源文件/测试）。
- 只写了 `docs/delivery/notification-studio-field-coverage-requirements.md`。
- 未连接数据库/生产，未调外部 API，未用外部 Skill，未改 `.env`/密钥，未做迁移/部署。
- 未改团队状态（`.agent-teams/...` 仅 read-only 查看）；团队状态通过 agent_teams_* 工具维护。


---

## 6. 风险、待确认与未验证项

### 6.1 已定位的待负责人/数据源决策项（不是本轮实现项）

| 编号 | 事项 | 证据 | 建议 |
|---|---|---|---|
| D-01 | `warehouse_wfs_fee_alert` 的 4 个现有 DATA 字段（`status` 核对状态 + `lingxing_rows/report_rows/row_gap`）来自 `mart_walmart_wfs_fee_checks` 财务费用核对表，**与 `WfsFeeAlertPage` 的列目录 `wfsFeeAlertColumnFields`（Case状态等 22 个数据列）不是同一来源**；`docs/data-sources/decisions/notification-studio.md:6` 的表述与页面列不一致。 | §2.6；`wfsFeeAlertTypes.ts:125-149`、`studio_sources.py:87-92`、`docs/api/finance-wfs-fees.md:23`；`docs/design/notification-metrics-registry.md:44`（库存页占位同理） | 另立《WFS费用异常通知数据源决策》：确定 `ops_wfs_fee_anomaly_cases` / 检测 evidence 为源；在本轮不改该页字段，文档标「待重审」。 |
| D-02 | `warehouse_inventory_alert` 无自有页面组件（ComingSoonPage）；其列目录只能借 Listing 同源快照（决策 12-19 第 10 行）。本轮按 Listing 列口径补 INVENTORY，但**不能声称库存预警页已有真实列表 UI**（`docs/design/notification-metrics-registry.md:44`）。 | `frontend/src/router/routes.tsx:183-257` 无分支；`navigation.ts:191`；`studio_sources.py:162-165` | 在实现报告/文档声明「库存预警沿用 Listing 当前快照字段（非新页面）」；不要新增页面/接口。 |
| D-03 | 阈值/初值没有业务批准（`docs/data-sources/decisions/notification-studio.md:2`「未获批的阈值、猜测映射和原型示例不进入运行值」）。§3.1 的 `sample/initial/op` 只是 UI 合成演示（与现有 `num(...)` 的 5/3 等同一性质），**不是业务阈值**。 | `studio_sources.py:24-29`、`docs/data-sources/decisions/notification-studio.md:2` | 实现报告须写「示例/初值仅 UI 演示，上线阈值由业务确认」；不要在文档写成业务承诺。 |
| D-04 | 数值条件没有「区间/跨字段/跨页面」；`evaluate` 单行单页（`:274-294`）、`scoped_source` 单源（`:248-275`）、`SCAN_LIMIT` 10000（`:338-340`）、`maxAge`（:212）。跨界面告警不在本任务（t2 另有方案）。 | §1.2；`docs/design/notification-cross-page-alert-proposal.md` | 本轮不做跨界面组合；不要用 `DATA` 加字段的方式暗示跨页。 |
| D-05 | `warehouse_inventory_alert` 的 `DATA[INVENTORY]=DATA[LISTING].copy()` 时点 bug：即便不修也与 Listing 不同钥集合（6 vs 8）。 | `studio_sources.py:164` vs 166-168 | R-08 明确必须同时修，否则「同源」名不副实。 |

### 6.2 风险与未验证项

- **未执行验证**：本轮为只读文档，未运行 pytest / vitest / npm build；所有行号基于工作区当前快照，未通过实测接口回放。t3 需执行 §4.2 的断言并以实际输出为准；t4 独立复跑。
- **运行时风险（实现时）**：给 QUERIES 加列必须继续只从白名单表/列取（`studio_sources.py:1` 的模块 docstring：client never supplies SQL）；列名、别名必须与模型一致；新 SELECT 的 `jsonb_build_array(...) AS obj` / `label` / `observed` 三个必填键不能被覆盖；`evaluated row.get(newkey)` 取到空值必须仍为 None（不冒充 0）。`progress_ratio` 等可空派生需 null 处理。
- **数据量/性能**：新增列为同一行 `SELECT` 的投影，不新增 scan；`collect` 行数上限不变（`LIMIT 10001`、>10000→`SCAN_LIMIT`）。没有按新字段的排序/索引需求。
- **标签重复/口径**：§3.1 已人工避开现有 label；实现时仍需用脚本断言同页 label 无重复（R-03）。`return_rate_30d`、`ad_ratio`、`gross_margin`、`roi` 有 ×100 显示换算，必须按 §3.1 注明的百分比口径实现，不能直接拿原值；这是最可能出错的点。
- **WFS 页面未纳入**：本规格明确 0 新增（R-12），不得为了「8 页都有新增」而硬造；这是待数据源决策的诚实缺口（D-01）。
- **`docs/design/notification-metrics-registry.md` 的旧 P1 口径**：不是 V2 的 `DATA`，不要当实现依据；其状态/阈值均为 NEED_OWNER_DECISION。
- **本规格未覆盖**：跨界面告警（t2 文档）；P1 指标目录；权限/审计/回滚（沿用现有通知中心设计，不改）。

### 6.3 复核指引（给 reviewer / verifier）

1. 对照 §2.9：8 页、209 列（本表口径）、25 直接可选、2 部分、182 缺失、68 本轮补——与 §2 每页矩阵行数逐项能对上；若实现后 `GET pages` 的 key 集合与 §3.1 的 68 相符则通过。
2. `grep -n` 三个定位点：`NotificationStudio.tsx:413`（`fields`）、`:1352-1360`（条件字段 options）、`studio_api.py:188-189`（`pages=DATA`）——本文件 §1.2 引用必须存在且一致。
3. 抽查 §3.1 任一候选的源列是否存在对应模型列、类型是否同语义；核对 `warehouse_inventory_alert` R-08 的 copy 时点事实。
4. 检查边界：`git diff --name-only` 无 `backend/`/`frontend/`/`old-system/` 的改动（t1 只 doc）；t3 按 §5.1 白名单。
