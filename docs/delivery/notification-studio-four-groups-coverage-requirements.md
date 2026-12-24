# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖：全量可接入性审计与需求规格

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-REQ-001 |
| 任务 | t1 — 产品/销售/广告/仓库 菜单数据源：全量可接入性审计与需求规格（只读） |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | coverage-analyst（菜单数据源覆盖审计，只读） |
| 日期 | 2026-12-24 |
| 状态 | 需求规格（待评审）。只读审计产物，不是实施授权；本轮未改任何 backend/frontend 代码、测试或配置 |
| 唯一交付 | `docs/delivery/notification-studio-four-groups-coverage-requirements.md` |

**结论先行**

- 范围按 `frontend/src/config/navigation.ts` 的 `page(groupKey, key, ...)` 的 **groupKey 前缀** 取：`products` 9、`sales` 7、`ads` 11、`warehouse` 9，合计 **36 页**（navigation.ts 的 115 个 `page(...)` 调用里恰好有 36 个这四组的 page_key）。
- **6/36 已覆盖，30/36 未覆盖**：`studio_sources.DATA` 当前只有 8 个 key，其中 6 个落在这四组（`products_product_management`、`products_listing_management`、`sales_daily_sales`、`sales_order_profit`、`warehouse_inventory_alert`、`warehouse_wfs_fee_alert`），另 2 个 key（`pmc_purchase_board`、`data_center_task_center`）不在四组内。
- 36 页里 **14 页**在 `frontend/src/router/routes.tsx` 有真实组件分支（route branch），**22 页**没有分支、落到 `ComingSoonPage`（routes.tsx:256-257，`frontend/src/pages/ComingSoonPage.tsx:19` 写明「此页面暂不请求业务数据，也不提供业务操作」）。**14 个真实组件页中只有 5 个在 DATA**，其余 9 个是未覆盖的候选来源。
- 逐页结论：**已覆盖 6**、**可接入 4**（第一批建议：`sales_review_accelerator`、`ads_sem_campaigns`、`products_new_product_analysis`、`products_launch_tracking`）、**需数据源决策 5**（`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns`）、**不适用 21**（全部是 ComingSoon 占位）。**仓库组除已覆盖的 `warehouse_inventory_alert`、`warehouse_wfs_fee_alert` 外，剩余 7 页全是占位，没有新增可接入页。**
- 本轮不把任何占位页、mock-only 页或没有真实行数据的页面写成「可接入」；不编造字段。所有「建议字段」都来自表/模型已有列或同表同列算式；字段名都带 `文件:行` 来源。

---

## 0. 阅读指引（本文件怎么用）

| 节 | 内容 | 覆盖的必需交付 |
|---|---|---|
| §1 | 现状、口径、6 vs 30 差距 | 差距说明 |
| §2 | **36 页逐页主台账**（page_key / 标题 / 菜单组 / path / 路由实现 / 是否 DATA / 结论 / 权限） | 1) 逐页台账 |
| §3 | **可接入 4 页**逐页证据与建议字段（键 / 中文标签 / 类型 / 单位 / 枚举 / 来源列 / 缺失语义 / 是否同源 / 查询所需列） | 3) 可接入字段 |
| §4 | **需数据源决策 5 页**的证据、候选来源与待决问题 | 2) 结论及证据 |
| §5 | **不适用 21 页**逐页证据 | 2) 明确不适用 |
| §6 | 第一批接入建议、优先级与「不建议接入」清单 | 3) 第一批 / 不建议 |
| §7 | 编号需求 R-01 … R-18 与可复现验收示例（AC） | 4) 编号需求 + 验收 |
| §8 | 本轮拟改文件白名单与边界 | 4) 白名单和边界 |
| §9 | 风险、待确认、未验证项与复核指引 | — |

**口径声明**：本文件是**静态只读审计**：只读工作区文件，没有运行应用、没有连接数据库、没有访问生产、没有改 `backend/`、`frontend/`、`old-system/`、没有改测试。所有 `文件:行` 按 2026-12-24 工作区快照标注；若后续实现改动行号，以符号名（`DATA`、`QUERIES`、`SCOPES`、`TITLES`、`scoped_source`）定位为准。

**三类结论的定义（全篇一致）**

| 结论 | 定义 |
|---|---|
| **可接入** | 页面有真实组件分支 + 真实后端读模型（有表/模型/API 可指）；有稳定的单行业务键、时间字段、可条件化的数值/枚举字段；可以沿用现有 `studio_sources` 的 DATA/QUERIES/SCOPES/TITLES 与 `evaluate`/`collect` 闭环，不需要新表、新迁移，也不需要负责人再做数据源取舍。 |
| **需数据源决策** | 页面有真实实现与候选数据（或页面是 mock-only 但底层有候选表），但来源、账号边界、粒度/口径、权限或是否本轮做，需要负责人先做数据源决策（写进 t2《接口数据源决策》并由负责人确认）后才能定性。**不是批准、不是本轮实现项。** |
| **不适用** | 页面没有真实列表数据：路由落到 `ComingSoonPage`（无组件分支），或页面只是汇总/日志类占位；没有可引用的真实数据源。**不得为这类页面造字段、不得硬接。** 已覆盖 6 页另记「已覆盖」，不重复审计。 |

---

## 1. 现状审计：口径、覆盖总览与差距

### 1.1 「四组 36 页」的口径（必须说清的坑）

- `page(groupKey, key, title, path, extra)` 生成的页面 key 是 `` `${groupKey}_${key}` ``（`frontend/src/config/navigation.ts:110-129`，第 **117** 行）。本报告 **按 groupKey 前缀** 归组，不按顶层导航的视觉归属。
- `navigation.ts` 一共 **115 个 `page(...)` 调用**，`groupKey` 共 **14 个**（12 个顶层 group + `warehouse`、`operations` 两个 groupKey 的页面挂在顶层 `sales` group 的 children 里）。本审计用脚本数过：`Counter(groupKey)` = finance 16、ads 11、dashboard 10、products 9、warehouse 9、data_center 9、pmc 8、statistics 8、sales 7、aftersales 7、ai_center 7、settings 7、operations 5、purchase 2，合计 115。
- **关键口径**：2026-12-23 负责人要求原「仓库」「运营」两个一级菜单并入「销售」，不再单设一级菜单（`navigation.ts:188-189` 的注释；`sales` group 的 children 从 `navigation.ts:190-206` 起是 `page('warehouse', ...)` 和 `page('operations', ...)` 的调用）。**所以「仓库 9」不是顶层导航组，而是 9 个 key 前缀为 `warehouse_` 的页面**（`navigation.ts:190-198`，其 `viewPermissionKey` 仍是 `page:warehouse:*:view`）。如果按顶层 group 的 children 数去数「销售」，会把 warehouse 9 + operations 5 一起算进去（21 页）；本任务的「销售 7、仓库 9」只能按 groupKey 前缀读。**报告后文所有「菜单组」列都是 page_key 的 groupKey 前缀。**
- 「产品 9」= `navigation.ts:158-169` 的 9 个 `page('products', ...)`；「广告 11」= `navigation.ts:215-229` 的 11 个 `page('ads', ...)`（含 sidebarSection `ads-sem` 的 2 个）。

### 1.2 覆盖总览（按 groupKey；数字可与 §2 台账逐行复核）

| 菜单组 (groupKey) | 页数 | 在 DATA | 不在 DATA | routes 真实组件 | ComingSoon 占位 | 已覆盖 | 可接入 | 需数据源决策 | 不适用 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| products | 9 | 2 | 7 | 6 | 3 | 2 | 2 | 2 | 3 |
| sales | 7 | 2 | 5 | 3 | 4 | 2 | 1 | 0 | 4 |
| ads | 11 | 0 | 11 | 4 | 7 | 0 | 1 | 3 | 7 |
| warehouse | 9 | 2 | 7 | 1 | 8 | 2 | 0 | 0 | 7 |
| **合计** | **36** | **6** | **30** | **14** | **22** | **6** | **4** | **5** | **21** |

校验：`在 DATA + 不在 DATA = 36`；`已覆盖 6 + 可接入 4 + 需数据源决策 5 + 不适用 21 = 36`；`真实组件 14 + ComingSoon 22 = 36`。

### 1.3 现状：`studio_sources` 的数据通路（为什么改 DATA 就能上线新页面）

1. **`studio_sources.DATA`**：`backend/app/modules/notification_rules/studio_sources.py:42` 起（当前 8 个 key）。`len(DATA)==8`、`set(DATA)==set(QUERIES)` 有既有断言：`backend/tests/modules/notification_rules/test_studio.py:44` 和 `:753-755`。当前 8 个 key 的字段数（上一轮字段覆盖后）= PMC 15、任务中心 9、Listing 16、每日销售 30、订单利润 24、WFS 费用异常 4、产品管理 10、库存预警 16，合计 **124**。
2. **`QUERIES`**：`studio_sources.py:234-310`；与 DATA 同 8 个 key（`warehouse_inventory_alert` 复用 Listing 的 QUERIES，`studio_sources.py:311-314`）。
3. **`SCOPES`**：`studio_sources.py:331-340`；只有 8 个 key（与 DATA 等集），取值 ⊆ `store / owner / sku`。`scoped_source(page, scope)`（`studio_runtime.py:248-275`）按它构造 scope。
4. **`TITLES`**：`studio_runtime.py:28-43` 的 `dict(zip(DATA, (...8 个中文标题...), strict=True))`——**zip strict=True 表示 TITLES 的个数必须与 DATA 完全一致**；新增 DATA key 必须同序同数补 TITLES，否则报错。
5. **对外 API**：`studio_api.studio()` 的 `data=Studio(pages=DATA, ...)` 在 `studio_api.py:189`（`scopes=SCOPES` 在 `:191`）；`Studio.pages: dict[str, dict[str, Parameter]]` 在 `studio_api.py:33`。**`pages` 就是 DATA 原样，不做过滤**。
6. **前端自动可见**：`frontend/src/pages/settings/NotificationStudio.tsx:393-398` 的 `groups = navigation.map(... children: g.children.filter((p) => data.pages[p.key]))`；字段选项来自 `const fields = (key) => Object.keys(data.pages[key])`（`:414`）。所以**只要后端 DATA 多一个 page_key，前端「数据源页面」自动多一页、字段选项自动多出来**；不需要改前端字段清单。
7. **每页 QUERIES 的硬契约**（`studio_runtime.py:248-275` 的 `scoped_source` + `:312-322` 的 `collect`）：
   - 必须 SELECT 出 `obj`（行身份）、`label`（业务对象文本）、`observed`（时间戳，`collect` 用 `observed BETWEEN :lower AND :now` 过滤新鲜度，`:318`）；
   - scope=store 要有 `store_id`、`store_name`；scope=sku 要有 `local_sku`；scope=owner 要有 `owner_uid`、`owner_name`（`scoped_source` 的 `code,label` 映射 `:263-271`，owner join `:252-262` 用 `data.local_sku`）；
   - `:account` 会在 `scoped_source` 里被替换成 `boundary.ref`（`:250`），所以 QUERIES 必须 `WHERE ... source_account_ref=:account`（或等价 boundary 连接）；
   - `scoped_source` 里先 `CROSS JOIN LATERAL (... query ...) data`，并生成 `origin`（boundary.ref）；`collect` 的 `scoped_key = jsonb_build_array(src.origin, src.obj)::text`（`:313`）——`obj` 本身只需页内唯一，不要混入 account。
8. **条件字段的执行**：`Spec.validate_config`（`studio_sources.py:372-417`）只认 `DATA[k]` 的 key：`if not field: raise ValueError("invalid page field")`（`:402-404` 附近）；枚举字段只支持 `属于/不属于` 且值 ⊆ `choices.values()`；数值字段只支持 `OPS`（`>` `<` `==` `>=` `<=`，`:316-322`）。`evaluate(spec,row)`（`:420-440`）对 `None` 返回 `None`；`collect` 见 `hit is None` 即 `reason = "MISSING_FACTS"` 并跳过（`studio_runtime.py:353-356`）。**缺失必须是 None→MISSING_FACTS，不能把 NULL 当 0。**

### 1.4 6 已覆盖 vs 30 未覆盖：差距清单

- **已覆盖 6 页（本轮不重复、不建议改）**：`products_product_management`（产品管理，10 字段）、`products_listing_management`（Listing管理，16）、`sales_daily_sales`（每日销售，30）、`sales_order_profit`（订单利润，24）、`warehouse_inventory_alert`（库存预警，16，复用 Listing 同源快照）、`warehouse_wfs_fee_alert`（WFS费用异常，4）。这 6 页的字段覆盖与来源已由上一轮 `docs/delivery/notification-studio-field-coverage-requirements.md` 审计，不在本轮重复。
- **未覆盖 30 页**：全部 `page_key ∉ set(DATA)` 且 `page_key ∉ set(SCOPES)`。其中：
  - **可接入 4 页**（§3）：`sales_review_accelerator`、`ads_sem_campaigns`、`products_new_product_analysis`、`products_launch_tracking` → 建议第一批。
  - **需数据源决策 5 页**（§4）：`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns` → 先交给 t2/负责人决策，不在本轮硬接。
  - **不适用 21 页**（§5）：全部 `routes.tsx` 无分支 → `ComingSoonPage`。
- **特别提示（不要误数）**：`warehouse_inventory_alert` 虽在 DATA 里，但 `routes.tsx` 没有它的组件分支（会落 `ComingSoonPage`）——上一轮文档 §1.1/§6 已记录「无自有页面组件，按 Listing 同粒度当前快照复用」；它是「已覆盖但无自家页面」的例外。本报告 `路由实现` 列写 `ComingSoon 占位`，`DATA` 列写 `是`、结论 `已覆盖`。
- 除了 `warehouse_inventory_alert` 外，其余 5 个已覆盖页都有真实组件分支：`products_product_management`、`products_listing_management`、`sales_daily_sales`、`sales_order_profit`、`warehouse_wfs_fee_alert`。

---

## 2. 36 页逐页主台账（全量）

**列说明**：`nav:行` = `navigation.ts` 里该页 `page(...)` 调用行；`status` = navigation 的 `status` 字段（未写时为默认 `planned`，见 `navigation.ts:101-108`；`routeResolver.isRoutableStatus` 只排除 `disabled`，见 `routeResolver.ts:22,27-33`，所以 `planned` 仍是可路由的）；`路由实现` = `routes.tsx` 的 `page.key === ...` 分支行 → 组件名，无分支写 `ComingSoon 占位`（`routes.tsx:256-257` 的兜底）；`DATA` = 是否在 `studio_sources.DATA` 的 8 个 key 中；`权限键` = `viewPermissionKey ?? pagePermissionKey(groupKey,key)`（`frontend/src/shared/permissions/mockAccess.ts:24-26`，前端菜单显示用；后端另用 `require_permission`，见各页 §3/§4）。结论取「已覆盖 / 可接入 / 需数据源决策 / 不适用」。

### 2.1 产品组（groupKey=products，9 页；navigation.ts:158-169）

| # | page_key | 中文标题 | 菜单组 | path | nav:行 | status | 路由实现 | DATA | 结论 | 权限键 |
|---:|---|---|---|---|---:|---|---|---|---|---|
| 1 | `products_product_management` | 产品管理 | products | `/products/management` | 158 | planned | ProductManagementPage (routes.tsx:186) | 是 | 已覆盖 | `page:products:product-management:view` |
| 2 | `products_listing_management` | Listing管理 | products | `/products/listing-management` | 159 | planned | ListingManagementPage (routes.tsx:190) | 是 | 已覆盖 | `page:products:listing-management:view` |
| 3 | `products_woocommerce_product_management` | 独立站产品 | products | `/products/woocommerce-product-management` | 160 | testing | WooCommerceProductManagementPage (routes.tsx:188) | 否 | 需数据源决策 | `page:products:woocommerce-product-management:view` |
| 4 | `products_clearance_center` | 清货中心 | products | `/products/clearance-center` | 161 | testing | ClearanceCenterPage (routes.tsx:196) | 否 | 需数据源决策 | `page:products:clearance-center:view` |
| 5 | `products_claim_center` | 认领中心 | products | `/products/claim-center` | 165 | planned | ComingSoon 占位 | 否 | 不适用 | `page:products:claim-center:view` |
| 6 | `products_new_product_analysis` | 新品表现 | products | `/products/new-product-analysis` | 166 | testing | NewProductPages(mode=performance) (routes.tsx:192) | 否 | 可接入 | `page:products:new-product-analysis:view` |
| 7 | `products_launch_tracking` | 打品跟踪 | products | `/products/launch-tracking` | 167 | testing | NewProductPages(mode=tracking) (routes.tsx:194) | 否 | 可接入 | `page:products:launch-tracking:view` |
| 8 | `products_lifecycle` | 产品生命周期 | products | `/products/lifecycle` | 168 | planned | ComingSoon 占位 | 否 | 不适用 | `page:products:lifecycle:view` |
| 9 | `products_grade` | 产品等级 | products | `/products/grade` | 169 | planned | ComingSoon 占位 | 否 | 不适用 | `page:products:grade:view` |

### 2.2 销售组（groupKey=sales，7 页；navigation.ts:177-187）

| # | page_key | 中文标题 | 菜单组 | path | nav:行 | status | 路由实现 | DATA | 结论 | 权限键 |
|---:|---|---|---|---|---:|---|---|---|---|---|
| 10 | `sales_daily_sales` | 每日销售 | sales | `/sales/daily-sales` | 177 | planned | DailySalesPage (routes.tsx:198) | 是 | 已覆盖 | `page:sales:daily-sales:view` |
| 11 | `sales_order_profit` | 订单利润 | sales | `/sales/order-profit` | 178 | planned | OrderProfitPage (routes.tsx:200) | 是 | 已覆盖 | `page:sales:order-profit:view` |
| 12 | `sales_review_accelerator` | 评价加速器 | sales | `/sales/review-accelerator` | 181 | building | ReviewAcceleratorPage (routes.tsx:202) | 否 | 可接入 | `page:sales:review-accelerator:view` |
| 13 | `sales_review_dashboard` | Review看板 | sales | `/sales/review-dashboard` | 184 | planned | ComingSoon 占位 | 否 | 不适用 | `page:sales:review-dashboard:view` |
| 14 | `sales_restock_suggestion` | 补货建议 | sales | `/sales/restock-suggestion` | 185 | planned | ComingSoon 占位 | 否 | 不适用 | `page:sales:restock-suggestion:view` |
| 15 | `sales_shipping_plan` | 发货计划 | sales | `/sales/shipping-plan` | 186 | planned | ComingSoon 占位 | 否 | 不适用 | `page:sales:shipping-plan:view` |
| 16 | `sales_trend` | 销售趋势 | sales | `/sales/trend` | 187 | planned | ComingSoon 占位 | 否 | 不适用 | `page:sales:trend:view` |

> 注：这两组之间还夹着 `warehouse` 的 9 页（`navigation.ts:190-198`）和 `operations` 5 页（`:199-206`），它们都在顶层 `sales` group 的 children 里——见 §1.1 的 groupKey 口径说明。本表「销售 7」只列 `page('sales', ...)` 的 7 页。

### 2.3 仓库组（groupKey=warehouse，9 页；navigation.ts:190-198，页面挂在顶层 sales group 内）

| # | page_key | 中文标题 | 菜单组 | path | nav:行 | status | 路由实现 | DATA | 结论 | 权限键 |
|---:|---|---|---|---|---:|---|---|---|---|---|
| 17 | `warehouse_inventory_detail` | 库存明细 | warehouse | `/warehouse/inventory-detail` | 190 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:inventory-detail:view` |
| 18 | `warehouse_inventory_alert` | 库存预警 | warehouse | `/warehouse/inventory-alert` | 191 | planned | ComingSoon 占位 | 是 | 已覆盖 | `page:warehouse:inventory-alert:view` |
| 19 | `warehouse_wfs_fee_alert` | WFS费用异常 | warehouse | `/warehouse/wfs-fee-alert` | 192 | planned | WfsFeeAlertPage (routes.tsx:222) | 是 | 已覆盖 | `page:warehouse:wfs-fee-alert:view` |
| 20 | `warehouse_storage_fee` | 仓储费 | warehouse | `/warehouse/storage-fee` | 193 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:storage-fee:view` |
| 21 | `warehouse_inbound_transport` | 入库运输 | warehouse | `/warehouse/inbound-transport` | 194 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:inbound-transport:view` |
| 22 | `warehouse_removal_disposal` | 移除/弃置 | warehouse | `/warehouse/removal-disposal` | 195 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:removal-disposal:view` |
| 23 | `warehouse_pmc_dashboard` | PMC看板 | warehouse | `/warehouse/pmc-dashboard` | 196 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:pmc-dashboard:view` |
| 24 | `warehouse_inbound_difference` | 入库差异 | warehouse | `/warehouse/inbound-difference` | 197 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:inbound-difference:view` |
| 25 | `warehouse_inventory_age` | 库存库龄 | warehouse | `/warehouse/inventory-age` | 198 | planned | ComingSoon 占位 | 否 | 不适用 | `page:warehouse:inventory-age:view` |

### 2.4 广告组（groupKey=ads，11 页；navigation.ts:215-229）

| # | page_key | 中文标题 | 菜单组 | path | nav:行 | status | 路由实现 | DATA | 结论 | 权限键 |
|---:|---|---|---|---|---:|---|---|---|---|---|
| 26 | `ads_overview` | 广告总览 | ads | `/ads/overview` | 215 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:overview:view` |
| 27 | `ads_campaigns` | 广告活动 | ads | `/ads/campaigns` | 216 | planned | AdsCampaignsPage (routes.tsx:210) | 否 | 需数据源决策 | `page:ads:campaigns:view` |
| 28 | `ads_keyword_library` | 词库 | ads | `/ads/keyword-library` | 217 | planned | KeywordLibraryPage (routes.tsx:208) | 否 | 需数据源决策 | `page:ads:keyword-library:view` |
| 29 | `ads_keyword_rank` | 关键词排名 | ads | `/ads/keyword-rank` | 218 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:keyword-rank:view` |
| 30 | `ads_negative_keywords` | 否定关键词 | ads | `/ads/negative-keywords` | 219 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:negative-keywords:view` |
| 31 | `ads_search_terms` | 搜索词 | ads | `/ads/search-terms` | 220 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:search-terms:view` |
| 32 | `ads_ai_optimization_log` | AI优化记录 | ads | `/ads/ai-optimization-log` | 221 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:ai-optimization-log:view` |
| 33 | `ads_bid_adjustment_log` | 调价记录 | ads | `/ads/bid-adjustment-log` | 222 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:bid-adjustment-log:view` |
| 34 | `ads_operation_log` | 操作日志 | ads | `/ads/operation-log` | 223 | planned | ComingSoon 占位 | 否 | 不适用 | `page:ads:operation-log:view` |
| 35 | `ads_sem_campaigns` | SEM 广告活动 | ads | `/ads/sem/campaigns` | 226 | building | SemCampaignsPage (routes.tsx:212) | 否 | 可接入 | `page:ads:sem:view` |
| 36 | `ads_sem_billing` | SEM 账单 | ads | `/ads/sem/billing` | 229 | building | SemBillingPage (routes.tsx:214) | 否 | 需数据源决策 | `page:ads:sem:view` |

**台账复核（可复跑，期望值）**：36 行，`products`=9、`sales`=7、`ads`=11、`warehouse`=9；`DATA=是` 6 行；`可接入` 4 行、`需数据源决策` 5 行、`不适用` 21 行、`已覆盖` 6 行；`路由实现`含 `routes.tsx:` 的 14 行、`ComingSoon 占位` 22 行。
复核命令（PowerShell，只读）：`(Select-String -Path docs/delivery/notification-studio-four-groups-coverage-requirements.md -Pattern '^\| \d+ \|').Count` 应 ≥ 36（另有 §5 的 21 行也以 `|` 编号开头时会到 57，见 §5 的表以 `N-xx` 前缀区分，用 `page_key` 列筛选即可）。更稳的是直接读 `§2.1-2.4` 四张表的 `page_key` 列：应为 36 个不重复值。

---

## 3. 可接入 4 页：逐页证据与建议字段（第一批）

> 本节所有「建议字段」都是**建议草案**，最终是否进 DATA、字段名/标签/初始值以 t2《接口数据源决策》经负责人确认后的版本为准。**sample/initial/op 只是 UI 合成演示值（同现有 `num()`/`enum()` 的 5/3 之类），不是业务审批阈值。** 所有来源列都必须是表已有的列或同表同列算式，不加表、不加 join 之外的来源。

### 3.1 `ads_sem_campaigns` — SEM 广告活动（可接入 / 第一批 P0）

**页面与路由**：`routes.tsx:212-213` → `<SemCampaignsPage page={page} permissions={activeUser.permissions} />`（组件 import `routes.tsx:30`）；页组件 `frontend/src/pages/ads/sem/SemCampaignsPage.tsx`，文件头注释 `:2-8`（「一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID」「数据来自沃尔玛 SEM 效果报表（约晚 2 天）」）。
**前端取数**：`frontend/src/pages/ads/sem/semApi.ts:10` `BASE = "/api/ads/sem"`；`:106` `useSemCampaigns`；`:13` `SEM_CAMPAIGNS_EXPORT = "action:ads:sem-campaigns:export"`。
**后端 API**：`GET /api/ads/sem/campaigns` — `backend/app/modules/sem_ads/router.py:152-203`（`operation_id="listAdsSemCampaigns"`，summary 写「一行 = 时间 × 店铺 × 广告活动 × 商品 ID，商品信息来自 Listing 管理」）；配套 `GET /api/ads/sem/freshness`（`:206-...`）、`/api/ads/sem/stores`（`:226-...`）。
**数据来源表/模型**：`ods_walmart_sem_performance_daily` — `backend/app/modules/sem_ads/models.py:78-113`（`WalmartSemPerformanceDaily`，`__tablename__` 在 `:81`）。消费过滤器：`source_account_ref == SOURCE_REF ('primary')`（`sem_ads/service.py:42,308`）、`missing_since IS NULL`（`:309`，注释 `:16`「不含 missing_since 的行」）。
**行粒度与唯一键**：`(source_account_ref, store_id, report_date, campaign_id, item_id)` 唯一（`models.py:83-90` 的 `uq_ods_walmart_sem_performance`）；一行 = 报表日期 × 店铺 × 广告活动 × 商品 ID（`models.py:79` 类 docstring）。`obj` 建议 = `jsonb_build_array(store_id, report_date, campaign_id, item_id)::text`（account 在 `scoped_source` 里作为 `origin` 拼进 `scoped_key`，不要重复塞 account）。
**时间字段**：`report_date`（DATE，业务日；页面的日/周/月/年只是 `date_trunc`，`service.py:66-69`）；新鲜度 `observed` 建议用 `last_seen_at`（models.py:112）；`first_seen_at`(111) 可留作审计。
**可条件字段（建议新增 DATA 字段 6 个）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 | 备注 |
|---|---|---|---|---|---|---:|
| `impressions` | 展示 | 数值 | 次 | — | `impressions` | int NOT NULL (`models.py:105`) |
| `clicks` | 点击 | 数值 | 次 | — | `clicks` | int NOT NULL (`:106`) |
| `ad_spend` | 花费 | 数值 | USD | — | `ad_spend` | numeric(18,4) (`:107`) |
| `sales` | 销售额 | 数值 | USD | — | `sales` | numeric(18,4) (`:108`) |
| `ctr` | 点击率 | 派生 | % | — | `round(100.0 * clicks / nullif(impressions,0), 2)` | 同表同列算式；0 展示→NULL（不是 0） |
| `roas` | ROAS | 派生 | 倍 | — | `round(sales / nullif(ad_spend,0), 2)` | 同表同列算式；0 花费→NULL |

（`sample/initial/op` 建议：impressions 1200/1000/大于；clicks 60/50/大于；ad_spend 25/20/大于；sales 100/80/大于；ctr 0.5/1/小于；roas 1.5/2/小于。全部是 UI 演示值。）
**数据质量 / 缺失语义**：源表 `impressions/clicks/ad_spend/sales` 为 NOT NULL；`ctr/roas` 分母 0 时 SQL 返回 NULL；`evaluate` 对 NULL 返回 None → `collect` 记 `MISSING_FACTS` 并跳过（`studio_runtime.py:353-356`）——**不得 `coalesce(...,0)`**。`missing_since IS NOT NULL` 的行在 QUERY WHERE 就排除（不算 0）。不要用 `first_seen_at/last_seen_at` 作条件字段（它们控制新鲜度）。
**是否同源**：**是**。页面 `useSemCampaigns` → `/api/ads/sem/campaigns` → `WalmartSemPerformanceDaily`；通知 QUERIES 指同表同列同过滤条件（`source_account_ref` + `missing_since IS NULL`），无第二来源。字段公式亦纯同表。
**查询所需列（SELECT 需包含）**：`source_account_ref, store_id, report_date, campaign_id, item_id, campaign_name, sku, impressions, clicks, ad_spend, sales, last_seen_at, missing_since`；另 `obj/label/observed` 三个契约列（`label` 建议 `concat_ws(' / ', report_date::text, coalesce(campaign_name,campaign_id), item_id)`；`observed` = `last_seen_at`）。
**scope 维度**：建议 `SCOPES["ads_sem_campaigns"] = ["store"]`。可直用 `store_id`（stores 来自 `dim_lingxing_stores` 的 `store_names`，页面的 stores 下拉也走 `useSemStores`）；`sku/owner` 需 join `mart_listing_management_current`（`data.local_sku`/`data.owner_uid` 等）；**第一批只做 store**，owner/sku 留待 t2 决策。
**权限**：后端 `require_super_admin`（`sem_ads/router.py:40,161`，文件头 `:3-7` 写明「暂时只给超管」）；导航权限 `page:ads:sem:view`（navigation.ts:226-228 的 viewPermissionKey）；导出另 `action:ads:sem-campaigns:export`（`sem_ads/export.py:26`）。**使用 studio 的 `write_perm` 是既有通知管理权限，不新增权限点**。

### 3.2 `sales_review_accelerator` — 评价加速器（可接入 / 第一批 P0）

**页面与路由**：`routes.tsx:202-203` → `<ReviewAcceleratorPage page={page} permissions={activeUser.permissions} />`（import `routes.tsx:26`）；页组件 `frontend/src/pages/sales/review-accelerator/ReviewAcceleratorPage.tsx`（文件头 `:1-6`：一行 = 快照日（每周拉一次）× 店铺 × 商品；`:44-53` 的 COLUMN_FIELDS 为 8 个显示列）。
**前端取数**：`frontend/src/pages/sales/review-accelerator/reviewAcceleratorApi.ts:9` `BASE="/api/sales/review-accelerator"`、`:58 useRaItems`、`:11 RA_VIEW`、`:12 RA_EXPORT`。
**后端 API**：`GET /api/sales/review-accelerator/items`（`review_accelerator/router.py:92-...`）、`/summary`（`:125`）、`/options`（`:161`）、`/items/export`（`:181`）；权限 `require_permission(export.VIEW_PERMISSION)`（`:37`，`export.py:15` = `page:sales:review-accelerator:view`）。
**数据来源表/模型**：`ods_walmart_review_accelerator_snapshots` — `backend/app/modules/settlement_profit/models.py:310-336`（`ReviewAcceleratorSnapshot`，`__tablename__` `:316`；类 docstring `:311-314`：「评价加速器报名清单快照…只当分摊权重用」）；服务层 docstring `review_accelerator/service.py:4-12` 说明源与字段。
**行粒度与唯一键**：`(source_account_ref, store_id, snapshot_date, item_id)` 唯一（`models.py:318-324` 的 `uq_ods_wm_review_accelerator_snapshot`）；一行 = 快照日 × 店铺 × 商品（service.py:5）。`obj` = `jsonb_build_array(store_id, snapshot_date, item_id)::text` 建议。
**时间字段**：`snapshot_date`（DATE，快照日；service.py:328 是 `Mapped[date]`）；`enrolled_at`（timestamptz，报名时间，`models.py:333`）；新鲜度 `observed` 建议用 `synced_at`（`_Ods` 基类 `models.py:179` 的 `synced_at`；`created_at/updated_at` `:160-168` 也有）。
**可条件字段（建议新增 DATA 字段 2 个）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 | 备注 |
|---|---|---|---|---|---|---:|
| `reviews_collected` | 近7天新增评论 | 数值 | 条 | — | `reviews_collected` | int nullable（`models.py:332`）；注意 `date_range`(336) 标示 7DAYS/30DAYS，**只有 `date_range='7DAYS'` 才可叫「近7天」**，否则仅展示 |
| `status` | 报名状态 | 枚举 | — | ENROLLED=报名中, COMPLETED=已完成, EXPIRED=已过期, UNENROLLED=已退出, CANCELLED=已取消 | `status` | 枚举显示值来自 `review_accelerator/export.py:19-25` 的 `STATUS_TEXT`；源 raw 是英文枚举（`models.py:331`） |

（`sample/initial/op` 建议：reviews_collected 12/10/大于；status 的 choices 如上、sample「报名中」、op 属于。）
**数据质量 / 缺失语义**：`reviews_collected` 可 NULL（`models.py:332`）→ 必须保留 None→`evaluate` None→`MISSING_FACTS`（`studio_runtime.py:353-356`），不能当 0；`status` 可 NULL（:331）→ 枚举 `choices.get(str(v))` 拿不到 label → `evaluate` 返回 None（`studio_sources.py:431-433`）。`date_range` 不明确时不要用 reviews_collected 做跨窗口比较。`snapshot_date` 只作为时间过滤，不能作为条件字段（Spec 的 Condition 只支持数值/枚举，`studio_sources.py:401-417`）。
**是否同源**：**是**（`ods_walmart_review_accelerator_snapshots` 是页面 `useRaItems` 的同一张表，同源同粒度）；但「快照日售价 `price_usd`」来自监控售价（`service.py:185-240`）不是同表——**本轮不建议纳入**。
**查询所需列**：`source_account_ref, store_id, snapshot_date, item_id, sku, status, reviews_collected, enrolled_at, date_range, synced_at`；`obj/label/observed` 契约列（label 建议 `concat_ws(' / ', snapshot_date::text, coalesce(sku,item_id), item_id)`）。
**scope 维度**：建议 `["store"]`（`store_id` 直接有）；接口的 `owner` 筛选经 `data_pages.listing_info.owner_keys`（`service.py:101-104`）→ 需要 Listing/产品归属 join，第一批不做。`sku` 可用 `sku`（快照自带，同 MSKU 类），但 `scoped_source` 的 sku 要用 `data.local_sku`（须 alias）；建议留待 t2。
**权限**：`page:sales:review-accelerator:view`（`review_accelerator/export.py:15` = `VIEW_PERMISSION`，`router.py:37`）；导出 `action:sales:review-accelerator:export`（export.py:16）。页面文件 `ReviewAcceleratorPage.tsx:107` 的 403 文案说明「暂时只开放给超级管理员」。

### 3.3 `products_new_product_analysis` — 新品表现（可接入 / 第一批 P1）

**页面与路由**：`routes.tsx:192-193` → `<NewProductPages page={page} mode="performance" permissions={activeUser.permissions} />`（import `routes.tsx:21`）；组件 `frontend/src/pages/products/new-product/NewProductPages.tsx`（1525 行）；表格列见 `NewProductPerformanceReport.tsx:450-800` 一带（`score/grade`、`sales` 等）。
**前端取数**：`frontend/src/pages/products/new-product/newProductBusinessApi.ts:161` `/api/new-products/summary`、`:177` `/api/new-products/listings`（页面 `NewProductPages.tsx:276-303` 的 `useQuery(["np-performance"...])`）。
**后端 API**：`GET /api/new-products/summary`（`new_products/router.py:86`）、`GET /api/new-products/listings`（`:240-...`）；权限 `PERFORMANCE_VIEW = "page:products:new-product-analysis:view"`（`new_products/permissions.py:3`，router.py:57）；数据走只读 session `get_new_product_read_session`（`new_products/read_source.py:83-98`，`NEW_PRODUCTS_READ_DATABASE_URL` 未设时用 `get_engine()` 同库存取，`read_source.py:34-70`）。
**数据来源表/模型**：`biz_new_product_registry`（`new_products/models.py:146-183`，唯一 `(source_account_ref, store_id, item_id)` `:149-152`；`source_account_ref` `:156`、`store_id` `:157`、`item_id` `:158`、`sku` `:167`、`msku` `:168`、`store_name` `:169`、`owner_name` `:170`）；`biz_new_product_performance_current`（`:186-231`，PK `registry_id` `:189-191`，`calculated_at` `:228`，`data_status` `:226`，`data_coverage_json` `:227`）。
**行粒度与唯一键**：一行 = 一个 `registry_id`（`biz_new_product_performance_current.registry_id` PK `:189-191`）→ 经 `biz_new_product_registry` 的 `(source_account_ref, store_id, item_id)` 唯一（`:149-152`）落到业务对象（商品）。`obj` 建议 `jsonb_build_array(store_id, item_id)::text`。
**时间字段**：`calculated_at`（timestamptz，`:228`）作为 `observed`；`first_wfs_available_date_la` `/first_order_date_la`/`listing_date_la`（`:192-195`）是日期语义。
**可条件字段（建议新增 DATA 字段 13 个；列全部在 `biz_new_product_performance_current`）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 |
|---|---|---|---|---|---:|
| `score` | 自动评分 | 数值 | 分 | — | `score` (`:220`) |
| `sales_units` | 销量 | 数值 | 件 | — | `sales_units` (`:202`) |
| `sales_orders` | 订单量 | 数值 | 单 | — | `sales_orders` (`:203`) |
| `sales_amount_usd` | 销售额 | 数值 | USD | — | `sales_amount_usd` (`:204`) |
| `ad_spend_usd` | 广告费 | 数值 | USD | — | `ad_spend_usd` (`:205`) |
| `ad_clicks` | 广告点击 | 数值 | 次 | — | `ad_clicks` (`:206`) |
| `ad_spend_ratio_pct` | 广告占比 | 数值 | % | — | `ad_spend_ratio_pct` (`:208`) |
| `acos_pct` | ACOS | 数值 | % | — | `acos_pct` (`:209`) |
| `profit_usd` | 利润 | 数值 | USD | — | `profit_usd` (`:212`) |
| `profit_margin_pct` | 利润率 | 数值 | % | — | `profit_margin_pct` (`:214`) |
| `roi` | ROI | 数值 | % | — | `roi` (`:213`) |
| `returned_units` | 退货数量 | 数值 | 件 | — | `returned_units` (`:215`) |
| `return_rate_units_pct` | 退货率 | 数值 | % | — | `return_rate_units_pct` (`:217`) |

**数据质量 / 缺失语义**：这些列大多 nullable（`Mapped[Decimal | None]`，模型 `:202-218`）→ NULL 必须保留 None → `evaluate` None → `MISSING_FACTS`；`data_status` / `data_coverage_json`（`:226-227`）是页面的数据覆盖状态，可用来解释缺值，不能作为条件字段。`rule_version_id`（`:223`）等审计列不用。
**是否同源**：**是**（页面/接口就是读 `biz_new_product_performance_current` + registry）；但注意 `NEW_PRODUCTS_READ_DATABASE_URL` 若单独配置，读库可能是独立只读连接（`read_source.py:34-70`）；`studio_runtime.collect` 用主 session。**若生产单独配置了独立读库，则要先确认该表在主库可见/同库**——列入 §9 风险待确认。
**查询所需列**：`registry.source_account_ref, registry.store_id, registry.item_id, registry.sku, registry.msku, registry.store_name, registry.owner_name, perf.score, perf.sales_units, ..., perf.calculated_at, perf.data_status, perf.data_coverage_json`（需要 `biz_new_product_registry r JOIN biz_new_product_performance_current p ON p.registry_id=r.id`；可带 `r.is_currently_tagged=true` 条件，但本轮只作参考）。
**scope 维度**：`store` 用 registry.store_id；`sku` 用 registry.sku（可直接 alias 成 `local_sku`）；`owner` 需由 registry.owner_name 关联 owner_uid（`dwd_lingxing_sku_product_info_current`），建议第一批只 `["store","sku"]`，owner 留待 t2。
**权限**：`page:products:new-product-analysis:view`（`new_products/permissions.py:3`）；写/确认动作另有 `action:products:new-product-analysis:review` 等，本轮不涉及。

### 3.4 `products_launch_tracking` — 打品跟踪（可接入 / 第一批 P1）

**页面与路由**：`routes.tsx:194-195` → `<NewProductPages page={page} mode="tracking" permissions={activeUser.permissions} />`（同 import `routes.tsx:21`，同一组件文件按 mode 分）；`NewProductPages.tsx` 的 tracking 分支；表格见 `NewProductTrackingReport.tsx:490` 一带。
**前端取数**：`newProductBusinessApi.ts:358` `/api/new-products/tracking/board/summary`、`:365` `/api/new-products/tracking/listings`。
**后端 API**：`GET /api/new-products/tracking/listings`（`new_products/router.py:173-...`）、`/tracking/board/summary`（`:157`）；权限 `TRACKING_VIEW = "page:products:launch-tracking:view"`（`new_products/permissions.py:4`，router.py:58）。
**数据来源表/模型**：`biz_new_product_tracking_current`（`new_products/models.py:234-298`，PK `registry_id` `:244-246`，`calculated_at` `:295`）+ `biz_new_product_registry`（同上）。关键列：`tracking_status` `:289`、`final_result` `:290`（CheckConstraint `:239-242` 只允许 `打品成功`/`打品失败`，NULL 亦允许）、`wfs_available_qty` `:266`、`purchase_suggested_qty` `:251`、`purchase_approved_qty` `:252`、`cumulative_sales_units` `:268`、`cumulative_sales_orders` `:269`、`cumulative_sales_amount_usd` `:270`、`cumulative_ad_spend_usd` `:271`、`cumulative_ad_clicks` `:272`、`cumulative_profit_usd` `:273`、`cumulative_roi` `:274`、`cumulative_profit_margin_pct` `:275`、`returned_units` `:276`、`return_rate_units_pct` `:278`。
**行粒度与唯一键**：一行 = 一个 `registry_id`（`biz_new_product_tracking_current.registry_id` PK `:244-246`）→ 经 registry `(source_account_ref, store_id, item_id)` 唯一；同 §3.3。
**时间字段**：`calculated_at`（timestamptz，`:295`）为 observed；`tracking_started_date_la`（`:263`）、`final_result_at`（`:291`）为业务日期/时间。
**可条件字段（建议新增 DATA 字段 14 个）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 |
|---|---|---|---|---|---:|
| `wfs_available_qty` | WFS可售库存 | 数值 | 件 | — | `wfs_available_qty` (`:266`) |
| `purchase_suggested_qty` | 采购建议数量 | 数值 | 件 | — | `purchase_suggested_qty` (`:251`) |
| `purchase_approved_qty` | 采购批准数量 | 数值 | 件 | — | `purchase_approved_qty` (`:252`) |
| `cumulative_sales_units` | 累计销量 | 数值 | 件 | — | `cumulative_sales_units` (`:268`) |
| `cumulative_sales_orders` | 累计订单量 | 数值 | 单 | — | `cumulative_sales_orders` (`:269`) |
| `cumulative_sales_amount_usd` | 累计销售额 | 数值 | USD | — | `cumulative_sales_amount_usd` (`:270`) |
| `cumulative_ad_spend_usd` | 累计广告费 | 数值 | USD | — | `cumulative_ad_spend_usd` (`:271`) |
| `cumulative_ad_clicks` | 累计广告点击 | 数值 | 次 | — | `cumulative_ad_clicks` (`:272`) |
| `cumulative_profit_usd` | 累计利润 | 数值 | USD | — | `cumulative_profit_usd` (`:273`) |
| `cumulative_roi` | 累计ROI | 数值 | % | — | `cumulative_roi` (`:274`) |
| `cumulative_profit_margin_pct` | 累计利润率 | 数值 | % | — | `cumulative_profit_margin_pct` (`:275`) |
| `returned_units` | 退货数量 | 数值 | 件 | — | `returned_units` (`:276`) |
| `return_rate_units_pct` | 退货率 | 数值 | % | — | `return_rate_units_pct` (`:278`) |
| `final_result` | 最终结果 | 枚举 | — | 打品成功 / 打品失败 | `final_result` (`:290`) |

**数据质量 / 缺失语义**：全列 nullable（模型都是 `Mapped[Decimal | None]` / nullable），NULL→None→`MISSING_FACTS`，不得当 0；`final_result` NULL 时 `choices.get` 无 label→None；`tracking_status` 值域未在模型 Check 中钉死（`String(48)`），**不要**把它当枚举字段（不编枚举）；`data_status`/`data_coverage_json`/`triggered_rules_json` 等只做解释。`cumulative_*` 的窗口是这个 tracking 起点至今，不是滚动 7/30 天。
**是否同源**：**是**（`biz_new_product_tracking_current` = 页面 `/api/new-products/tracking/listings` 的源）；`biz_new_product_registry` 是同一批 registry 的 1:1 关联（`registry_id` FK）。同 §3.3 的独立读库注意同样适用。
**查询所需列**：`registry.source_account_ref, registry.store_id, registry.item_id, registry.sku, registry.store_name, registry.owner_name, tracking.wfs_available_qty, tracking.purchase_suggested_qty, ..., tracking.final_result, tracking.calculated_at`（JOIN `biz_new_product_registry r ON r.id=tracking.registry_id`）。
**scope 维度**：同 §3.3：`store` + `sku`（registry 直接可给），owner 留待 t2。
**权限**：`page:products:launch-tracking:view`（`new_products/permissions.py:4`）；审批/purchase 等写权限本轮不涉及。

### 3.5 可接入 4 页汇总（第一批）

| 优先级 | page_key | 页面 | 组 | 主来源表 | 建议字段数 | scope | 关键权限 |
|---|---|---|---|---|---:|---|---|
| P0 | `ads_sem_campaigns` | SEM 广告活动 | ads | `ods_walmart_sem_performance_daily` | 6 | store | `page:ads:sem:view`（后端超管） |
| P0 | `sales_review_accelerator` | 评价加速器 | sales | `ods_walmart_review_accelerator_snapshots` | 2 | store | `page:sales:review-accelerator:view` |
| P1 | `products_new_product_analysis` | 新品表现 | products | `biz_new_product_performance_current`(+registry) | 13 | store, sku | `page:products:new-product-analysis:view` |
| P1 | `products_launch_tracking` | 打品跟踪 | products | `biz_new_product_tracking_current`(+registry) | 14 | store, sku | `page:products:launch-tracking:view` |

合计建议字段 **35 个**（6+2+13+14）。**第一批只建议这 4 页**；其余 26 个未覆盖页不在本轮批准范围（见 §6）。

---

## 4. 需数据源决策 5 页：证据、候选来源与待决问题

> 这 5 页**不是「可接入」**：本轮不写 DATA/QUERIES/SCOPES/TITLES，也不输出可被直接照抄的最终字段表。下面是审计发现与交给 t2《接口数据源决策》的决策点（状态待负责人确认）。

### 4.1 `products_woocommerce_product_management` — 独立站产品（需数据源决策）

- **路由/组件**：`routes.tsx:188-189` → `WooCommerceProductManagementPage`（import 20）；组件 `frontend/src/pages/products/woocommerce/WooCommerceProductManagementPage.tsx`（159 行）；前端 API `frontend/src/pages/products/woocommerce/wooCommerceProductsApi.ts:16` `base="/api/woocommerce/products"`、`:18 fetchWooProducts`。
- **后端 API 与权限**：`GET /api/woocommerce/products` — `backend/app/modules/woocommerce_products/router.py:50-102`；`CATALOG_VIEW = "page:products:woocommerce-product-management:view"`（`woocommerce_products/permissions.py:23`，router.py:39）。另有 `/rules`、`/description/...`、`/publish-records` 等（:105-225）。
- **真实表/模型**：`dim_woocommerce_products` — `woocommerce_products/models.py:39-97`：`store_id`(43)、`woo_product_id`(44)、`name`(46)、`sku`(47)、`permalink`(48)、`price`(54)、`currency_code`(55)、`stock_quantity`(57)、`stock_status`(58)、`publish_status`(59)、`published_at`(61)、`source_modified_at`(62)、`last_synced_at`(64)；唯一 `(store_id, woo_product_id)`（:79）。另有 `raw_woocommerce_products`（:10-37）、`map_woocommerce_listing`（:106-174）等。
- **行粒度/唯一键**：`(store_id, woo_product_id)` 唯一（models:79）；`store_id` 是 UUID（非全国 `source_account_ref`）→ **待决**。
- **时间字段**：`last_synced_at`（:64）、`published_at`（:61）、`source_created_at`（:60）；`observed` 候选 `last_synced_at`。
- **候选字段**：`price`（售价，USD，`currency_code`）、`stock_quantity`（库存）、`stock_status`、`publish_status`、`brands`（JSON）、`average?`（无）……仅列候选，未定稿。
- **为什么是需决策**：**账号边界不对齐**——`dim_woocommerce_products` 没有 `source_account_ref` 列；WooCommerce 的账号引用是 `woo:<store UUID>`（`woocommerce_products/task_center.py:63-72` 的 `parse_store_ref` / `ACCOUNT_PREFIX="woo:"`），而 studio 的 `Spec.account` 来自 `gov_integration_sync_configs.source_account_ref`（`rbac_repository.py:488-499`）。需要负责人确认「woo 店 ref 能不能作为 notification account 边界」以及 `store_id` UUID 是否可进 `scoped_source` 的 store scope（`data.store_id::text` 文本比较）。另 `dim_woocommerce_products` 与 Woo 的同步/账号治理（`woocommerce_products/task_center.py`）口径需确认。

### 4.2 `products_clearance_center` — 清货中心（需数据源决策）

- **路由/组件**：`routes.tsx:196-197` → `ClearanceCenterPage`（import 22）；组件 403 行 `frontend/src/pages/products/ClearanceCenterPage.tsx`（`:3` 注释「native React/AntD mock acceptance, no production API」是旧句，实际已接 `clearanceApi`：`:28-31`）；列表 `clearanceApi.ts:111-118` `listClearanceListings`。
- **后端 API 与权限**：`GET /api/clearance/listings` — `backend/app/modules/clearance/router.py:168-202`；`CLEARANCE_VIEW = "page:products:clearance-center:view"`（router.py:27）。列表 service：`clearance/service.py:639/648` 查 `mart_listing_management_current`。
- **来源表**：主列表 `mart_listing_management_current`（`data_pages/models.py:873-942`，唯一 `(source_account_ref, store_id, item_id)` :876）；与 `products_listing_management` 同表同粒度（**同源**），可复用 Listing 的字段。
- **候选/阻碍**：页面大量列（`clearanceUiConfig.ts:3-12` 的 ANALYSIS_FIELDS：风险等级、库存成本、售罄天数、售罄…）来自 `service.search_listings` 的内存风险规则（规则版本/`clearance/rules.py`、`evaluator.py`），**不是落表的稳定列，有 rule_version 依赖**；页面也 `field_access` 按权限脱敏（router.py:200 `.redact_listing_page`）。若只用 mart_listing_management_current 的原有存量列（如 `wfs_available_quantity`、`sale_price_amount` 等），则与 Listing 已有字段重复、价值有限。
- **待决问题**：本轮是否以「清货分析」自有的风险/覆盖类派生值为条件字段？若用，需负责人先定义并固化它的数据源/版本语义；否则只做同源快照列意义有限。→ 归需数据源决策，不列入第一批。

### 4.3 `ads_sem_billing` — SEM 账单（需数据源决策）

- **路由/组件**：`routes.tsx:214-215` → `SemBillingPage`（import 29）；`frontend/src/pages/ads/sem/SemBillingPage.tsx`（:64-74 的列：时间、店铺、bill_charge 账单扣费、bill_refund 账单返还、bill_net 净额、api_charge 接口扣费、api_refund 接口返还、charge_diff 扣费差额、refund_diff 返还差额）。
- **后端 API**：`GET /api/ads/sem/billing` — `sem_ads/router.py:111-149`（`require_super_admin`，:40）；前端 `semApi.ts:98 useSemBilling`。
- **来源**：两套表同时用——**沃尔玛账单** `ods_lingxing_walmart_bill_lines`（`walmart_bills/models.py:44...`：`posted_date` :70、`transaction_type` :72、`transaction_description` :73、`amount_type` :75、`amount` :76；过滤 `Campaigns`/`SEM Marketing`/`SEM Marketing Fee`，service.py:46-48,172-181）**和** SEM 扣费记录 `ods_walmart_sem_billing_records`（`sem_ads/models.py:45-75`，唯一 `(source_account_ref, store_id, invoice_at)` :50-52；`amount`:67、`kind`:68、`invoice_date`:64、`invoice_at`:63、`currency_code`:69、`status`:70）。
- **为什么是需决策**：页面的一行是「**时间 × 店铺**」的动态聚合（`granularity=day|week|month|year` 由 `date_trunc` 生成，service.py:66-69）；不是固定表的单行键；「账单数」与「接口数」是两种来源、差额是派生；`SOURCE_REF='primary'`（service.py:42）。要进 studio 必须选一个固定行（例如 `ods_walmart_sem_billing_records` 的 `invoice_at` 行）并决定「账单数（bill）还是接口数（api）」为条件字段。属负责人数据源决策。
- **候选字段（未定）**：`bill_charge`/`bill_refund`/`bill_net`/`api_charge`/`api_refund`/`charge_diff`/`refund_diff`（都需按所选粒度算）；不能直接照抄页面聚合结果当 DATA 字段（每行没有这些列）。

### 4.4 `ads_keyword_library` — 词库（需数据源决策）

- **路由/组件**：`routes.tsx:208-209` → `KeywordLibraryPage`（import 33）；`frontend/src/pages/ads/keyword-library/KeywordLibraryPage.tsx:17` 从 `@/api/keywordPlanningV11Api` 引入 `listGlobalKeywordLibrary, listKeywordLibrary, ...`；`frontend/src/api/keywordPlanningV11Api.ts` 的 `API='/api/v1/keyword-planning'`。
- **后端 API**：`GET /api/v1/keyword-planning/library` — `backend/app/modules/keyword_planning/library_routes.py:113-...`（`list_global_library` 在 :114）；**要求权限 `page:ai-center:keyword-launch:view`（:120）**，不是本页的 `page:ads:keyword-library:view`（navigation 默认推导）。**权限口径冲突待决**。
- **来源表/模型**：`biz_sku_keyword`、`dim_kw_term`、`biz_kw_source_event`、`biz_kw_market_observation`（`library_routes.py:23-30` import）；`AiKwAnalysisRun`、`AiKwRunKeyword` 等（同 import）——词条级（term）而非业务事件；页面返回 `GlobalLibraryItem`（`library_routes.py:67-74`：keyword、translation、sku_count、associations、source_kinds）。
- **为什么是需决策**：词是「文本型」而非数值/枚举的单一业务对象；候选条件只有 `sku_count/source_count/observation_count/latest_score` 这类聚合；数据源是 keyword-planning v11（`docs/api/keyword-planning-v11.md` 状态注明「未部署、未批准正式投放」），与通知规则的对象粒度不同。**另有矛盾**：`docs/frontend/PAGE_REGISTRY.md:17` 写 `ads_keyword_library` 是 `testing / mock_only`「无真实API / 内存mock」，但代码实际 import `keywordPlanningV11Api`（真实 API 存在）。以代码为准，文档待更新；是否用该 API 做通知源需负责人决定。
- **候选字段（未定）**：`sku_count`（该词关联 SKU 数，数值）、`source_kinds`（来源类别，多值）等；不作为本轮可接入字段。

### 4.5 `ads_campaigns` — 广告活动（需数据源决策，页面目前 mock-only）

- **路由/组件**：`routes.tsx:210-211` → `AdsCampaignsPage`（import 28）；组件 `frontend/src/pages/ads/campaigns/AdsCampaignsPage.tsx:1-47` 三个 tab：`DeliveryManagementTab`、`AdsReportsTab`、`SystemCapabilitiesTab`。
- **页面现状（关键证据）**：三个 tab 都从 `adsCampaignMockData` 取数——`DeliveryManagementTab.tsx:58`、`AdsReportsTab.tsx:10`、`SystemCapabilitiesTab.tsx:7` 的 import；`adsCampaignMockData.ts` 的 `campaignRows` 是硬编码数组（`:1-40` 起）；在 `frontend/src/pages/ads/campaigns` 下（排除备份文件与 test）**没有任何 `backendRequest`/`fetch`/`/api/` 调用**。→ **页面本身没有真实列表数据，不能按页面现状说可接入**。
- **底层真实候选表（只能作为决策输入，不能直接编字段）**：`fact_walmart_ad_item_sp_daily`（`data_pages/models.py:592-651`：`business_date_la`:609、`source_account_ref`:616、`store_id`:618、`item_id`:619、`msku`:620、`campaign_id`:621、`ad_group_id`:622、`ad_spend_amount`:626、`attributed_sales_amount`:628、`attributed_orders`:630、`attributed_units`:631、`num_ads_clicks`:635、`num_ads_shown`:636、`acos`:637、`roas`:638、`cpc`:639、`ctr`:640、`cvr`:641；唯一键是 `(business_date_la, source_account_ref, advertiser_id, source_line_hash)` :597-599，**不是业务键**，需要聚合/决策）；`gov_walmart_ad_daily_coverage`（:569-589）。→ 是否接、怎么定行键，由 t2 决策。
- **待决问题**：页面 mock-only，`ADS 三 tab` 的数据无 API 接；底层事实表有 SP 级，但也含 sb/sv（`ad_type` Check :596），行哈希唯一非业务键。→ 需数据源决策；不在第一批。

---

## 5. 不适用 21 页：逐页证据（不得硬接）

**统一证据（21 页全部适用）**：
- `frontend/src/router/routes.tsx` 的 `renderPage` 是 `page.key === ... ? (<Component/>) : ... : <ComingSoonPage page={page} />`（`:184-257`）。这 21 个 page_key 在 `:184-255` 中**没有任何分支** → 必落 `:256-257` 的 `ComingSoonPage`。
- `frontend/src/pages/ComingSoonPage.tsx:1` 的 docstring：「single no-API placeholder for navigation pages that are not ready」；`:14` description：「当前仅提供页面结构，尚未接入业务功能」；`:19` subTitle：「此页面暂不请求业务数据，也不提供业务操作」。
- 这些页**不在 `studio_sources.DATA` / `QUERIES` / `SCOPES`**（§1.2），无真实列表数据可引；`navigation.status` 都是默认 `planned`。
- 因此结论一律「**不适用**」：不写 DATA 字段、不写 QUERIES、不造字段、不硬接。

| 编号 | page_key | 中文标题 | 组 | nav:行 | 为什么会判不适用（证据） | 类别 |
|---|---|---|---|---|---|---:|
| N-01 | `products_claim_center` | 认领中心 | products | 165 | routes.tsx 无分支→ComingSoonPage（:256-257） | ComingSoon 占位 |
| N-02 | `products_lifecycle` | 产品生命周期 | products | 168 | 同上 | ComingSoon 占位（汇总类） |
| N-03 | `products_grade` | 产品等级 | products | 169 | 同上 | ComingSoon 占位（汇总类） |
| N-04 | `sales_review_dashboard` | Review看板 | sales | 184 | 同上 | ComingSoon 占位（看板汇总） |
| N-05 | `sales_restock_suggestion` | 补货建议 | sales | 185 | 同上 | ComingSoon 占位 |
| N-06 | `sales_shipping_plan` | 发货计划 | sales | 186 | 同上 | ComingSoon 占位 |
| N-07 | `sales_trend` | 销售趋势 | sales | 187 | 同上 | ComingSoon 占位（趋势汇总） |
| N-08 | `warehouse_inventory_detail` | 库存明细 | warehouse | 190 | 同上 | ComingSoon 占位 |
| N-09 | `warehouse_storage_fee` | 仓储费 | warehouse | 193 | 同上 | ComingSoon 占位 |
| N-10 | `warehouse_inbound_transport` | 入库运输 | warehouse | 194 | 同上 | ComingSoon 占位 |
| N-11 | `warehouse_removal_disposal` | 移除/弃置 | warehouse | 195 | 同上 | ComingSoon 占位 |
| N-12 | `warehouse_pmc_dashboard` | PMC看板 | warehouse | 196 | 同上 | ComingSoon 占位（看板汇总） |
| N-13 | `warehouse_inbound_difference` | 入库差异 | warehouse | 197 | 同上 | ComingSoon 占位 |
| N-14 | `warehouse_inventory_age` | 库存库龄 | warehouse | 198 | 同上 | ComingSoon 占位 |
| N-15 | `ads_overview` | 广告总览 | ads | 215 | 同上 | ComingSoon 占位（汇总） |
| N-16 | `ads_keyword_rank` | 关键词排名 | ads | 218 | 同上 | ComingSoon 占位 |
| N-17 | `ads_negative_keywords` | 否定关键词 | ads | 219 | 同上 | ComingSoon 占位 |
| N-18 | `ads_search_terms` | 搜索词 | ads | 220 | 同上 | ComingSoon 占位 |
| N-19 | `ads_ai_optimization_log` | AI优化记录 | ads | 221 | 同上 | ComingSoon 占位（日志类） |
| N-20 | `ads_bid_adjustment_log` | 调价记录 | ads | 222 | 同上 | ComingSoon 占位（日志类） |
| N-21 | `ads_operation_log` | 操作日志 | ads | 223 | 同上 | ComingSoon 占位（日志类） |

> 注：其中相当一部分从名字看是「汇总 / 日志 / 看板」（如 ads_overview、sales_trend、warehouse_pmc_dashboard、ads_*_log 等）——即便未来有数据，按现有通知规则「一行一个可通知业务对象」的模型，汇总/日志也不是可通知对象（不列入本轮）。本轮的直接证据是它们都还是 ComingSoon 占位，无任何列表 API。
> **不得**从这些页面的名字/标题推断字段并写进 DATA；**不得**把「被并入 sales 的 warehouse 占位页」误当 sales 的 7 页之一。

---

## 6. 第一批接入建议、优先级与「不建议接入」清单

### 6.1 第一批（建议本轮批准实施）——4 页（§3 已给完整字段）

| 优先级 | page | 组 | 来源 | 建议理由 |
|---|---|---|---|---:|
| P0 | `ads_sem_campaigns` | ads | `ods_walmart_sem_performance_daily` | 单表单行唯一键（4 列）、数值指标齐全（展示/点击/花费/销售额/CTR/ROAS），同源，`missing_since` 有明确缺失语义；广告花费异常是高价值通知场景。 |
| P0 | `sales_review_accelerator` | sales | `ods_walmart_review_accelerator_snapshots` | 单表快照，4 列唯一键（快照日×店×品）、`reviews_collected` 数值 + `status` 枚举；同源；指标解释清楚。 |
| P1 | `products_new_product_analysis` | products | `biz_new_product_performance_current`+registry | 新品表现的核心数值（score/sales / ad_spend / acos / profit / roi / return 等）是同库里现成 current 表，行键 = registry。 |
| P1 | `products_launch_tracking` | products | `biz_new_product_tracking_current`+registry | 打品跟踪的累计指标、final_result 枚举；与 3.3 同一 registry 一套键，可一起做。 |

**为什么不是别的**：仓库组没有候选（只余占位，见 §1.2/§5）；5 个需数据源决策的页面必须先过负责人；21 个不适用不能接。

### 6.2 优先级排序（本轮建议次序）

1. **P0（先做，即第一批核心）**：`ads_sem_campaigns`、`sales_review_accelerator` → 单表、无 join、字段数量少、语义清晰、可第一批直接照 §3 落 DATA/QUERIES。
2. **P1（同批、可在 P0 之后）**：`products_new_product_analysis`、`products_launch_tracking` → 需要 registry join（`biz_new_product_registry` → `biz_new_product_*_current`），字段多但同源。
3. **P2（本轮不建议，转数据源决策）**：`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns`。
4. **不适用**：21 页（§5）不列入任何批次。

### 6.3 「不建议接入」清单（本轮不得加入 DATA）

- **5 需数据源决策**：`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns` —— 未获负责人数据源决策前不得实现。
- **21 不适用**：§5 的 N-01…N-21。
- **已覆盖 6**：不重复改（本轮不新增字段）。
- **不得只凭页面名称 / 文案 / mock 数据**（如 `adsCampaignMockData.ts`）造字段。

---

## 7. 编号需求（R-01 …）与可复现验收示例

> 需求是给后续实现（t3）与评审（t4/t5）的「必须」。本轮 t1 只写文档，不实现。每条都能用 §7.2 的 AC 或命令复核。

### 7.1 编号需求清单

| 编号 | 需求 | 可复现验收标准 |
|---|---|---|
| R-01 | **只读与边界**：本轮 t1 只交付本文档；不得改 `backend/`、`frontend/`、`old-system/` 代码或测试；不新建表/迁移、不连数据库/生产、不写 .env。 | 相对本轮开工前快照：新增文件只应出现 `docs/delivery/notification-studio-four-groups-coverage-requirements.md`；无其它由本轮任务新增/修改的代码文件（工作区既有上一轮改动不属本轮）。 |
| R-02 | **全量 36 页台账**：§2 的 4 张表覆盖 4 组 36 个 page_key（products 9、sales 7、ads 11、warehouse 9），每行带 page_key、中文标题、菜单组、path、nav 行、status、路由实现状态（routes.tsx 行或 ComingSoon 占位）、是否 DATA、结论、权限键。 | 用脚本抽 §2.1-2.4 的 `page_key` 列：36 个不重复值；与 `grep page('(products|sales|ads|warehouse)' navigation.ts` 的 36 个 key 完全相等；组内计数 9/7/11/9；`DATA=是` 6、可接入4、需决策5、不适用21、已覆盖6 求和 36。 |
| R-03 | **逐页证据**：可接入/需决策页逐页有 来源表/模型/API 的 `文件:行`、行粒度与唯一键、时间字段、可条件字段、scope、权限；不适用页逐页有“无分支→ComingSoonPage”的证据并明确「不适用」。不得只给结论不给证据。 | 抽查任一结论：§3 每页都有三项以上 `文件:行`（含 model 列）；§5 的 21 行都含 `routes.tsx` / ComingSoon；全文 `不适用` 行无 `DATA` 字段提议。 |
| R-04 | **6 vs 30 差距**：报告明确 6 已覆盖（各点名：products_product_management、products_listing_management、sales_daily_sales、sales_order_profit、warehouse_inventory_alert、warehouse_wfs_fee_alert）+30 未覆盖（4 可接入/5 需决策/21 不适用）；说明 `DATA` 只有 8 key（其余 2 个不在四组）。 | §1.2 总览求和 = 36；§1.4 点名 6 页；`grep` 检查 4 个类别的 page_key 列表互相无交集。 |
| R-05 | **第一批仅 4 页**：本轮可接入 = `ads_sem_campaigns`、`sales_review_accelerator`、`products_new_product_analysis`、`products_launch_tracking`（P0×2+P1×2），不得把 5 需决策或 21 不适用写为可接入；不得把 mock-only 的 ads_campaigns 当可接入。 | §3/§6 名单一致；`grep` `可接入` 行不出现 `ads_campaigns`/`products_clearance_center` 等；§5 的 21 个 key 不在 §3。 |
| R-06 | **可接入页的字段台账**：§3 每页列「建议字段：键 / 中文标签 / 类型 / 单位 / 枚举 / 来源列」，每项都有 `文件:行`（模型列或同表算式）；数值/派生/枚举分类明确；同页中文标签无重复；不能造源表没有的列；`sample/initial/op` 仅 UI 演示。 | 对 §3 每个字段：在 `studio_sources.DATA`/model 的列名能找到来源列；来源列名出现在对应 model 文件（`grep` 命中）；同一页 label 去重；`random` 抽样 `score` 来源列确实 `new_products/models.py:220` 等。 |
| R-07 | **数据质量/缺失语义**：明文写 NULL→None→`evaluate` None→`collect` `MISSING_FACTS`（`studio_runtime.py:353-356`），不得 coerce 0；写 `missing_since IS NOT NULL` 排除；写 0 分母→NULL（ctr/roas）。 | 报告每页有「缺失语义」段；引用 `studio_sources.evaluate` 的 None 行为；AC-13 `evaluate(spec,{}) is None`。 |
| R-08 | **同源/查询列**：每可接入页明确「是否同源=是」+来源表 + 「查询所需列」列表（含 obj/label/observed 三契约列 + store_id/store_name 等 scope 列 + 字段来源列）。 | §3 每页有 `是否同源` 与 `查询所需列`；「查询所需列」列名与 model 的列名一致；引 `scoped_source` 的硬契约（`studio_runtime.py:248-275`）。 |
| R-09 | **权限/scope**：每页写清 `page:...:view` 权限、导出权限、后端 `require_super_admin`/`require_permission` 的引用；写 scope 建议（`store` / `store,sku`）与「owner/sku 留待 t2」。 | §3 每页有权限/`scope` 行及 file:line；与 `sem_ads/router.py:40,161`、`review_accelerator/export.py:15`、`new_products/permissions.py:3-4` 一致。 |
| R-10 | **需数据源决策 5 页**：逐页写候选来源、阻塞/待决问题与证据，明确写「待负责人决策、不属本轮实现」；不得标为可接入；不得给出可直接照抄的最终 DATA 字段表。 | §4 五页齐全；有「需数据源决策」字样；含 `文件:行`（如 `woocommerce_products/models.py:39-97`、`data_pages/models.py:592-651`）。 |
| R-11 | **不适用 21 页**：逐页列 N-01…N-21 并引 `routes.tsx` 无分支→`ComingSoonPage`（:256-257）+ `ComingSoonPage.tsx:19`。不得为它们造字段。 | §5 表 21 行；21 个 page_key 不在 §3/§4；`grep` `ComingSoon` 21 次以上；无 `DATA[` 提及这些 key。 |
| R-12 | **第一批优先级 + 不建议接入清单**：§6 有 P0/P1 排序和 4 页的「第一批」表；明确列出 5 需决策+21 不适用+6 已覆盖不重复=32 页不在本轮。 | §6.1 表格 4 行；§6.3 名单齐全；无第二份冲突名单。 |
| R-13 | **下一阶段（t3）DATA 形状**：新增 4 个 page key 时 `DATA` 的 key **追加**在现有 8 个 key 之后（保持插入序，TITLES zip 用同序）、`QUERIES` 同 key 同增、`SCOPES` 对应新增、`studio_runtime.TITLES` 按数据源顺序追 4 个中文标题（`ads_sem_campaigns`→「SEM 广告活动」、`sales_review_accelerator`→「评价加速器」、`products_new_product_analysis`→「新品表现」、`products_launch_tracking`→「打品跟踪」），不得改既有 8 个 key 的顺序/字段/8页属性。 | `len(DATA) == 12` 且 `set(DATA)==set(QUERIES)`；`list(DATA)[:8]` = 原 8 个；原 124 字段的 metadata 字节不变；`len(TITLES)==12`；`zip(DATA,TITLES,strict=True)` 不报错。 |
| R-14 | **下一阶段（t3）必须同步改的测试/文档**：`test_studio.py:44` 的 `len(DATA)==8`、`:753-755` 的 8 页计数断言需按新总量更新；新增 4 页的 catalog+`evaluate` 用例；文档更新 `docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`、实现报告 `docs/delivery/notification-studio-four-groups-coverage-implementation.md`。 | 实现后 `pytest tests/modules/notification_rules/test_studio.py` exit 0（既有 passed≥13+新增）；ruff check/format exit 0；`npx vitest run src/pages/settings/NotificationStudio.test.tsx`、`npm run build` 通过；四份文档有本轮说明。 |
| R-15 | **不得越界**：不得改 `old-system/`；不得新增 Alembic 迁移/表/索引；不得改 `.env`/密钥；不得调外部 API/连生产；不得改 `frontend/src/config/navigation.ts`（page_key 不变量）、`studio_api.py` 的返回协议、`evaluate/OPS/Condition` 的类型扩展；不得改上面白名单以外的文件；不得把 §4/§5 页写进 DATA；不得编造字段。 | `git diff --name-only` ⊆ §8 白名单；`git diff old-system` 空；无 `backend/alembic/versions/*` 新文件；无 `.env`；`grep` 新 DATA key ⊆ 4 页建议字段。 |
| R-16 | **可复现验收示例**：§7.2 AC 表每条有 page / 新键 / 条件 / 合成 row / `evaluate` 期望（True/False/None），并给出可直接复制的最小 pytest 断言。 | 复跑 §7.2 的 Python（用 `studio_sources.Spec` + `evaluate`）: 期望一致；负例 `not_a_field` 抛 `ValueError("invalid page field")`。 |
| R-17 | **可追溯**：实现报告（t3）需引用本文件 §3 每个字段的 来源列 与 §4 的决策点；保留 `file:line` 引用；保留 §1.2 的数字。 | 实现报告有 `Files changed`/`Commands run`/`Tests run`/`Risk check`/`Acceptance checklist`（AGENTS.md §17 格式）；引用 t1 行号。 |
| R-18 | **本轮不实施**：t1 不写任何 `backend/`/`frontend/` 代码/测试；不宣称任何数据源已接入；本文状态=需求规格（待评审）不是批准。 | 相对本轮开工前快照：唯一新增文件 = 本文件；无其它由本轮产生的 tracked 文件变更。 |

### 7.2 可复现验收示例（AC）

**统一复现（只读，不落库）**：
1. 静态读取：`from app.modules.notification_rules.studio_sources import DATA, Spec, evaluate`（cwd=backend 的 `.venv`；无需 DB）。
2. 对每个 AC，用 `Spec.model_validate({...必填字段..., "k": "<page_key>", "conditions":[{"key":"<field>","op":"<op>","value":<v>}]})` → `evaluate(spec, "<合成row>")` 期望如下。
3. 每条 AC 的「数据来源列」应能在 `studio_sources.QUERIES.get(page)` 的 SELECT 里找到（实现后）或在 `§3 的字段表` 找到（本轮）。

| AC | 页面(page_key) | 字段（建议新键） | 条件（op / value） | 合成 row | evaluate 期望 |
|---|---|---|---|---|---|
| AC-01 | ads_sem_campaigns | `impressions` | 大于 / 1000 | `{"impressions":1200}`；`{"impressions":800}`；`{}` | True；False；None |
| AC-02 | ads_sem_campaigns | `ad_spend` | 大于 / 100 | `{"ad_spend":150}`；`{"ad_spend":20}` | True；False |
| AC-03 | ads_sem_campaigns | `ctr` | 小于 / 1 | `{"ctr":0.5}`；`{"ctr":1.2}` | True；False |
| AC-04 | ads_sem_campaigns | `roas` | 小于 / 2 | `{"roas":1.5}`；`{"roas":3.0}` | True；False |
| AC-05 | sales_review_accelerator | `reviews_collected` | 大于 / 10 | `{"reviews_collected":12}`；`{"reviews_collected":3}`；`{}` | True；False；None |
| AC-06 | sales_review_accelerator | `status` | 属于 / ["报名中"] | `{"status":"ENROLLED"}`；`{"status":"EXPIRED"}` | True；False |
| AC-07 | products_new_product_analysis | `score` | 小于 / 60 | `{"score":55}`；`{"score":80}` | True；False |
| AC-08 | products_new_product_analysis | `acos_pct` | 大于 / 30 | `{"acos_pct":35}`；`{"acos_pct":10}` | True；False |
| AC-09 | products_new_product_analysis | `profit_margin_pct` | 小于 / 10 | `{"profit_margin_pct":5}`；`{"profit_margin_pct":15}` | True；False |
| AC-10 | products_launch_tracking | `cumulative_sales_units` | 大于 / 100 | `{"cumulative_sales_units":150}`；`{"cumulative_sales_units":50}` | True；False |
| AC-11 | products_launch_tracking | `final_result` | 属于 / ["打品成功"] | `{"final_result":"打品成功"}`；`{"final_result":"打品失败"}` | True；False |
| AC-12 | 任意页 | 不存在键 `not_a_field` | — | — | `ValueError: invalid page field`（负例） |
| AC-13 | ads_sem_campaigns | `impressions` | 大于 / 1000，空 row | `{}` | None → `MISSING_FACTS`（不得 False/0） |

**可复制的最小断言（pytest 风格；不含 DB）**：

```python
from app.modules.notification_rules.studio_sources import DATA, Spec, evaluate

# 实现后（t3 完成后）应成立：
assert "ads_sem_campaigns" in DATA and "sales_review_accelerator" in DATA
assert len(DATA["ads_sem_campaigns"]) == 6            # 6 个建议字段
assert DATA["ads_sem_campaigns"]["impressions"].label == "展示"
assert DATA["ads_sem_campaigns"]["ctr"].unit == "%"
assert DATA["sales_review_accelerator"]["status"].choices.get("ENROLLED") == "报名中"

# 现在（只读快照）也应可做的纯逻辑断言（用现有 DATA 其它页的既有字段）：
s = Spec.model_validate(dict(rule(), k="ads_sem_campaigns",
        conditions=[dict(key="impressions", op="大于", value=1000)]))
assert evaluate(s, {"impressions": 1200}) is True
assert evaluate(s, {"impressions": 800}) is False
assert evaluate(s, {}) is None
```

> `rule()` 是 `backend/tests/modules/notification_rules/test_studio.py:24-40` 的既有 helper；复用它时只改 `k` 和 `conditions` 等字段。`evaluate` 对枚举 `choices` 的 label 查找在 `studio_sources.py:431-433`：`status` 源 raw 是 `ENROLLED`、`choices` 的 value 是显示值「报名中」。

**可复现的「接口=前端」闭环**：`GET /api/business-rules/notification-studio` 的 `data.pages[k]` 语义由 `studio_api.py:189` 的 `pages=DATA` 直给；前端 `NotificationStudio.tsx:396` 的 `data.pages[p.key]` 过滤会自动多出新 page；`:414 fields(key)=Object.keys(data.pages[key])` 自动多出新字段。无需改前端字段清单（无前端新增代码是本轮的推荐，见 §8）。若想离线复现：`frontend/src/pages/settings/NotificationStudio.test.tsx` 的 `data.pages` mock 里加入 §3 的字段即可断言（该文件是测试，非本轮白名单；本轮不动）。

---

## 8. 本轮拟改文件白名单与边界

### 8.1 本轮 t1（只读审计）实际改动

| 文件 | 动作 | 说明 |
|---|---|---|
| `docs/delivery/notification-studio-four-groups-coverage-requirements.md` | 新增（唯一） | 本文档 |

**本轮未改**：`backend/`、`frontend/`、`old-system/`、任何测试；未跑应用、未连 DB、未调外部 API、未改 `.env`、未用外部 Skill、未改团队状态（`.agent-teams/…` 仅只读诊断，团队状态只用 agent_teams_* 工具）。

### 8.2 下一阶段（t3 实现）建议白名单（按 t2 决策批准后；不在本轮执行）

| 顺位 | 文件 | 允许的改动 | 备注 |
|---|---|---|---:|
| 必改 | `backend/app/modules/notification_rules/studio_sources.py` | 在 `DATA`/`QUERIES`/`SCOPES` 追加 §3 的 4 页（仅建议字段）；不改既有 8 页的 124 字段与顺序 | 唯一生产代码改动点（R-13/R-15） |
| 必改 | `backend/app/modules/notification_rules/studio_runtime.py` | 只改 `TITLES`（同序追加 4 个标题）；不改 `scoped_source`/`collect`/`render` 行为 | `zip(DATA,TITLES,strict=True)` 必须等长同序 |
| 必改 | `backend/tests/modules/notification_rules/test_studio.py` | 更新 `len(DATA)==8` 断言（:44、:753-755）+ 增补 4 页 catalog/evaluate 用例 | 不得删既有用例 |
| 必改文档 | `docs/api/notification-studio.md` | 新增 4 页数据源说明与字段示例 | 见 §8.3 |
| 必改文档 | `docs/data-sources/decisions/notification-studio.md` | 追加本轮《接口数据源决策》条目（t2 的 decision 文件单独） | 不冒称已批准 |
| 必改文档 | `frontend/public/help/notification-studio.html` | 用户 SOP：新增 4 页可用 | 与 SOP 同文件 |
| 必改交付 | `docs/delivery/notification-studio-four-groups-coverage-implementation.md`（新） | t3 实施报告（AGENTS.md §17 格式） | 不在本轮写 |
| 可选 | `frontend/src/pages/settings/NotificationStudio.test.tsx` | 若需前端断言新页/新字段（不强制） | 不改 `NotificationStudio.tsx` 字段来源 |

**本轮「不建议改」**：`frontend/src/config/navigation.ts`（page_key/权限不变量）、`frontend/src/api/notificationStudio.ts`（类型已泛型）、`frontend/src/pages/settings/NotificationStudio.tsx`（能自动显示，不需改）、`studio_api.py`（`pages=DATA` 已够）、`studio_runtime.py` 除 TITLES 之外。**不得**新增任何表、迁移、接口、新权限、新队列、新状态机。

### 8.3 需同步的文档（下一阶段）

| 文档 | 要写什么 | 验收 |
|---|---|---|
| `docs/api/notification-studio.md` | `pages` 字段目录以 GET 返回的 data.pages 为准（`studio_api.py:189`）；本轮新增 4 页与 §3 字段；标注 sample 非阈值 | 写明「字段不前端硬编码，来自 DATA」 |
| `docs/data-sources/decisions/notification-studio.md` | 2026-12-24 四组覆盖条目：仅 §3 的 4 页可接入、5 需决策、21 不适用；无新表、无迁移；引用本文 §1.2/§3 | 新增日期段存在、引用 t1 行号；不写「已批准」 |
| `frontend/public/help/notification-studio.html` | 新页面在「数据源页面」下拉中出现；可用字段以页面为准 | 有说明段落 |
| `docs/delivery/notification-studio-four-groups-coverage-implementation.md` | t3 报告：Done/Files changed/Commands run/Tests run/Context docs/Risk check（是否改 old-system、是否连 DB、是否改 .env、是否调外部 API、是否影响权限、是否影响迁移、是否用外部 Skill）/Acceptance checklist/Next step | 按 AGENTS.md §17 格式 |

### 8.4 不得越过的硬边界

- **不得改 `old-system/`**（AGENTS.md §2/§4）：不读改、不格式化、不复制。
- **不得改生产代码/测试（t1）**：本轮只写本文档。
- **无数据库迁移**：不得新增 `backend/alembic/versions/*`、不得建表/改列/改索引、不改 `ops_notice_*` 结构；不连数据库/生产、不调外部 API、不写 `.env`/密钥、不部署。
- **不得改既有 6 页/124 字段**（本轮范围：只讨论未覆盖的 30 页；已覆盖 6 页不重复）。
- **不得扩 Spec 类型/OPS**（`Condition.value`、`OPS`、`evaluate` 的分类）；文本/日期列不做条件（本轮只数值/枚举）。
- **不得改 output 协议**：`Studio.pages` 的 `dict[str,dict[str,Parameter]]` 与 `Studio.scopes` 结构不变（studio_api:33-42）。
- **不得把 §4/§5 的页写入 DATA**；不得用页面名/文案/mock 当 schema；不得为占位/无数据页编字段；不得给需决策页写可直接照抄的字段表。
- **不得动其它 t2–t6 的交付物**、不得改 `.agent-teams/`（只读诊断；团队状态只通过 agent_teams_* 工具维护）。

---

## 9. 风险、待确认与未验证项

### 9.1 待负责人 / t2 数据源决策的问题（不是本轮实现项）

| 编号 | 事项 | 证据 | 建议 |
|---|---|---|---|
| D-01 | **woocommerce 账号边界**：`dim_woocommerce_products` 无 `source_account_ref` 列；Woo 账号 ref 是 `woo:<UUID>`（`woocommerce_products/task_center.py:63-72`）与 studio `Spec.account`（gov_integration_sync_configs）不同体系。 | §4.1；`woocommerce_products/models.py:39-97`、`permissions.py:23` | 由 t2/负责人决定：是否把 `woo:` ref 视作 account；如可，给出 `scoped_source` 的 store 映射。 |
| D-02 | **清货中心**：页面主列是内存风险评分（`clearance/service.py`、`rules.py`），不是落表列；只取 mart_listing_management_current 会同 Listing 重复。 | §4.2；`clearance/router.py:168-202`、`clearance/service.py:639,648` | 决定要不要将风险/售罄等派生值定为数据源；本轮不做。 |
| D-03 | **SEM 账单**：`bill_*`+`api_*` 双来源、按 `granularity` 动态聚合，没有固定单行键；`SOURCE_REF='primary'`。 | §4.3；`sem_ads/service.py:42,150-...`、`sem_ads/models.py:45-75` | 决定用哪个自然行（如 invoice 行）、以账单还是接口数为条件字段。 |
| D-04 | **词库**：keyword-planning v11 权限点 `page:ai-center:keyword-launch:view`（`library_routes.py:120`）≠ 本页 `page:ads:keyword-library:view`；v11 文档写「未部署、未批准正式投放」；`PAGE_REGISTRY.md:17` 又说 mock_only（代码已 import real API）。 | §4.4 | 由负责人定：是否把词库作为通知数据源；权限/文档口径先对齐。 |
| D-05 | **广告活动**：页面 3 个 tab 全用 `adsCampaignMockData`（mock-only，无 API）；底层 `fact_walmart_ad_item_sp_daily` 的唯一键含 `source_line_hash`（非业务键），且含 sp/sb/sv 的 ad_type。 | §4.5；`adsCampaignMockData.ts`、`data_pages/models.py:592-651` | 由负责人定：是否基于该事实表另立广告数据源决策；本轮不得按 mock 造字段。 |
| D-06 | **新产品的只读库**：`NEW_PRODUCTS_READ_DATABASE_URL` 若显式配置，是独立只读连接（且禁止与写库同目标，`read_source.py:61-69`）；`studio_runtime.collect` 用主 `get_session_factory()`。 | §3.3/§3.4、`new_products/read_source.py:34-70` | 若生产配置了独立读库，需确认 new_product 表在主库也可读（或在 t2 决定如何同库）；未确认前不要把 3.3/3.4 当无风险。 |
| D-07 | **`warehouse_inventory_alert` 无自有组件**：在 DATA 中且已覆盖，但 `routes.tsx` 无分支（ComingSoon）；上一轮已据 `docs/data-sources/decisions/notification-studio.md:10` 用 Listing 同粒度快照。 | §1.4、`routes.tsx:256-257`；`studio_sources.py:311-314` | 不重复改；文档反复提示「不是新页面」；不计入 30 个未覆盖。 |

### 9.2 风险与未验证项

- **未执行验证**：本文件是只读文档，未运行 pytest/vitest/build；未连 DB 实测。行号按 2026-12-24 快照。t3 必须按 §7.2 AC 实测、t4 复跑。
- **行号漂移**：引用行号可能随未来 edit 变动，请以符号名（`DATA`/`QUERIES`/`SCOPES`/`TITLES`/`scoped_source`/`evaluate`）定位。
- **sample/initial/op 是演示值**：同既有 `num()` 的 5/3 一样，不是业务审批阈值（`docs/data-sources/decisions/notification-studio.md:2`）。上线阈值业务确认。
- **派生算式依赖**：`ctr` 的 0 分母、`roas` 的 0 分母返回 NULL 必须保 NULL（不要 0）；`round(... )` 是建议写法，最终同 t2 决策。`reviews_collected` 的 `date_range` 窗口（7DAYS/30DAYS）必须核对后才称「近7天」。
- **新产品的跨表**：biz_new_product registry/current 是同一业务库的 current 表；字段含义（score 等）来自模型列名，实际口径以 `new_products/service.py`、`evaluation` 文档为准；不要用 `rule_version_id`、`data_coverage_json` 之类审计 JSON 当条件。
- **不适用页的诱饵**：有些占位页名像「库存明细、仓储费、入库运输」等，不能因为存在同名的 finance/wfs 表就当成该页数据（它们不在 DATA，routes 没分支）；**不接**。
- **未覆盖 30 中可接入只有 4 页**：本轮若批准范围仅 4 页，实现后覆盖率 = 10/36（按是否在 DATA），仍剩 26 未覆盖（5 需决策+21 不适用）。不要宣称「全部补齐」。
- **未验证的 UI**：`NotificationStudio.tsx:393-398` 的过滤会自动多出新页，但当前未跑浏览器；t4 需确认 sort/页签等（无新增 UI code 建议）。

### 9.3 复核指引（给 reviewer / verifier）

1. **数**：§1.2 表逐列求和 = 36（9/7/11/9），已覆盖 6、可接入 4、需决策 5、不适用 21；§2 的 4 个表 36 个 page_key 与 `navigation.ts` 的四个 groupKey page 集合完全相等。
2. **证据抽查**：随便抽 §3 的一个字段（如 `ads_sem_campaigns.impressions`）→ `sem_ads/models.py:105` 有 `impressions`；`sem_ads/service.py:308-309` 有 `source_account_ref=:account` 与 `missing_since IS NULL`；`sem_ads/router.py:152-203` 是 GET。`sales_review_accelerator.status`→`settlement_profit/models.py:331` + `review_accelerator/export.py:19-25`。
3. **不得硬接**：§5 的 21 个 N-xx 都不能在 §3/§4 的候选名单；`ads_campaigns` 只能出现在需决策（§4.5），不能出现在 §3；`products_clearance_center` 只在 §4。
4. **边界**：`git diff --name-only` 对本轮应为空（除未追踪新文档）；`git diff old-system` 空；无新 migration；`git status` 无新增代码。
5. **不能用 mock 当字段**：`adsCampaignMockData.ts` 的 `campaignRows` 不是数据源；`PAGE_REGISTRY.md:17` 对 ads_keyword_library 的 mock_only 说法与代码冲突（§4.4），以代码+API 为准并记录。
