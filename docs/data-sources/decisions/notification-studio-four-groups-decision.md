# 通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源接口数据源决策与接入规范（草案）

| 项 | 值 |
|---|---|
| 文档编号 | NSC-FG-DEC-001 |
| 任务 | t2 — 产品/销售/广告/仓库 菜单数据源：接口数据源决策与接入规范 |
| 团队 | notification-studio-menu-coverage-four-groups |
| 作者 | data-source-architect（接口数据源决策 / 接入规范） |
| 日期 | 2026-12-24 |
| 文档状态 | **草案 · 待负责人确认（待负责人决策）**（不是批准、不是实现授权） |
| 接口总体状态 | **BLOCKED_BY_OWNER_DECISION**（整份文档；因含 5 个 NEED_OWNER_DECISION 数据集） |
| 是否包含 NEED_OWNER_DECISION | **是**（5 页） |
| 负责人批准状态 | **待确认（未批准）** |
| 上游依据 | `docs/delivery/notification-studio-four-groups-coverage-requirements.md`（t1，下称 `t1:N` / `t1:N-M`） |
| 唯一交付 | `docs/data-sources/decisions/notification-studio-four-groups-decision.md`（本文件） |

> **引用约定**：`t1:N` / `t1:N-M` 指上表「上游依据」文件的第 N 行 / 第 N–M 行（2026-12-24 快照，共 561 行）。其它 `path:line` 是工作区文件行（同日快照）。行号可能随后续改代码漂移，请以符号名（`DATA` / `QUERIES` / `SCOPES` / `TITLES` / `scoped_source` / `collect` / `evaluate`）定位；t1 已声明同此口径（t1:37）。

## 0. 阅读摘要（结论先行）

- 本文件只做**数据源决策草案与接入规范**，不实施。**文档状态＝待负责人确认**，不是批准；负责人未确认前不得据此写 `DATA`/`QUERIES`/`SCOPES`/`TITLES` 或任何 backend 代码（t1:44 的「需数据源决策」定义；AGENTS.md §11.1 门禁）。
- 决策对象 = t1 全量审计 36 页中，**未覆盖的 9 个候选页**：**可接入 4 页**（§3）+ **需数据源决策 5 页**（§4）。**已覆盖 6 页不重复**（§7）；**不适用 21 页只列排除依据**（§6，不进任何 DATA）。
- **可接入（候选）4 页**：`ads_sem_campaigns`、`sales_review_accelerator`（P0）；`products_new_product_analysis`、`products_launch_tracking`（P1）。逐页给出 数据源 / 粒度唯一键 / 时间语义 / 字段目录（35 个候选字段） / scope / 权限 / 缺失语义 / 同源。**只是候选，待负责人确认**（t1:281-290）。
- **需数据源决策 5 页**：`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns` → 逐页列 候选来源 / 粒度候选 / 时间候选 / 候选字段（未定稿） / 阻塞项 D-01…D-05 → 结论 `NEED_OWNER_DECISION`，**不进第一批、不写 DATA**（t1:294-337）。
- **不适用 21 页**：全部 `routes.tsx` 无分支 → `ComingSoonPage`（t1:341-374）→ **不得硬接、不得造字段**。
- **复用的接入模式**：沿用现有 `studio_sources.DATA` / `QUERIES` / `SCOPES` 与 `studio_runtime.TITLES` + `evaluate` / `collect`，**默认 0 新表、0 迁移**（§5）。唯一条件性例外：新产品只读库 D-06（§5.7、§8.2）。
- **总体状态**：整份文档 `BLOCKED_BY_OWNER_DECISION` —— 因为含 5 个 `NEED_OWNER_DECISION` 页；若负责人只确认 §3 的 4 页候选，则这 4 页数据集可进入 PRP（`READY_FOR_PRP` 仍只允许进入 PRP 编写和审批，不等于批准实现，门禁 §5）。

### 0.1 结论分类（与 t1 三类定义一致）

| 本文件结论 | t1 定义 | 页数 | page_key | 处理 |
|---|---:|---:|---|---|
| **可接入（候选，待负责人确认）** | 可接入（t1:43） | 4 | `ads_sem_campaigns`、`sales_review_accelerator`、`products_new_product_analysis`、`products_launch_tracking` | §3 给出完整候选字段目录；负责人确认后进入 PRP |
| **需数据源决策 — NEED_OWNER_DECISION** | 需数据源决策（t1:44） | 5 | `products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns` | §4 只给候选与阻塞项，不给可直接照抄字段表 |
| **不适用** | 不适用（t1:45） | 21 | 见 §6 表（N-01…N-21） | §6 排除依据；不造字段 |
| 已覆盖｜不重复 | 已覆盖（t1:87） | 6 | `products_product_management`、`products_listing_management`、`sales_daily_sales`、`sales_order_profit`、`warehouse_inventory_alert`、`warehouse_wfs_fee_alert` | §7 只点名，不重复审计 |

合计 4 + 5 + 21 + 6 = 36（t1:60-66）。

## 1. 边界、状态与引用

### 1.1 本轮边界（只读决策，不改代码）

- 本文件是 t2 唯一交付，In scope 只有 `docs/data-sources/decisions/notification-studio-four-groups-decision.md`。**未改** `backend/`、`frontend/`、`old-system/`、测试、迁移；未连数据库、未访问生产、未调外部 API、未改 `.env`（与 t1 的只读口径一致 t1:37）。
- **不得**把本文件当授权：文档状态「待负责人确认」，负责人批准状态 = 待确认。「可接入（候选）」只是 t1 的审计分类，不等于负责人批准、不等于可进入实现。
- 本轮不新增任何 `DATA`/`QUERIES`/`SCOPES`/`TITLES` 条目；§3 的字段目录是给负责人确认与 t3 的**候选白名单**。
- 已覆盖 6 页（§7）不重复；不适用 21 页（§6）不进入决策。

### 1.2 门禁字段（按 docs/delivery/backend-data-source-decision-gate.md §6 模板）

| 字段 | 值 |
|---|---|
| 调查日期 | 2026-12-24 |
| 调查人 | data-source-architect（t2；基于 t1 coverage-analyst 的只读审计） |
| 目标 method/path | 不新增接口。决策对象 = 通知规则 `studio_sources` 的 `DATA`/`QUERIES`/`SCOPES` 注册表 + `studio_runtime.TITLES`（`studio_api.py:189-191` 的 `pages=DATA` 对外）；页面读取路径并列各页 §3。 |
| 业务用途 | 通知规则「数据源页面」可选的条件字段与消息字段（`NotificationStudio.tsx:414` 的 `fields(key)=Object.keys(data.pages[key])`，t1:77） |
| 接口总体状态 | **BLOCKED_BY_OWNER_DECISION**（整份文档；因 5 个 NEED_OWNER_DECISION） |
| 是否包含 NEED_OWNER_DECISION | 是（5 页） |
| 负责人批准状态 | **待确认** |
| 关联证据 | `docs/delivery/notification-studio-four-groups-coverage-requirements.md`（t1，561 行）；`backend/app/modules/notification_rules/studio_sources.py`；`studio_runtime.py`；各页 §3 引的 model/service/router |
| 决策文件路径 | `docs/data-sources/decisions/notification-studio-four-groups-decision.md` |
| 后续接口 PRP | 待创建（负责人确认前不得创建/进入） |

按页的接口总体状态建议：§3 的 4 页 = **可接入候选**（负责人确认后建议 `READY_FOR_PRP`，只进入 PRP 编写）；§4 的 5 页 = **`BLOCKED_BY_OWNER_DECISION` / `NEED_OWNER_DECISION`**，不得进入 PRP。

### 1.3 快照基线（复用对象的现状；来源 t1 §1.3）

| 项 | 现状快照 | 证据 |
|---|---|---:|
| `DATA` | 8 个 page_key，124 字段 | `studio_sources.py:42`；t1:72 |
| `QUERIES` | 与 DATA 同 8 key（`warehouse_inventory_alert` 复用 Listing） | `studio_sources.py:234-314`；t1:73 |
| `SCOPES` | 8 key，取值 ⊆ `store / owner / sku` | `studio_sources.py:331-340`；t1:74 |
| `TITLES` | `dict(zip(DATA, (…8 个中文标题…), strict=True))`，必须同序同数 | `studio_runtime.py:28-43`；t1:75 |
| 对外 API | `Studio(pages=DATA, scopes=SCOPES)`，pages 原样 | `studio_api.py:189,191`；t1:76 |
| 前端 | `data.pages[p.key]` 过滤 / `fields(key)=Object.keys(data.pages[key])` 自动可见 | `NotificationStudio.tsx:393-398,414`；t1:77 |
| 执行契约 | `scoped_source` → `collect` → `evaluate` | `studio_runtime.py:248-275,312-322,353-356`；`studio_sources.py:420-440`；t1:78-83 |

## 2. 决策总览（逐页 / 逐数据集）

### 2.1 可接入候选 4 页（待负责人确认；建议第一批）

| 优先级 | page_key | 中文标题 | 组 | 主来源表 | 候选字段数 | 建议 SCOPES | 结论 / 阻塞项 |
|---|---|---|---|---|---:|---|---|
| P0 | `ads_sem_campaigns` | SEM 广告活动 | ads | `ods_walmart_sem_performance_daily` | 6 | `["store"]` | 可接入候选；无硬阻塞，待负责人确认（§3.1） |
| P0 | `sales_review_accelerator` | 评价加速器 | sales | `ods_walmart_review_accelerator_snapshots` | 2 | `["store"]` | 可接入候选；无硬阻塞，待负责人确认（§3.2） |
| P1 | `products_new_product_analysis` | 新品表现 | products | `biz_new_product_performance_current` + `biz_new_product_registry` | 13 | `["store","sku"]` | 可接入候选；条件：D-06 只读库确认（§3.3） |
| P1 | `products_launch_tracking` | 打品跟踪 | products | `biz_new_product_tracking_current` + `biz_new_product_registry` | 14 | `["store","sku"]` | 可接入候选；条件：D-06 只读库确认（§3.4） |

合计候选字段 6 + 2 + 13 + 14 = **35**（t1:290）。优先级与 t1 §6.1 一致（t1:384-387、393-394）。

### 2.2 需数据源决策 5 页（`NEED_OWNER_DECISION`，不进第一批，不写 DATA）

| 编号 | page_key | 中文标题 | 组 | 候选来源（未定稿） | 阻塞编号 | 结论 |
|---|---|---|---|---|---|---:|
| D-01 | `products_woocommerce_product_management` | 独立站产品 | products | `dim_woocommerce_products` + `GET /api/woocommerce/products` | D-01 | **需数据源决策**（§4.1） |
| D-02 | `products_clearance_center` | 清货中心 | products | `mart_listing_management_current`（同 Listing）+ 内存风险规则 | D-02 | **需数据源决策**（§4.2） |
| D-03 | `ads_sem_billing` | SEM 账单 | ads | `ods_lingxing_walmart_bill_lines` + `ods_walmart_sem_billing_records`（双源） | D-03 | **需数据源决策**（§4.3） |
| D-04 | `ads_keyword_library` | 词库 | ads | keyword-planning v11：`biz_sku_keyword` 等 | D-04 | **需数据源决策**（§4.4） |
| D-05 | `ads_campaigns` | 广告活动 | ads | 页面 mock-only；候选 `fact_walmart_ad_item_sp_daily` | D-05 | **需数据源决策**（§4.5） |

### 2.3 不适用 21 页、已覆盖 6 页

- **不适用 21 页**：见 §6（N-01…N-21 逐页）。全部为 `ComingSoonPage` 占位，无真实数据源（t1:341-374）。
- **已覆盖 6 页（不重复）**：见 §7。`products_product_management`、`products_listing_management`、`sales_daily_sales`、`sales_order_profit`、`warehouse_inventory_alert`、`warehouse_wfs_fee_alert`；不在本决策范围、不改字段（t1:87-93）。
- 计数复核：4 + 5 + 21 + 6 = 36，与 t1 §1.2 总览一致（t1:60-66）。

## 3. 可接入候选 4 页（逐页决策）

> 本节 4 页的字段目录 = **候选白名单**：每项「来源列」都在模型已有列或同表同列算式中能找到（带 文件:行）。**待负责人确认，未批准**。`sample`/`initial`/`op` 都是 UI 演示合成值，**不是业务审批阈值**（t1:166、548）。

### 3.1 `ads_sem_campaigns` — SEM 广告活动（可接入候选，P0）

**结论**：可接入（候选，待负责人确认）。t1 结论：可接入、第一批 P0（t1:168-192、285）。**阻塞项**：无硬阻塞；文档状态＝待负责人确认（负责人确认本页字段目录与 scope 后才可进入 PRP）。

- **页面/路由**：`frontend/src/router/routes.tsx:212-213` → `<SemCampaignsPage page={page} permissions={activeUser.permissions} />`（import `routes.tsx:30`）；页组件 `frontend/src/pages/ads/sem/SemCampaignsPage.tsx`，文件头 `:2-8`：「一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID」「数据来自沃尔玛 SEM 效果报表（约晚 2 天）」（t1:170）。
- **前端取数**：`frontend/src/pages/ads/sem/semApi.ts:10` `BASE="/api/ads/sem"`；`:106` `useSemCampaigns`；`:13` `SEM_CAMPAIGNS_EXPORT = "action:ads:sem-campaigns:export"`（t1:171）。
- **后端 API**：`GET /api/ads/sem/campaigns` — `backend/app/modules/sem_ads/router.py:152-203`（`operation_id="listAdsSemCampaigns"`）；配套 `GET /api/ads/sem/freshness`、`/api/ads/sem/stores`（t1:172）。
- **数据来源表/模型**：`ods_walmart_sem_performance_daily` — `backend/app/modules/sem_ads/models.py:78-113`（`WalmartSemPerformanceDaily`，`__tablename__` `:81`）；模型文件头 `:1-10` 写明「数据只由任务中心的 SEM 同步写入（sync.py），页面只读」。消费过滤：`source_account_ref == 'primary'`（`sem_ads/service.py:42,308`）、`missing_since IS NULL`（`sem_ads/service.py:309`；模型 `:113`）（t1:173、188）。
- **粒度/唯一键**：`(source_account_ref, store_id, report_date, campaign_id, item_id)` 唯一（`sem_ads/models.py:83-90` 的 `uq_ods_walmart_sem_performance`）；一行 = 报表日期 × 店铺 × 广告活动 × 商品 ID（`models.py:79`）。`obj` 建议 `jsonb_build_array(store_id, report_date, campaign_id, item_id)::text`（t1:174）；account 由 `scoped_source` 的 `origin` 进 `scoped_key`，**不要**把 account 混入 obj（`studio_runtime.py:313`）。
- **时间语义**：`report_date` = DATE 业务日（页面日/周/月/年只是 `date_trunc`，`sem_ads/service.py:66-69`）；`observed` = `last_seen_at`（`models.py:112`，`DateTime(timezone=True)`）；`first_seen_at`（`:111`）只作审计、不作条件字段；`missing_since`（`:113`）是失联时间，只用于 WHERE 排除（t1:175）。
- **字段目录（6 个候选字段）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 | 来源（文件:行） |
|---|---|---|---|---|---|---:|
| `impressions` | 展示 | 数值 | 次 | — | `impressions` | `sem_ads/models.py:105`（int NOT NULL） |
| `clicks` | 点击 | 数值 | 次 | — | `clicks` | `sem_ads/models.py:106`（int NOT NULL） |
| `ad_spend` | 花费 | 数值 | USD | — | `ad_spend` | `sem_ads/models.py:107`（numeric(18,4)） |
| `sales` | 销售额 | 数值 | USD | — | `sales` | `sem_ads/models.py:108`（numeric(18,4)） |
| `ctr` | 点击率 | 派生 | % | — | `round(100.0 * clicks / nullif(impressions,0), 2)` | 同表同列算式；0 展示→NULL（t1:184） |
| `roas` | ROAS | 派生 | 倍 | — | `round(sales / nullif(ad_spend,0), 2)` | 同表同列算式；0 花费→NULL（t1:185） |

`sample`/`initial`/`op` 候选（仅 UI 演示值，不是阈值）：impressions 1200/1000/大于；clicks 60/50/大于；ad_spend 25/20/大于；sales 100/80/大于；ctr 0.5/1/小于；roas 1.5/2/小于（t1:187）。

- **缺失语义**：`impressions/clicks/ad_spend/sales` 源列 NOT NULL（`models.py:105-108`）；`ctr`/`roas` 分母 0 → SQL NULL；`evaluate` 对 None 返回 None（`studio_sources.py:420-440`）→ `collect` 记 `MISSING_FACTS` 并跳过（`studio_runtime.py:353-356`）。**不得 `coalesce(...,0)`**。`missing_since IS NOT NULL` 的行在 QUERY WHERE 就排除（不算 0）。不得拿 `first_seen_at`/`last_seen_at` 作条件字段（t1:188）。
- **是否同源可查**：**是**。页面 `useSemCampaigns` → `/api/ads/sem/campaigns` → `WalmartSemPerformanceDaily`；通知 `QUERIES` 指同表同列同过滤（`source_account_ref` + `missing_since IS NULL`），无第二来源；`ctr`/`roas` 也是同表同列算式（t1:189）。
- **查询所需列（QUERY 必须 SELECT）**：`source_account_ref, store_id, report_date, campaign_id, item_id, campaign_name, sku, impressions, clicks, ad_spend, sales, last_seen_at, missing_since`（t1:190）+ 三个契约列 `obj`、`label`、`observed`：`obj` = `jsonb_build_array(store_id, report_date, campaign_id, item_id)::text`；`label` 建议 `concat_ws(' / ', report_date::text, coalesce(campaign_name,campaign_id), item_id)`（t1:190）；`observed` = `last_seen_at`。另：`store` scope 的 `scoped_source` 分支还要 `data.store_name`（`studio_runtime.py:263-271`）；该表只有 `store_code`，须按全系统唯一店铺名入口 `dim_lingxing_stores` 取（`data_pages/store_names.py:1-5`；t1:191 的「stores 来自 dim_lingxing_stores 的 store_names」）。
- **scope 维度**：建议 `SCOPES["ads_sem_campaigns"] = ["store"]`（`store_id` 直接可用）；`sku`/`owner` 需 join `mart_listing_management_current` 的 `data.local_sku`/`data.owner_uid` → **第一批只做 store**，sku/owner 留待负责人另行确认（t1:191）。
- **权限**：后端 `require_super_admin`（`sem_ads/router.py:40,161`；文件头 `:3-7`「暂时只给超管」）；导航 `page:ads:sem:view`（`navigation.ts:226-228`）；导出 `action:ads:sem-campaigns:export`（`sem_ads/export.py:26`）。通知规则编辑沿用 studio 的既有通知管理权限（`write_perm`），**不新增权限点**（t1:192）。
- **待负责人确认**：确认本页 6 个候选字段、`["store"]` scope 与过滤条件；确认后此页数据集建议 `READY_FOR_PRP`（仅进入 PRP 编写，不是实现批准）。

### 3.2 `sales_review_accelerator` — 评价加速器（可接入候选，P0）

**结论**：可接入（候选，待负责人确认）。t1 结论：可接入、第一批 P0（t1:194-214、286）。**阻塞项**：无硬阻塞；文档状态＝待负责人确认。

- **页面/路由**：`routes.tsx:202-203` → `<ReviewAcceleratorPage page={page} permissions={activeUser.permissions} />`（import `routes.tsx:26`）；页组件 `frontend/src/pages/sales/review-accelerator/ReviewAcceleratorPage.tsx`（文件头 `:1-6`：一行 = 快照日（每周拉一次）× 店铺 × 商品；`:44-53` 的 COLUMN_FIELDS 为 8 个显示列）（t1:196）。
- **前端取数**：`frontend/src/pages/sales/review-accelerator/reviewAcceleratorApi.ts:9` `BASE="/api/sales/review-accelerator"`、`:58 useRaItems`、`:11 RA_VIEW`、`:12 RA_EXPORT`（t1:197）。
- **后端 API**：`GET /api/sales/review-accelerator/items`（`review_accelerator/router.py:92`）、`/summary`（`:125`）、`/options`（`:161`）、`/items/export`（`:181`）；权限 `require_permission(export.VIEW_PERMISSION)`（`router.py:37`，`export.py:15` = `page:sales:review-accelerator:view`）（t1:198）。
- **数据来源表/模型**：`ods_walmart_review_accelerator_snapshots` — `backend/app/modules/settlement_profit/models.py:310-336`（`ReviewAcceleratorSnapshot`，`__tablename__` `:316`；类 docstring `:311-314`）（t1:199）；服务层 docstring `review_accelerator/service.py:4-12`。
- **粒度/唯一键**：`(source_account_ref, store_id, snapshot_date, item_id)` 唯一（`settlement_profit/models.py:318-324` 的 `uq_ods_wm_review_accelerator_snapshot`）；一行 = 快照日 × 店铺 × 商品（`review_accelerator/service.py:5`）。`obj` 建议 `jsonb_build_array(store_id, snapshot_date, item_id)::text`（t1:200）。
- **时间语义**：`snapshot_date`（DATE，快照日；`models.py:328`）；`enrolled_at`（timestamptz，报名时间，`:333`）；`observed` = `synced_at`（`_Ods` 基类 `models.py:179`）；`created_at`/`updated_at` `:160-168` 也有；`snapshot_date` 只作时间过滤、不能作条件字段（Spec 只支持数值/枚举）（t1:201、210）。
- **字段目录（2 个候选字段）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 | 来源（文件:行） |
|---|---|---|---|---|---|---:|
| `reviews_collected` | 近7天新增评论 | 数值 | 条 | — | `reviews_collected` | `settlement_profit/models.py:332`（int nullable） |
| `status` | 报名状态 | 枚举 | — | `ENROLLED=报名中, COMPLETED=已完成, EXPIRED=已过期, UNENROLLED=已退出, CANCELLED=已取消` | `status` | `settlement_profit/models.py:331`；枚举显示值 `review_accelerator/export.py:19-25` 的 `STATUS_TEXT` |

注：`date_range`（`models.py:336`）标示 `7DAYS`/`30DAYS`，**只有 `date_range='7DAYS'` 才可叫「近7天」**，否则仅展示；`status` 源 raw 是英文枚举（`models.py:331`），`choices` 的 value 是显示值「报名中」等（t1:206-207）。`sample`/`initial`/`op` 候选：reviews_collected 12/10/大于；status sample「报名中」、op 属于（t1:209）。

- **缺失语义**：`reviews_collected` 可 NULL（`models.py:332`）→ 必须保留 None → `evaluate` None → `MISSING_FACTS`（`studio_runtime.py:353-356`），不能当 0；`status` 可 NULL（`:331`）→ `choices.get(str(v))` 拿不到 label → `evaluate` 返回 None（`studio_sources.py:431-433`）。`date_range` 不明确时不要用 reviews_collected 做跨窗口比较。`snapshot_date` 只作时间过滤，不能作条件字段（t1:210）。
- **是否同源可查**：**是**（`ods_walmart_review_accelerator_snapshots` 是页面 `useRaItems` 的同一张表，同源同粒度）；但「快照日售价 `price_usd`」来自监控售价（`service.py:185-240`）不是同表 → **本轮不纳入**（t1:211）。
- **查询所需列（QUERY 必须 SELECT）**：`source_account_ref, store_id, snapshot_date, item_id, sku, status, reviews_collected, enrolled_at, date_range, synced_at`（t1:212）；契约列 `obj` = `jsonb_build_array(store_id, snapshot_date, item_id)::text`（t1:200）、`label` 建议 `concat_ws(' / ', snapshot_date::text, coalesce(sku,item_id), item_id)`、`observed` = `synced_at`。`store` scope 还需 `store_name`：按全系统唯一入口 `dim_lingxing_stores` 取（`data_pages/store_names.py:1-5`；t1:191 的同类说明）。
- **scope 维度**：建议 `SCOPES["sales_review_accelerator"] = ["store"]`（`store_id` 直接有）；接口的 `owner` 筛选经 `data_pages.listing_info.owner_keys`（`service.py:101-104`）→ 需要 Listing/产品归属 join，第一批不做；`sku` 快照自带 `sku`（同 MSKU 类），但 `scoped_source` 的 sku 要用 `data.local_sku`（须 alias）→ 建议留待负责人另行确认（t1:213）。
- **权限**：`page:sales:review-accelerator:view`（`review_accelerator/export.py:15` = `VIEW_PERMISSION`，`router.py:37`）；导出 `action:sales:review-accelerator:export`（`export.py:16`）；页面 `ReviewAcceleratorPage.tsx:107` 的 403 文案「暂时只开放给超级管理员」（t1:214）。
- **待负责人确认**：确认本页 2 个候选字段、`["store"]` scope 与 `date_range='7DAYS'` 的标签约束。

### 3.3 `products_new_product_analysis` — 新品表现（可接入候选，P1）

**结论**：可接入（候选，待负责人确认）。t1 结论：可接入、第一批 P1（t1:216-246、287）。**阻塞项**：无硬阻塞，但**条件 D-06**：`NEW_PRODUCTS_READ_DATABASE_URL` 若单独配置独立只读库，须先确认 `biz_new_product_*` 表在主库同样可读（§5.7、§8.2；t1:243、541）。

- **页面/路由**：`routes.tsx:192-193` → `<NewProductPages page={page} mode="performance" permissions={activeUser.permissions} />`（import `routes.tsx:21`）；组件 `frontend/src/pages/products/new-product/NewProductPages.tsx`；表格列见 `NewProductPerformanceReport.tsx:450-800` 一带（t1:218）。
- **前端取数**：`frontend/src/pages/products/new-product/newProductBusinessApi.ts:161` `/api/new-products/summary`、`:177` `/api/new-products/listings`；页面 `NewProductPages.tsx:276-303` 的 `useQuery(["np-performance"...])`（t1:219）。
- **后端 API**：`GET /api/new-products/summary`（`new_products/router.py:86`）、`GET /api/new-products/listings`（`:240`）；权限 `PERFORMANCE_VIEW = "page:products:new-product-analysis:view"`（`new_products/permissions.py:3`，`router.py:57`）；数据走只读 session `get_new_product_read_session`（`new_products/read_source.py:83-98`；`NEW_PRODUCTS_READ_DATABASE_URL` 未设时用 `get_engine()`，`read_source.py:34-70`）（t1:220）。
- **数据来源表/模型**：`biz_new_product_registry`（`new_products/models.py:146-183`，唯一 `(source_account_ref, store_id, item_id)` `:149-152`；`source_account_ref` `:156`、`store_id` `:157`、`item_id` `:158`、`sku` `:167`、`msku` `:168`、`store_name` `:169`、`owner_name` `:170`）；`biz_new_product_performance_current`（`:186-231`，PK `registry_id` `:189-191`，`calculated_at` `:228`，`data_status` `:226`，`data_coverage_json` `:227`）（t1:221）。
- **粒度/唯一键**：一行 = 一个 `registry_id`（`biz_new_product_performance_current.registry_id` PK `:189-191`）→ 经 `biz_new_product_registry` 的 `(source_account_ref, store_id, item_id)` 唯一（`:149-152`）落到商品。`obj` 建议 `jsonb_build_array(store_id, item_id)::text`（t1:222）。
- **时间语义**：`calculated_at`（timestamptz，`:228`）作 `observed`；`first_wfs_available_date_la` / `first_order_date_la` / `listing_date_la`（`:192-195`）是日期语义（`_la` = America/Los_Angeles 业务日）；`metric_window_start_la`/`metric_window_end_la`（`:200-201`）是窗口语义（t1:223）。
- **字段目录（13 个候选字段；列全部在 `biz_new_product_performance_current`）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 | 来源（models.py 行） |
|---|---|---|---|---|---|---:|
| `score` | 自动评分 | 数值 | 分 | — | `score` | `:220` |
| `sales_units` | 销量 | 数值 | 件 | — | `sales_units` | `:202` |
| `sales_orders` | 订单量 | 数值 | 单 | — | `sales_orders` | `:203` |
| `sales_amount_usd` | 销售额 | 数值 | USD | — | `sales_amount_usd` | `:204` |
| `ad_spend_usd` | 广告费 | 数值 | USD | — | `ad_spend_usd` | `:205` |
| `ad_clicks` | 广告点击 | 数值 | 次 | — | `ad_clicks` | `:206` |
| `ad_spend_ratio_pct` | 广告占比 | 数值 | % | — | `ad_spend_ratio_pct` | `:208` |
| `acos_pct` | ACOS | 数值 | % | — | `acos_pct` | `:209` |
| `profit_usd` | 利润 | 数值 | USD | — | `profit_usd` | `:212` |
| `profit_margin_pct` | 利润率 | 数值 | % | — | `profit_margin_pct` | `:214` |
| `roi` | ROI | 数值 | % | — | `roi` | `:213` |
| `returned_units` | 退货数量 | 数值 | 件 | — | `returned_units` | `:215` |
| `return_rate_units_pct` | 退货率 | 数值 | % | — | `return_rate_units_pct` | `:217` |

（以上 `:行` 均为 `backend/app/modules/new_products/models.py`；`sample`/`initial`/`op` 可沿用 t1 §3.3 的 UI 演示值，不是阈值。）

- **缺失语义**：这些列大多 nullable（`Mapped[Decimal | None]`，`models.py:202-218`）→ NULL 必须保留 None → `evaluate` None → `MISSING_FACTS`；`data_status` / `data_coverage_json`（`:226-227`）是页面的数据覆盖状态，只解释缺值、**不能作为条件字段**；`rule_version_id`（`:223`）等审计列不用。不得 `coalesce(...,0)`（t1:242）。
- **是否同源可查**：**是**（页面/接口就是读 `biz_new_product_performance_current` + registry）；但 **D-06**：若 `NEW_PRODUCTS_READ_DATABASE_URL` 单独配置，读库可能是独立只读连接（`read_source.py:34-70`），而 `studio_runtime.collect` 用主 session → 必须确认该表在主库可见/同库（t1:243、541）。
- **查询所需列（QUERY 必须 SELECT）**：`registry.source_account_ref, registry.store_id, registry.item_id, registry.sku, registry.msku, registry.store_name, registry.owner_name, perf.score, perf.sales_units, … , perf.calculated_at, perf.data_status, perf.data_coverage_json`；需要 `biz_new_product_registry r JOIN biz_new_product_performance_current p ON p.registry_id = r.id`；可带 `r.is_currently_tagged=true` 条件（本轮只作参考）（t1:244）。契约列：`obj` = `jsonb_build_array(r.store_id, r.item_id)::text`（t1:222）；`label` 建议 `concat_ws(' / ', r.store_name, coalesce(r.msku, r.sku, r.item_id))`；`observed` = `p.calculated_at`。
- **scope 维度**：建议 `SCOPES["products_new_product_analysis"] = ["store","sku"]`：`store_id` 用 registry 的；`sku` 用 `registry.sku`（可 alias 成 `local_sku`）；`store_name` 用 registry.store_name。`owner` 需由 `registry.owner_name` 关联 owner_uid（`dwd_lingxing_sku_product_info_current`）→ 留待负责人另行确认（t1:245）。
- **权限**：`page:products:new-product-analysis:view`（`new_products/permissions.py:3`）；写/确认动作如 `action:products:new-product-analysis:review` 本轮不涉及（t1:246）。
- **待负责人确认**：确认 13 个候选字段、`["store","sku"]` scope；并先确认 D-06 只读库同库可读。

### 3.4 `products_launch_tracking` — 打品跟踪（可接入候选，P1）

**结论**：可接入（候选，待负责人确认）。t1 结论：可接入、第一批 P1（t1:248-279、288）。**阻塞项**：无硬阻塞，**条件 D-06 同 §3.3**。

- **页面/路由**：`routes.tsx:194-195` → `<NewProductPages page={page} mode="tracking" permissions={activeUser.permissions} />`（同 import `routes.tsx:21`，同组件按 mode 分）；表格见 `NewProductTrackingReport.tsx:490` 一带（t1:250）。
- **前端取数**：`newProductBusinessApi.ts:358` `/api/new-products/tracking/board/summary`、`:365` `/api/new-products/tracking/listings`（t1:251）。
- **后端 API**：`GET /api/new-products/tracking/listings`（`new_products/router.py:173`）、`/tracking/board/summary`（`:157`）；权限 `TRACKING_VIEW = "page:products:launch-tracking:view"`（`new_products/permissions.py:4`，`router.py:58`）（t1:252）。
- **数据来源表/模型**：`biz_new_product_tracking_current`（`new_products/models.py:234-298`，PK `registry_id` `:244-246`，`calculated_at` `:295`）+ `biz_new_product_registry`（同上）（t1:253）。
- **粒度/唯一键**：一行 = 一个 `registry_id`（`biz_new_product_tracking_current.registry_id` PK `:244-246`）→ 经 registry `(source_account_ref, store_id, item_id)` 唯一；同 §3.3（t1:254）。
- **时间语义**：`calculated_at`（timestamptz，`:295`）为 `observed`；`tracking_started_date_la`（`:263`）、`final_result_at`（`:291`）为业务日期/时间（t1:255）。
- **字段目录（14 个候选字段）**：

| 键 | 中文标签 | 类型 | 单位 | 枚举 | 来源列 | 来源（models.py 行） |
|---|---|---|---|---|---|---:|
| `wfs_available_qty` | WFS可售库存 | 数值 | 件 | — | `wfs_available_qty` | `:266` |
| `purchase_suggested_qty` | 采购建议数量 | 数值 | 件 | — | `purchase_suggested_qty` | `:251` |
| `purchase_approved_qty` | 采购批准数量 | 数值 | 件 | — | `purchase_approved_qty` | `:252` |
| `cumulative_sales_units` | 累计销量 | 数值 | 件 | — | `cumulative_sales_units` | `:268` |
| `cumulative_sales_orders` | 累计订单量 | 数值 | 单 | — | `cumulative_sales_orders` | `:269` |
| `cumulative_sales_amount_usd` | 累计销售额 | 数值 | USD | — | `cumulative_sales_amount_usd` | `:270` |
| `cumulative_ad_spend_usd` | 累计广告费 | 数值 | USD | — | `cumulative_ad_spend_usd` | `:271` |
| `cumulative_ad_clicks` | 累计广告点击 | 数值 | 次 | — | `cumulative_ad_clicks` | `:272` |
| `cumulative_profit_usd` | 累计利润 | 数值 | USD | — | `cumulative_profit_usd` | `:273` |
| `cumulative_roi` | 累计ROI | 数值 | % | — | `cumulative_roi` | `:274` |
| `cumulative_profit_margin_pct` | 累计利润率 | 数值 | % | — | `cumulative_profit_margin_pct` | `:275` |
| `returned_units` | 退货数量 | 数值 | 件 | — | `returned_units` | `:276` |
| `return_rate_units_pct` | 退货率 | 数值 | % | — | `return_rate_units_pct` | `:278` |
| `final_result` | 最终结果 | 枚举 | — | `打品成功 / 打品失败` | `final_result` | `:290`（CheckConstraint `:239-242`） |

（以上 `:行` 均为 `backend/app/modules/new_products/models.py`。`sample`/`initial`/`op` 见 t1 §3.4 的 UI 演示值，不是阈值。）

- **缺失语义**：全列 nullable → NULL→None→`MISSING_FACTS`，不得当 0；`final_result` NULL → `choices.get` 无 label → None；`tracking_status` 值域未在模型 Check 钉死（`String(48)`）→ **不要**把它当枚举字段（不编枚举）；`data_status`/`data_coverage_json`/`triggered_rules_json` 只解释。`cumulative_*` 的窗口是 tracking 起点至今，不是滚动 7/30 天（t1:275）。
- **是否同源可查**：**是**（`biz_new_product_tracking_current` = 页面 `/api/new-products/tracking/listings` 的源）；`biz_new_product_registry` 是同一批 registry 的 1:1 关联（`registry_id` FK）；D-06 同 §3.3（t1:276、243）。
- **查询所需列（QUERY 必须 SELECT）**：`registry.source_account_ref, registry.store_id, registry.item_id, registry.sku, registry.store_name, registry.owner_name, tracking.wfs_available_qty, tracking.purchase_suggested_qty, …, tracking.final_result, tracking.calculated_at`（`JOIN biz_new_product_registry r ON r.id=tracking.registry_id`，t1:277）；契约列 `obj` = `jsonb_build_array(r.store_id, r.item_id)::text`、`label` 建议 `concat_ws(' / ', r.store_name, coalesce(r.msku, r.sku, r.item_id))`、`observed` = `tracking.calculated_at`。
- **scope 维度**：同 §3.3：`["store","sku"]`（registry 直接可给），owner 留待负责人确认（t1:278）。
- **权限**：`page:products:launch-tracking:view`（`new_products/permissions.py:4`）；审批/purchase 等写权限本轮不涉及（t1:279）。
- **待负责人确认**：确认 14 个候选字段、`["store","sku"]` scope；并先确认 D-06。

### 3.5 可接入 4 页的公共缺口提示

- **字段数**：4 页候选合计 35（6+2+13+14）（t1:290）。**只有这 4 页**为「可接入候选」，另有 5 需决策 + 21 不适用（§6/§4），不得扩写。
- **待确认前提 D-06**：`NEW_PRODUCTS_READ_DATABASE_URL` 若显式配置，是独立只读连接且禁止与写库同目标（`new_products/read_source.py:61-69`）；`studio_runtime.collect` 用主 `get_session_factory()`。若生产配置独立读库，需先确认 `biz_new_product_*_current` 在主库也可读；未确认前不要把 §3.3/3.4 当无风险（t1:541）。
- 另有未验证风险见 t1 §9.2：行号漂移（以符号名为准）、派生算式依最终实现、`reviews_collected` 的 `date_range` 窗口须核对后才能叫「近7天」（t1:547-550）。

## 4. 需数据源决策 5 页（`NEED_OWNER_DECISION`，不进第一批，不写 DATA）

> 这 5 页**不是「可接入」**：本文件**不给可直接照抄的最终 DATA 字段表**，也不写 DATA/QUERIES/SCOPES/TITLES。下面只列 t1 已审计到的候选来源、粒度、时间、候选字段（**未定稿，仅供负责人决策**）与阻塞项（t1:294-337）。**在负责人另行确认前，禁止实现**。

### 4.1 `products_woocommerce_product_management` — 独立站产品 · **需数据源决策（NEED_OWNER_DECISION）**

**结论**：需数据源决策（t1:298-306）；**阻塞项 D-01 账号边界未对齐**；不进第一批。

- **页面/路由**：`routes.tsx:188-189` → `WooCommerceProductManagementPage`（import `routes.tsx:20`）；组件 `frontend/src/pages/products/woocommerce/WooCommerceProductManagementPage.tsx`（159 行）；前端 `frontend/src/pages/products/woocommerce/wooCommerceProductsApi.ts:16` `base="/api/woocommerce/products"`、`:18 fetchWooProducts`（t1:300）。
- **后端 API 与权限**：`GET /api/woocommerce/products` — `backend/app/modules/woocommerce_products/router.py:50-102`；`CATALOG_VIEW = "page:products:woocommerce-product-management:view"`（`woocommerce_products/permissions.py:23`，`router.py:39`）；另有 `/rules`、`/description/...`、`/publish-records`（`:105-225`）（t1:301）。
- **候选来源表/模型**：`dim_woocommerce_products` — `woocommerce_products/models.py:39-97`：`store_id`(43)、`woo_product_id`(44)、`name`(46)、`sku`(47)、`permalink`(48)、`price`(54)、`currency_code`(55)、`stock_quantity`(57)、`stock_status`(58)、`publish_status`(59)、`published_at`(61)、`source_modified_at`(62)、`last_synced_at`(64)；唯一 `(store_id, woo_product_id)`（`:79`）。另有 `raw_woocommerce_products`（`:10-37`）、`map_woocommerce_listing`（`:106-174`）（t1:302）。
- **粒度/唯一键（候选）**：`(store_id, woo_product_id)` 唯一（`models.py:79`）；`store_id` 是 UUID（不是 `source_account_ref`）→ 待决（t1:303）。
- **时间语义（候选）**：`last_synced_at`（`:64`）可作 `observed` 候选；`published_at`（`:61`）、`source_created_at`（`:60`）、`source_modified_at`（`:62`）（t1:304）。
- **候选字段（未定稿，不得直接写 DATA）**：`price`（售价，USD，`currency_code`）、`stock_quantity`（库存）、`stock_status`、`publish_status`、`brands`（JSON）等 —— **只列候选，未定稿**（t1:305）。
- **缺失语义**：字段未定 → 无定稿；如获批，统一按 §5.5：NULL→None→`evaluate` None→`MISSING_FACTS`，不得当 0。
- **是否同源可查**：候选同源（页面 API → `dim_woocommerce_products`），但账号边界未对齐，不能按现行 `Spec.account` 用（t1:300-306）。
- **scope（候选）**：`store_id` 是 UUID → 是否可进 `scoped_source` 的 store scope（`data.store_id::text` 文本比较）待负责人确认（t1:306）。
- **阻塞项 D-01**：`dim_woocommerce_products` 没有 `source_account_ref` 列；Woo 账号引用是 `woo:<store UUID>`（`woocommerce_products/task_center.py:63-72` 的 `parse_store_ref` / `ACCOUNT_PREFIX="woo:"`），而 studio 的 `Spec.account` 来自 `gov_integration_sync_configs.source_account_ref`（`rbac_repository.py:488-499`）。需负责人确认：woo 店 ref 能否作为 notification account 边界、`store_id` UUID 是否可进 store scope、Woo 同步/账号治理口径（t1:306、536）。

### 4.2 `products_clearance_center` — 清货中心 · **需数据源决策（NEED_OWNER_DECISION）**

**结论**：需数据源决策（t1:308-314）；**阻塞项 D-02**；不进第一批。

- **页面/路由**：`routes.tsx:196-197` → `ClearanceCenterPage`（import `routes.tsx:22`）；组件 `frontend/src/pages/products/ClearanceCenterPage.tsx`（403 行；`:3` 的旧注释说 mock，实际已接 `clearanceApi`：`:28-31`）；列表 `clearanceApi.ts:111-118` `listClearanceListings`（t1:310）。
- **后端 API 与权限**：`GET /api/clearance/listings` — `clearance/router.py:168-202`；`CLEARANCE_VIEW = "page:products:clearance-center:view"`（`router.py:27`）；列表 service `clearance/service.py:639,648` 查 `mart_listing_management_current`（t1:311）。
- **候选来源表**：主列表 `mart_listing_management_current`（`data_pages/models.py:873-942`，唯一 `(source_account_ref, store_id, item_id)` `:876`）；与 `products_listing_management` 同表同粒度（**同源**），可复用 Listing 的字段（t1:312）。
- **粒度/唯一键（候选）**：同 Listing 的 `(source_account_ref, store_id, item_id)` 唯一（`data_pages/models.py:876`）；一行 = 账号 × 店铺 × 商品。
- **是否同源可查**：**是（同源）**——与 `products_listing_management` 同一张 `mart_listing_management_current`（t1:312）。
- **候选字段（未定稿，不得直接写 DATA）**：页面 `clearanceUiConfig.ts:3-12` 的 `ANALYSIS_FIELDS`（风险等级、库存成本、售罄天数、售罄…）是内存风险规则的派生值，不是落表列；若只取 `mart_listing_management_current` 的存量列（如 `wfs_available_quantity`、`sale_price_amount` 等）则与 Listing 已有字段重复、价值有限。均未定稿（t1:313）。
- **阻塞点**：页面大量列（`clearanceUiConfig.ts:3-12` 的 `ANALYSIS_FIELDS`：风险等级、库存成本、售罄天数、售罄…）来自 `service.search_listings` 的内存风险规则（`clearance/rules.py`、`evaluator.py`），**不是落表稳定列、有 rule_version 依赖**；页面还 `field_access` 按权限脱敏（`router.py:200` `.redact_listing_page`）。若只用 `mart_listing_management_current` 的存量列（如 `wfs_available_quantity`、`sale_price_amount` 等），则与 Listing 已有字段重复、价值有限（t1:313）。
- **待决问题（D-02）**：本轮是否以「清货分析」自有的风险/覆盖类派生值为条件字段？若用，需负责人先定义并固化其数据源/版本语义；否则只做同源快照列意义有限 → 归需数据源决策，不列入第一批（t1:314、537）。
- **时间语义（候选）**：若走同源快照，可沿用 Listing 既有 `calculated_at` 作 `observed`（`studio_sources.py:254` 的 Listing QUERY 已用）；未定稿。
- **scope（候选）**：若走同源，可复用 Listing 现有 `["store","owner","sku"]`（`studio_sources.py:332`）；未获批。
- **缺失语义**：未定（候选字段未定）；如获批统一 §5.5，不得当 0。

### 4.3 `ads_sem_billing` — SEM 账单 · **需数据源决策（NEED_OWNER_DECISION）**

**结论**：需数据源决策（t1:316-322）；**阻塞项 D-03**；不进第一批。

- **页面/路由**：`routes.tsx:214-215` → `SemBillingPage`（import `routes.tsx:29`）；`frontend/src/pages/ads/sem/SemBillingPage.tsx:64-74` 的列：时间、店铺、`bill_charge` 账单扣费、`bill_refund` 账单返还、`bill_net` 净额、`api_charge` 接口扣费、`api_refund` 接口返还、`charge_diff` 扣费差额、`refund_diff` 返还差额（t1:318）。
- **后端 API**：`GET /api/ads/sem/billing` — `sem_ads/router.py:111-149`（`require_super_admin`，`:40`）；前端 `semApi.ts:98 useSemBilling`（t1:319）。导航权限 `page:ads:sem:view`（t1:157）。
- **候选来源（两套同时用）**：沃尔玛账单 `ods_lingxing_walmart_bill_lines`（`walmart_bills/models.py:44…`：`posted_date` `:70`、`transaction_type` `:72`、`transaction_description` `:73`、`amount_type` `:75`、`amount` `:76`；过滤 `Campaigns`/`SEM Marketing`/`SEM Marketing Fee`，`service.py:46-48,172-181`）**和** SEM 扣费记录 `ods_walmart_sem_billing_records`（`sem_ads/models.py:45-75`，唯一 `(source_account_ref, store_id, invoice_at)` `:50-52`；`amount` `:67`、`kind` `:68`、`invoice_date` `:64`、`invoice_at` `:63`、`currency_code` `:69`、`status` `:70`）（t1:320）。
- **粒度/唯一键（候选）**：页面一行 = 「**时间 × 店铺**」的动态聚合（`granularity=day|week|month|year`，`date_trunc`，`service.py:66-69`）；不是固定表的单行键；「账单数」与「接口数」是两种来源、差额是派生；`SOURCE_REF='primary'`（`service.py:42`）。要进 studio 必须选一个固定行（例如 `ods_walmart_sem_billing_records` 的 `invoice_at` 行）并决定「账单数（bill）还是接口数（api）」为条件字段 → **负责人数据源决策**（t1:321）。
- **时间语义（候选）**：`invoice_at` 是 `DateTime(timezone=False)` 的原始无时区时间（`sem_ads/models.py:62-63` 注释「接口给的是不带时区的时间…原样存」）；`invoice_date`（`date`，`:64`）；`posted_date`（`:70`）→ **时区语义待负责人确认**。
- **候选字段（未定稿）**：`bill_charge`/`bill_refund`/`bill_net`/`api_charge`/`api_refund`/`charge_diff`/`refund_diff`（都需按所选粒度算）；来源候选为沃尔玛账单的 `amount`/`amount_type`（`walmart_bills/models.py:76`/`:75`）和 SEM 扣费记录的 `amount`/`kind`（`sem_ads/models.py:67`/`:68`）。**不能**直接照抄页面聚合结果当 DATA 字段（每行没有这些列）（t1:322）。
- **缺失语义**：未定（候选字段未定）；如获批统一 §5.5，不得当 0。
- **是否同源可查**：**否（双来源）**：沃尔玛账单 + SEM 扣费记录同时用；先定权威来源与聚合规则，不得默认双写（门禁 §4）。
- **scope（候选）**：`store_id` 两表均有（未定稿）；无定论。

### 4.4 `ads_keyword_library` — 词库 · **需数据源决策（NEED_OWNER_DECISION）**

**结论**：需数据源决策（t1:324-330）；**阻塞项 D-04**；不进第一批。

- **页面/路由**：`routes.tsx:208-209` → `KeywordLibraryPage`（import `routes.tsx:33`）；`frontend/src/pages/ads/keyword-library/KeywordLibraryPage.tsx:17` 从 `@/api/keywordPlanningV11Api` 引入 `listGlobalKeywordLibrary, listKeywordLibrary, ...`；`frontend/src/api/keywordPlanningV11Api.ts` 的 `API='/api/v1/keyword-planning'`（t1:326）。
- **后端 API**：`GET /api/v1/keyword-planning/library` — `backend/app/modules/keyword_planning/library_routes.py:113-…`（`list_global_library` 在 `:114`）；**要求权限 `page:ai-center:keyword-launch:view`（`:120`）**，不是本页的 `page:ads:keyword-library:view`（navigation 默认推导）→ **权限口径冲突待决**（t1:327）。
- **候选来源表/模型**：`biz_sku_keyword`、`dim_kw_term`、`biz_kw_source_event`、`biz_kw_market_observation`（`library_routes.py:23-30` import）；`AiKwAnalysisRun`、`AiKwRunKeyword` 等；词条级（term）而非业务事件；页面返回 `GlobalLibraryItem`（`library_routes.py:67-74`：`keyword`、`translation`、`sku_count`、`associations`、`source_kinds`）（t1:328）。
- **粒度/唯一键（候选）**：词条级（term）而非业务事件（t1:328）；候选表的唯一键未在 t1 审计中确认 → 待负责人确认。
- **阻塞点**：词是「文本型」而非数值/枚举的单一业务对象；候选条件只有 `sku_count`/`source_count`/`observation_count`/`latest_score` 这类聚合；数据源是 keyword-planning v11（`docs/api/keyword-planning-v11.md` 状态注明「未部署、未批准正式投放」），与通知规则的对象粒度不同。**另有矛盾**：`docs/frontend/PAGE_REGISTRY.md:17` 写 `ads_keyword_library` 是 `testing / mock_only`「无真实API / 内存mock」，但代码实际 import `keywordPlanningV11Api`（真实 API 存在）→ 以代码为准，文档待更新（t1:329）。
- **候选字段（未定稿）**：`sku_count`（该词关联 SKU 数，数值）、`source_kinds`（来源类别，多值）等；**不作为本轮可接入字段**（t1:330）。
- **时间语义（候选）**：t1 未给出可用的 `observed` 候选 → **待负责人确认**；不得臆造。
- **缺失语义**：未定；不得当 0。
- **是否同源可查**：候选 API 与页面同源（`KeywordLibraryPage` → `keywordPlanningV11Api` → `/api/v1/keyword-planning/library`），但 v11 未部署未批准、权限冲突 → 未决。
- **scope（候选）**：未定。

### 4.5 `ads_campaigns` — 广告活动 · **需数据源决策（NEED_OWNER_DECISION）**

**结论**：需数据源决策（t1:332-337）；**阻塞项 D-05**；不进第一批。

- **页面/路由**：`routes.tsx:210-211` → `AdsCampaignsPage`（import `routes.tsx:28`）；组件 `frontend/src/pages/ads/campaigns/AdsCampaignsPage.tsx:1-47` 三个 tab：`DeliveryManagementTab`、`AdsReportsTab`、`SystemCapabilitiesTab`（t1:334）。
- **页面现状（关键证据）**：三个 tab 都从 `adsCampaignMockData` 取数——`DeliveryManagementTab.tsx:58`、`AdsReportsTab.tsx:10`、`SystemCapabilitiesTab.tsx:7` 的 import；`adsCampaignMockData.ts` 的 `campaignRows` 是硬编码数组（`:1-40` 起）；在 `frontend/src/pages/ads/campaigns` 下（排除备份文件与 test）**没有任何 `backendRequest`/`fetch`/`/api/` 调用** → **页面本身没有真实列表数据，不能按页面现状说可接入**（t1:335）。
- **底层真实候选表（只能作决策输入，不能直接编字段）**：`fact_walmart_ad_item_sp_daily`（`data_pages/models.py:592-651`：`business_date_la` `:609`、`source_account_ref` `:616`、`store_id` `:618`、`item_id` `:619`、`msku` `:620`、`campaign_id` `:621`、`ad_group_id` `:622`、`ad_spend_amount` `:626`、`attributed_sales_amount` `:628`、`attributed_orders` `:630`、`attributed_units` `:631`、`num_ads_clicks` `:635`、`num_ads_shown` `:636`、`acos` `:637`、`roas` `:638`、`cpc` `:639`、`ctr` `:640`、`cvr` `:641`；唯一键 `(business_date_la, source_account_ref, advertiser_id, source_line_hash)` `:597-599`，**不是业务键**，需聚合/决策）；`gov_walmart_ad_daily_coverage`（`:569-589`）（t1:336）。
- **粒度/唯一键（候选）**：`fact_walmart_ad_item_sp_daily` 的唯一键 `(business_date_la, source_account_ref, advertiser_id, source_line_hash)`（`:597-599`）**不是业务键**、含 sp/sb/sv（`ad_type` Check `:596`）→ 需先定聚合/业务键（待负责人确认）；`business_date_la`（`:609`）为 LA 业务日（t1:336）。
- **阻塞点 / 待决 D-05**：页面 mock-only，三个 tab 的数据无 API 接；底层事实表有 SP 级，但也含 sb/sv（`ad_type` Check `:596`），行哈希唯一非业务键 → 需数据源决策；不在第一批（t1:337、540）。
- **时间语义（候选）**：`business_date_la`（`:609`）= America/Los_Angeles 业务日；未定稿。
- **候选字段（未定稿）**：只列底层列名为决策输入（见上），**不得按 `adsCampaignMockData.ts` 的 mock 造字段**；无定稿字段表。
- **缺失语义**：未定；不得当 0。
- **是否同源可查**：**否**（页面 mock-only，无 API），底层事实表只是候选。
- **scope（候选）**：未定。
- **权限**：导航权限键 `page:ads:campaigns:view`（t1:148 台账）；页面 mock-only、无后端 API → 无后端 `require_permission` 证据，待负责人确认。

### 4.6 需数据源决策的汇总与阻塞

| 编号 | page_key | 待负责人决策的问题（一句话） | 证据 |
|---|---|---|---:|
| D-01 | `products_woocommerce_product_management` | woocommerce 账号边界（`woo:<UUID>`）能否作为 notification account，`store_id` UUID 可否进 store scope | t1:306、536 |
| D-02 | `products_clearance_center` | 清货中心的内存风险派生值能否/如何定为数据源；只取同源存量列则与 Listing 重复 | t1:313-314、537 |
| D-03 | `ads_sem_billing` | 双来源（沃尔玛账单 + SEM 扣费）；动态聚合无固定单行键；选 invoice 行+哪套字段为条件 | t1:320-322、538 |
| D-04 | `ads_keyword_library` | keyword-planning v11 能否作通知源；权限点 `page:ai-center:keyword-launch:view` 与本页 `page:ads:keyword-library:view` 冲突 | t1:327-329、539 |
| D-05 | `ads_campaigns` | 页面 mock-only；底层 `fact_walmart_ad_item_sp_daily` 是行哈希唯一（非业务键）、含 sp/sb/sv → 是否另立决策 | t1:335-337、540 |

这 5 页在负责人解决 D-01…D-05 前：**`NEED_OWNER_DECISION` 保持阻塞，接口不得进入 PRP 或实现**（门禁 §4）。本文件不代签、不臆测答案。

## 5. 接入规范：复用 studio_sources 的 DATA/QUERIES/SCOPES/TITLES 与既有 evaluate/collect

> 本节是给 t3 实现的通用规范（**待负责人确认前不得实施**）。它只描述**已存在**的闭环（t1:70-83），不新增任何运行时能力、不扩 `Spec`/`Condition`/`OPS` 类型。

### 5.1 既有闭环（8 页 / 124 字段的现状）

| 环节 | 位置 | 现状 |
|---|---|---:|
| 字段目录 | `backend/app/modules/notification_rules/studio_sources.py:42` `DATA` | 8 个 page_key、124 字段（t1:72） |
| 查询模板 | 同文件 `:234` `QUERIES` | 与 DATA 同 8 key（`warehouse_inventory_alert` 复用 Listing：`:311-314`）；`len(DATA)==set(QUERIES)==8` 有既有断言（`backend/tests/modules/notification_rules/test_studio.py:44,753-755`，t1:72） |
| scope 白名单 | 同文件 `:331` `SCOPES` | 8 key，取值 ⊆ `store / owner / sku`（t1:74） |
| 页面中文标题 | `studio_runtime.py:28-43` `TITLES` | `dict(zip(DATA, (…8 个标题…), strict=True))`，必须同序同数（t1:75） |
| 对外 API | `studio_api.py:189,191` | `Studio(pages=DATA, scopes=SCOPES)`，`pages` 原样 DATA（t1:76） |
| 前端自动可见 | `NotificationStudio.tsx:393-398,414` | `data.pages[p.key]` 过滤；`fields(key)=Object.keys(data.pages[key])`（t1:77） |
| 执行 | `studio_runtime.py:248-275 scoped_source` → `:312-322 collect` → `studio_sources.py:420-440 evaluate` | 不改行为（t1:78-83） |

### 5.2 新增一个 page_key 的四处登记（缺一不可，缺则报错）

1. **`DATA[page_key]`** — `studio_sources.py:42` 起。`dict[str, Parameter]`：每个字段是 `Parameter(label, unit, choices={}, sample, initial, op)`（`studio_sources.py:15-21`）；已有 helper `num(label, unit, sample, threshold, op="大于")` `:24`、`enum(label, **choices)` `:28`、`enum_map(label, choices, sample)` `:32`、`enum_ci` `:36`。**新增 4 个 key 追加在既有 8 个 key 之后**（保持插入序；不动既有 8 key 的字段/顺序，t1:427 R-13）。
2. **`QUERIES[page_key]`** — 同文件 `:234` 起，一个 SELECT 字符串（硬契约见 §5.3）。
3. **`SCOPES[page_key]`** — 同文件 `:331` 起，取值只可从 `store` / `owner` / `sku` 选（`validate_config`：`scope=="all"` 不需 selections；否则 `self.scope not in SCOPES[self.k]` 抛 `invalid monitoring scope`，且必须有 selections，`studio_sources.py:381-385`）。建议值见 §2.1。
4. **`TITLES`** — `studio_runtime.py:28-43` 的 `zip(DATA, (...), strict=True)`。**必须与 DATA 同序同长追加**：`ads_sem_campaigns`→「SEM 广告活动」、`sales_review_accelerator`→「评价加速器」、`products_new_product_analysis`→「新品表现」、`products_launch_tracking`→「打品跟踪」（t1:427）。
5. 不需要改：`studio_api.py`（`pages=DATA`/`scopes=SCOPES` 原样）、`NotificationStudio.tsx`（自动过滤）、`navigation.ts`、`studio_runtime` 的 `scoped_source`/`collect`/`render` 行为（t1:77、506）。

### 5.3 QUERIES 硬契约（`scoped_source` + `collect` 的既有要求，t1:78-82）

- **三个契约列必须 SELECT**：`obj`（行身份）、`label`（业务对象文本）、`observed`（时间戳）。`collect` 以 `observed BETWEEN :lower AND :now` 过滤新鲜度（`studio_runtime.py:318`）。
- **scope 列**：`scope=store` 要 `store_id` + `store_name`；`scope=sku` 要 `local_sku`；`scope=owner` 要 `owner_uid` + `owner_name`（`scoped_source` 的 `code,label` 映射 `studio_runtime.py:263-271`；owner join `:252-262` 用 `data.local_sku`）。
- **`:account` 占位**：`scoped_source` 把 `:account` 替换成 `boundary.ref`（`:250`）。所以 QUERY 必须 `WHERE ... source_account_ref=:account`（或等价 boundary 连接）；`bound` account 只能来自 `Spec.account`（`bound()` `studio_sources.py:349-350`）。
- **obj 只须页内唯一，不混 account**：`scoped_source` 是 `CROSS JOIN LATERAL (... query ...) data` 并生成 `origin`（boundary.ref）；`collect` 的 `scoped_key = jsonb_build_array(src.origin, src.obj)::text`（`:313`）。`obj` 用业务键拼接（如 §3 各页给的）。
- **alias 命名**：SELECT 的列别名必须与 `DATA[k]` 的键一一对应（`evaluate` 用 `row.get(c.key)`，`studio_sources.py:425`）；scope code 用 `data.store_id::text` 等（注意 `data.local_sku` alias）；`store_name` 缺失时 `scoped_source` 取 `coalesce(nullif(btrim(label),''), btrim(code))`（`:272-273`）。
- **不得客户端透传 SQL**：QUERY 只来自闭集 `QUERIES[page]`（模块 docstring `studio_sources.py:1`；`scoped_source` 只接已注册的 page）。
- **query 行范围**：只取该页同源表、同过滤（如 `missing_since IS NULL`）；不跨源 join 新的业务表（除既有维表/scope join）。无新增权限、无新增 API route。

### 5.4 字段白名单与条件语义（`Spec.validate_config` / `evaluate`）

- `Spec.conditions[*].key` **必须** ∈ `DATA[k]` 的键：`field = DATA[self.k].get(c.key); if not field: raise ValueError("invalid page field")`（`studio_sources.py:402-404`）；`messageFields` 也必须 ⊆ `DATA[k].keys()`（`:386-390`）；`body` 的 `{token}` 也要是 `{字段 label}` 或「业务对象/页面/规则名称」（`:391-393`）。
- **枚举字段**：`field.choices` 非空时，op 只允许 `属于`/`不属于`，`value` 必须非空 list 且 ⊆ `field.choices.values()`（即**显示值**，如「报名中」不是 `ENROLLED`）（`:405-412`）；枚举值取不到 label 时 `evaluate` 返回 None（`:431-433`）。
- **数值字段**：op 只允许 `OPS`（`大于/小于/等于/大于等于/小于等于`，`:316-322`）；`Condition.value` 为 `FiniteFloat` 或 `list[str]`（`:325-328`）；**文本/日期列不作条件**（t1:523）。
- **派生字段**：只能同表同列算式（如 `ctr`、`roas` 的 `nullif` 分母）；必须写在 QUERY 的 SELECT alias 里、键名等于 DATA 的键（e.g. `round(100.0 * clicks / nullif(impressions,0), 2) AS ctr`）。不得新接表/新公式口径。
- **命名/唯一**：字段键 lower_snake_case；同页中文标签不得重复（t1:420 R-06）。
- **不编造**：§3 的 35 个字段是候选白名单；不得扩字段、不得用页面名/文案/mock 当 schema（t1:403、525）。来源列必须能在模型 `file:line` 找到。

### 5.5 缺失语义（None→MISSING_FACTS，不得当 0）

- `evaluate(spec,row)`（`studio_sources.py:420-440`）对 row 的值：`row.get(c.key)` 为 None / 非数值 / 未知枚举 → 返回 **None**（`return None`，`:430,438-439`）；`collect` 见 `hit is None` 即 `reason = "MISSING_FACTS"` 并跳过（`studio_runtime.py:353-356`）。**NULL 必须保持 NULL，不得 `coalesce(...,0)`**；不得把缺失判成 False 或 0（t1:83、188）。
- 分母 0 用 `nullif(...,0)` 得到 NULL（`ctr`/`roas`）—— **不是 0**；`missing_since IS NOT NULL` 的行在 QUERY WHERE 就排除，**不算 0**（t1:188）。
- 若 `admitted is False` 行 `evaluate` 直接 False（`studio_sources.py:421-422`）——这是既有 PMC 用列（只对已有适配器，不是新字段）。
- `data_status`/`data_coverage_json`/`rule_version_id` 等只作解释/审计，**不能**当条件字段（t1:242、275）。

### 5.6 默认 0 新表、0 迁移（可复用的前提条件）

**默认方案（本文件 §3 的 4 页）**：**0 新表、0 新列、0 索引、0 Alembic 迁移、0 新同步、0 新 API route、0 新权限点**（t1:506、521；t1:429 R-15）。
成立的条件（逐项满足才能用本模式；不满足就不能走「0 新表 0 迁移」）：

1. 来源表/读模型**已存在**且由既有同步/计算写入（`sem_ads` 的 SEM 同步、`review_accelerator` snapshot、`new_products` 的 current 表）；不新建同步、不在 API route 实时拉外部平台。
2. 每个条件字段的来源列**只是既有表的已有列**，或是**同表同行同列算式**（本文件的 35 个候选字段全部满足；t1:166、420）。
3. 类型只用现有 `Parameter` 支持的 数值/派生/枚举（不扩 `Spec`/`Condition`/`OPS`）。
4. `scope` 仅用 QUERY 已能 SELECT 出的列（`store_id/store_name`、`local_sku`、`owner_uid/owner_name`）；不做新 join 到无关业务表。
5. 权限复用：通知规则编辑沿用既有通知管理权限（`write_perm`），**不新增权限点**（t1:192）；页面只读权限只是对账。
6. 仅改：`studio_sources.py` 的 `DATA`/`QUERIES`/`SCOPES` 追加 4 页 + `studio_runtime.py` 的 `TITLES` 同序追加 4 个；以及测试/文档（t1:497-505 §8.2）。

**例外与待确认（必须写）**：

- **E-01 / D-06（新产品只读库）**：`NEW_PRODUCTS_READ_DATABASE_URL` 若显式配置，是独立只读连接且禁止与写库同目标（`new_products/read_source.py:61-69`）；`studio_runtime.collect` 用主 `get_session_factory()`。→ 在确认 `biz_new_product_*_current` 在**主库**同样可读/同库之前，§3.3/§3.4 不能当作无风险；若不同库，本文件的「0 新表 0 迁移」前提不成立，需负责人另行决策（t1:243、541）。
- **E-02（scope 店铺名的既有维表 join，不是新表）**：`ods_walmart_sem_performance_daily` / `ods_walmart_review_accelerator_snapshots` 本身没有 `store_name`，但 `scope=store` 的 `scoped_source` 要 `data.store_name`（`studio_runtime.py:266`）→ 需按全系统唯一入口 `dim_lingxing_stores` 取（`data_pages/store_names.py:1-5`；t1:191）。这是**既有维表**的 join，**不新增表/迁移**；若实现不能在不新增表的情况下提供 store_name，则只可把 scope 限为 `all`（本文件不建议）或回退待负责人。
- **E-03（其他不适用例外）**：若负责人未来要 `owner` scope（如 §3.2 的 `owner_keys`、§3.1 的 `mart_listing_management_current` join）→ 超出第一批，需另行确认（仍可不新建表，但本文件不承诺）。
- **E-04（提级）**：凡需要新表/新列/新聚合表/新权限/新 API/新同步，就不属于本模式，必须先过独立的数据源决策与 PRP（门禁 §4 的 REBUILD_SYNC/NEW_SYSTEM_OWNED 等流程）。

### 5.7 接入执行清单（t3，待负责人确认后）

1. 负责人以书面「负责人决定」记录确认 §3 的 4 页范围（模板见 §8.3）；在此之前**不改任何代码**。
2. 在 `studio_sources.py` 的 `DATA` 末尾、`QUERIES` 末尾、`SCOPES` 同序追加 4 页（`ads_sem_campaigns` → `sales_review_accelerator` → `products_new_product_analysis` → `products_launch_tracking` 为 t1 §3.5 的次序，可换但 DATA 与 TITLES 必须同序）— 不动既有 8 页/124 字段（t1:427 R-13）。
3. 在 `studio_runtime.py` 的 `TITLES` 同序追加 4 个中文标题（t1:427）。
4. 更新 `backend/tests/modules/notification_rules/test_studio.py:44` 的 `len(DATA)==8` 与 `:753-755` 的 8 页计数断言（不能删既有用例）；新增 4 页 catalog + `evaluate` 用例（t1:428 R-14）；按 t1 §7.2 AC-01…AC-13 实测。
5. 文档：`docs/api/notification-studio.md`、`docs/data-sources/decisions/notification-studio.md`、`frontend/public/help/notification-studio.html`、`docs/delivery/notification-studio-four-groups-coverage-implementation.md`（t1:501-505）。
6. 禁止：改 `old-system/`、新增 `backend/alembic/versions/*`、改 `.env`/密钥、调外部 API/生产、改 `navigation.ts`/`studio_api.py` 返回协议/`evaluate/OPS/Condition` 类型、把 §4/§6 页写进 DATA（t1:429 R-15、519-525）。
7. 验收：`pytest backend/tests/modules/notification_rules/test_studio.py` exit 0；`ruff check/format` exit 0；`npx vitest run src/pages/settings/NotificationStudio.test.tsx`、`npm run build` 通过（t1:428）。

## 6. 不适用 21 页：排除依据（不进入决策、不得硬接）

**统一排除依据（21 页全部适用）**：这 21 个 page_key 在 `frontend/src/router/routes.tsx:184-255` **没有任何 `page.key ===` 分支** → 必落 `:256-257` 的 `ComingSoonPage`；`frontend/src/pages/ComingSoonPage.tsx:19` 明写「此页面暂不请求业务数据，也不提供业务操作」；这些页不在 `studio_sources.DATA`/`QUERIES`/`SCOPES`（t1:341-347）。→ 结论一律 **不适用**：不写 DATA 字段、不写 QUERIES、不造字段、不硬接。

| 编号 | page_key | 中文标题 | 组 | nav:行 | 排除依据（t1 行） |
|---|---|---|---|---|---:|
| N-01 | `products_claim_center` | 认领中心 | products | 165 | t1:351；routes 无分支→ComingSoonPage（:256-257） |
| N-02 | `products_lifecycle` | 产品生命周期 | products | 168 | t1:352 |
| N-03 | `products_grade` | 产品等级 | products | 169 | t1:353 |
| N-04 | `sales_review_dashboard` | Review看板 | sales | 184 | t1:354 |
| N-05 | `sales_restock_suggestion` | 补货建议 | sales | 185 | t1:355 |
| N-06 | `sales_shipping_plan` | 发货计划 | sales | 186 | t1:356 |
| N-07 | `sales_trend` | 销售趋势 | sales | 187 | t1:357 |
| N-08 | `warehouse_inventory_detail` | 库存明细 | warehouse | 190 | t1:358 |
| N-09 | `warehouse_storage_fee` | 仓储费 | warehouse | 193 | t1:359 |
| N-10 | `warehouse_inbound_transport` | 入库运输 | warehouse | 194 | t1:360 |
| N-11 | `warehouse_removal_disposal` | 移除/弃置 | warehouse | 195 | t1:361 |
| N-12 | `warehouse_pmc_dashboard` | PMC看板 | warehouse | 196 | t1:362 |
| N-13 | `warehouse_inbound_difference` | 入库差异 | warehouse | 197 | t1:363 |
| N-14 | `warehouse_inventory_age` | 库存库龄 | warehouse | 198 | t1:364 |
| N-15 | `ads_overview` | 广告总览 | ads | 215 | t1:365 |
| N-16 | `ads_keyword_rank` | 关键词排名 | ads | 218 | t1:366 |
| N-17 | `ads_negative_keywords` | 否定关键词 | ads | 219 | t1:367 |
| N-18 | `ads_search_terms` | 搜索词 | ads | 220 | t1:368 |
| N-19 | `ads_ai_optimization_log` | AI优化记录 | ads | 221 | t1:369 |
| N-20 | `ads_bid_adjustment_log` | 调价记录 | ads | 222 | t1:370 |
| N-21 | `ads_operation_log` | 操作日志 | ads | 223 | t1:371 |

> 这 21 页里不少名字像「汇总/日志/看板」，就算未来有数据也不是「一行一个可通知业务对象」——本轮直接证据是它们都还是 ComingSoon 占位，无任何列表 API（t1:373）。**不得**从页面名/标题推断字段写进 DATA；**不得**把被并入 sales 的 warehouse 占位页误当 sales 7 页之一（t1:374）。**不得**因存在同名的 finance/wfs 表就把占位页当该页数据源（t1:551）。

## 7. 已覆盖 6 页：不重复（不在本决策范围）

这 6 页已在 `studio_sources.DATA` 的 8 个 key 中，上一轮字段覆盖已审计（`docs/delivery/notification-studio-field-coverage-requirements.md`），**本轮不重复、不建议改**（t1:87-93）。

| page_key | 中文标题 | 组 | t1 行 |
|---|---|---:|---:|
| `products_product_management` | 产品管理 | products | t1:105 |
| `products_listing_management` | Listing管理 | products | t1:106 |
| `sales_daily_sales` | 每日销售 | sales | t1:119 |
| `sales_order_profit` | 订单利润 | sales | t1:120 |
| `warehouse_inventory_alert` | 库存预警 | warehouse | t1:134 |
| `warehouse_wfs_fee_alert` | WFS费用异常 | warehouse | t1:135 |

> 例外提醒：`warehouse_inventory_alert` 虽在 DATA 且已覆盖，但 `routes.tsx` 没有它的组件分支（会落 ComingSoonPage）；上一轮已按 Listing 同粒度快照复用（t1:92、542）。它不是新页面、不计入 30 个未覆盖。
> `DATA` 当前 8 个 key 中另外 2 个（`pmc_purchase_board`、`data_center_task_center`）不在四组内（t1:16）。**已覆盖 6 页不重复改**（t1:402）。

## 8. 待负责人确认清单与签核

> 本文件没有「已批准」记录。以下区域为负责人可填写的决定模板，未填、未签之前都只是建议。**负责人批准状态 = 待确认**。

### 8.1 必须由负责人决定（阻塞 5 页的数据源决策）

| 编号 | 页面 | 需要负责人决定 | 证据（t1） |
|---|---|---|---:|
| D-01 | `products_woocommerce_product_management` | woo 账号边界（`woo:<store UUID>` 能否作 account），`store_id` UUID 能否进 store scope；若可，给出 `scoped_source` 的 store 映射 | t1:306、536 |
| D-02 | `products_clearance_center` | 是否把清货分析的风险/覆盖类派生值定为数据源（先定义并固化其数据源/版本语义）；否则仅同源快照列 | t1:313-314、537 |
| D-03 | `ads_sem_billing` | 选哪个自然行（如 invoice 行）、以账单还是接口数为条件字段；双来源的权威归属 | t1:320-322、538 |
| D-04 | `ads_keyword_library` | 是否把词库作为通知数据源；权限 `page:ai-center:keyword-launch:view` ≠ `page:ads:keyword-library:view`；v11「未部署、未批准正式投放」；PAGE_REGISTRY 的 mock_only 与代码冲突 | t1:327-329、539 |
| D-05 | `ads_campaigns` | 页面 mock-only；是否基于 `fact_walmart_ad_item_sp_daily` 另立广告数据源决策（行哈希唯一非业务键、含 sp/sb/sv） | t1:335-337、540 |

### 8.2 需要负责人确认的前提条件（不是数据源分类，但会影响 §3 的 2 页）

| 编号 | 页面 | 需确认 | 证据（t1） |
|---|---|---|---:|
| D-06 | `products_new_product_analysis`、`products_launch_tracking` | 若生产配置了独立只读库 `NEW_PRODUCTS_READ_DATABASE_URL`（`read_source.py:34-70` 禁止同目标），确认 `biz_new_product_*_current` 在**主库**同样可读/同库；`studio_runtime.collect` 用主 `get_session_factory()`。未确认前不得当无风险 | t1:243、541 |

### 8.3 「负责人决定」记录模板（未填写 = 未批准，不生效）

```md
## 负责人决定
- 决定：________________（批准 §3 的 4 页候选进入 PRP / 补充证据 / 选择其他范围）
- 批准的数据集分类：________________
- 批准的短期策略：________________
- 批准的长期策略：________________
- 约束与退出条件：________________
- 批准人：________  批准日期：________
- 备注：________________
```

- 本文件没有 `已批准` 记录；在上一栏被真实填写并签署前，**§3 的 4 页也只是候选**，不得进入实现。
- 上述模板对应 `docs/delivery/backend-data-source-decision-gate.md §11` 格式。

## 9. 复核指引与自检

### 9.1 本文件的复核清单

1. **数**：§3 的 4 个 page_key（`ads_sem_campaigns`、`sales_review_accelerator`、`products_new_product_analysis`、`products_launch_tracking`）各出现一次为页标题；§4 的 5 个 page_key（`products_woocommerce_product_management`、`products_clearance_center`、`ads_sem_billing`、`ads_keyword_library`、`ads_campaigns`）各出现一次为页标题；§6 的 N-01…N-21 共 21 行；§7 六行。
2. **字段**：§3 共 35 个候选字段 = 6+2+13+14；每行有 键/中文标签/类型/单位/枚举/来源列/来源(file:line)；同页 label 不重复；每项来源列都能在 `new_products/models.py`、`sem_ads/models.py`、`settlement_profit/models.py` 的该行找到（t1 §3）。
3. **状态**：全文 `文档状态 = 草案 · 待负责人确认`、`负责人批准状态 = 待确认（未批准）`、`接口总体状态 = BLOCKED_BY_OWNER_DECISION`；没有批准记录、没有「已批准」。
4. **每页六要素**：§3 每页都有 数据源（表）、粒度/唯一键、时间语义（含 observed）、字段目录、scope、权限、缺失语义（None→MISSING_FACTS）、是否同源；§4 每页都有候选来源、粒度候选、时间候选、候选字段（未定稿）、阻塞项 D-0x。
5. **接入**：§5 引 `studio_sources.py:42/234/331` 的 `DATA`/`QUERIES`/`SCOPES`、`studio_runtime.py:28-43` 的 `TITLES`、`420-440` 的 `evaluate`、`248-275,312-322,353-356` 的 `scoped_source`/`collect`；含「0 新表 0 迁移」及例外 D-06/E-02。
6. **引用**：任取 §3 一个字段（如 `ads_sem_campaigns.impressions`）→ t1:180 的字段表 → `sem_ads/models.py:105`；`sem_ads/service.py:309` 的 `missing_since IS NULL`；`sem_ads/router.py:152-203` 的 GET（t1:558）。
7. **不得硬接**：§4 的 5 个 page_key 在 §3 候选里不得出现；§6 的 21 个不得在 §3/§4；`ads_campaigns` 只在 §4.5；`products_clearance_center` 只在 §4.2（t1:559）。
8. **边界**：本轮只新增本文件；无 `backend/`/`frontend/`/`old-system/` 代码或测试改动、无新 migration、无 .env 变更（t1:415、429）。

### 9.2 已知未验证项（承 t1 §9.2）

- 本文件是只读决策草案，未运行 pytest/vitest/build、未连 DB 实测；行号按 2026-12-24 快照（t1:546）。t3 必须按 t1 §7.2 AC-01…AC-13 实测，t4 复跑。
- 行号漂移：以符号名（`DATA`/`QUERIES`/`SCOPES`/`TITLES`/`scoped_source`/`collect`/`evaluate`）定位（t1:547）。
- `sample/initial/op` 是 UI 演示值，不是业务审批阈值（t1:548）；`ctr`/`roas` 的 0 分母 NULL 必须保持；`reviews_collected` 的 `date_range` 窗口以 7DAYS 为准（t1:549）。
- 新产品的跨表列口径实际以 `new_products/service.py`、evaluation 文档为准（t1:550）。
- 未覆盖 30 中可接入只有 4 页；即使全部批准，覆盖率只到 10/36（按是否在 DATA），仍剩 26 未覆盖（5 需决策 + 21 不适用）——不要宣称「全部补齐」（t1:552）。
- 未验证 UI：`NotificationStudio.tsx:393-398` 过滤会自动多出新页，但未跑浏览器（t1:553）。
