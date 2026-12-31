# Data Interface Registry

## FIN-SAMPLE · 店月样品费

[来源](../data-sources/decisions/finance-sample-fees-decision.md) · [接口](../api/finance-settlement-profit.md) · [方案](../../PRPs/finance-sample-fees.md)。GET、POST /api/finance/settlement-profit/sample-fees 及 POST /sample-fees/{entry_id}/revoke。财务按店月维护版本，整月重算后进入商品和各期利润。不改变账单应付。

## Listing 跨店跟卖

[接口和字段](../api/listing-match.md) · [来源及权限](../data-sources/decisions/listing-match.md) · [SOP](../sop/listing-match.md)。Listing 管理使用 /api/listings/cross-sell/ 下 preview、submit、records、retry。ops_listing_matches 按每个目标持久化。listing_match.tick 只通过 V3 提交 MP_ITEM_MATCH 和 OMNI_WFS 并回读，不写销售、成本或库存事实。

## WM3-A · Walmart 业务传输退役

PMC 建单、采集及 WFS 费用均沿用已登记的网关接口、操作权限及原数据源。删除废弃传输与令牌转交工具，保留归档、历史诊断和审计。见[交接与回滚](../tasks/WM3-A.md)。

## 商品计划销量与导出

GET `/api/operations/plans/products/export` → 运营计划商品列表导出。日销售汇总，page:operations:plan:view 和 action:operations:plan:export。见[接口说明](../api/operation-plan-export.md)。

## WM2-C · 数据中心沃尔玛四项只读采集

[调用契约与回滚](../tasks/WM2-C.md)。仅变更原接口内部 V3 出站，不新增数据源、字段或迁移。

## 打品详情周期

GET `/api/new-products/tracking/listings` → 打品详情及现有报表导出。日销售汇总，page:products:launch-tracking:view，沿用利润字段权限。见[接口说明](../api/tracking-period.md)。

## WM-SSH-01 · PMC 待创建货件 V3

[决定](../data-sources/decisions/pmc-wfs-creation-v3-decision.md) · [字典](../data-sources/pmc-wfs-creation-v3-fields.md) · [API](../api/pmc-wfs-pending-creation-api.md)。既有 /api/pmc/wfs/pending-packing 十路由，wfsCreationResultPoll 消费确认快照，经公共 V3 wfs_inbound_shipment_create / inbound_shipments / wfs_shipment_label 写回 ops_wfs_creation_tickets，沿用占箱、事件及审计台账。按账号、店铺和动作鉴权，未决只查。待独立验收，无迁移。

## WM2-F · 财务 WFS 五项网关操作

[调用契约与回滚](../tasks/WM2-F.md)。仅变更原接口内部 V3 出站，不新增数据源、字段或迁移。

## fin-its-1224 · 预留金与回款核对

[决策](../data-sources/decisions/finance-settlement-profit-v3-decision.md) · [PRP](../../PRPs/fin-its-1224.md)。结算利润重算只读同店同账期沃尔玛账户行，预留金变动只用于应付核对，沿用原始应付和既有结算汇总权限。无新增接口、采集、迁移。

## ADS-BILLING-1223 · 仅 CN2501 本机试点

[决策](../data-sources/decisions/ads-billing-decision.md) · [API](../api/ads-billing-cn2501.md) · [PRP](../../PRPs/ads-billing-cn2501.md)。Windows → /api/ads/billing/device → gov_ads_billing_attempts → Celery → fact_ads_billing_invoices / fact_ads_billing_invoice_items → GET /api/ads/billing/invoices 和单据详情。任务中心按账户范围返回 ads_billing_progress。状态 candidate，禁止用于财务结算或生产。

## 2026-12-18 仓库打包产品标签（迁移 0132，candidate）

PRP：`PRPs/pmc-domestic-packing-product-label.md`；API：`docs/api/pmc-domestic-packing-materials-api.md` D5。不调领星 / 沃尔玛，GTIN / MSKU / SKU 只取打包单审批快照。列表、详情、PDF 和标签计次按来源账号、店铺、ItemID、SKU、MSKU 和 GTIN 校验 dim_walmart_listings，仅使用匹配的 title。详见 [取数决策](../data-sources/decisions/pmc-warehouse-label-title-decision.md)。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `GET /api/pmc/domestic/packing-warehouse/orders/{id}/product-label.pdf` | 已审批打包单的产品标签 PDF（纯 Python 生成，不加依赖）；只读；权限同仓库打包查看 + 来源账号范围 | candidate |
| `ops_domestic_packing_print_logs.kind`（0132） | `packing_slip` / `product_label`，旧行默认 `packing_slip`；打开标签和打印打包单分开计次 | candidate |

## fin-wpa-1222 · 按站外广告扣款行核对消耗

[数据源决策](../data-sources/decisions/fin-wpa-1222.md) · [PRP](../../PRPs/fin-wpa-1222.md)。财务读取同店账单期的 walmart_account_rows 及有效账单扣款，核对已发布 SP/SV/SB 日报。沿用既有对平 detail，仅商品归期变化。

## ADS-STORE-1222 · 站外广告归店

[决策](../data-sources/decisions/integration-sync-ad-store-decision.md) · [PRP](../../PRPs/ads-store-1222.md)。按发布清单、当前事实、去重来源键、来源观测和同日正金额佐证读取店铺级费用。仅进入分期广告核差，不写共享事实、商品、实扣或利润。

## fin-sp-period-1222 · 结算利润费用归期（本地）

[补充 PRP](../../PRPs/fin-sp-period-1222.md) 和 [核对步骤](../runbooks/finance-settlement-profit-store-month.md)。读取同来源同店 mart_walmart_bill_periods 的平台账期、ods_lingxing_walmart_bill_lines 的过账日期及金额、ods_walmart_sem_billing_records 的发票和 ods_walmart_sem_performance_daily。站内日报沿用已发布批次。入仓费核差使用 fact_walmart_wfs_fee_lines 的 settlement 原行。结果仍写原店铺月利润和分期对平，保留冻结保护。无新接口、表、任务或权限。

## RBAC511 上线自动补权

[授权工具](../delivery/rbac-phase1/grants.md) 复用应用 IAM 会话、权限、角色、用户与范围和审计。仅写批准的角色与增量授权、逆差集和审计。资金账户、流水及审核证据只读。没有新表、外部调用或 HTTP API。[数据源决策](../data-sources/decisions/iam-rbac-phase1-decision.md)。

## #511 日记账历史初审纠正

[受控 CLI](../delivery/rbac-phase1/correction.md) 读取原始导入、流水与经办历史、IAM 身份和月锁，限清单更新 manual_finance_cash_line_state 审核字段和版本，追加 evt_finance_cash_line_reviews 与 iam_audit_events。双人审批、逐笔摘要和追加式补偿，无新增 API 或表。

## TC-SYNC-3 · 任务中心受控并发（本地验证）

[PRP](../../PRPs/TC-SYNC-3-1221.md) · [配置与回退](../runbooks/task-center-sync-capacity.md)

沿用 gov_integration_sync_runs、gov_integration_sync_run_events、gov_integration_sync_locks。事务内计算运行、预约和持锁任务，占用按任务去重。可配置并发仅用于现有专用同步队列。未增加供应商接口、列、权限或任务开关，未改变业务数据来源及归期。

## 2026-12-21 Walmart 三类广告日报（本地开发，生产未切换）

[数据源决策](../data-sources/decisions/walmart-ads-daily-sync-decision.md) · [PRP](../../PRPs/walmart-ads-daily-sync.md) · [任务中心 SOP 与回滚](../runbooks/walmart-ads-daily-sync.md)

| 任务或数据集 | 来源与用途 | 约束 |
|---|---|---|
| walmartAdItemSpList | 领星 reportAdItemSpList，SP 手动、自动 | 复用原配置 |
| walmartAdItemSbList | 领星 reportAdItemSbList，sba | 新配置默认关闭 |
| walmartAdItemSvList | 领星 reportAdItemSvList，video | 新配置默认关闭 |
| gov_walmart_ad_daily_coverage | 来源账号、洛杉矶日、类型、广告主、执行批次、脱敏页引用、条数、USD 和发布时间 | 单类型覆盖不代表整日完成 |
| fact_walmart_ad_item_sp_daily.ad_type | 三类齐全后按日发布，sp / sb / sv | 历史未分类允许 NULL，禁止默认归 SP |

任务中心沿用 POST /api/integrations/sync-configs/{config_id}/backfill、现有权限和审计。广告补数窗口最多 31 个洛杉矶业务日。财务结算读取及历史重算另行验收。

## 2026-12-18 通知指标目录 P1（candidate）

数据源决策：`docs/data-sources/decisions/notification-metrics-catalog-decision.md`；PRP：`PRPs/notification-metrics-catalog.md`；API：`docs/api/notification-metrics-catalog.md`；SOP：`docs/sop/notification-metrics-catalog.md`；交接：`docs/delivery/notification-metrics-catalog-handoff.md`。仅唯一采购逾期指标，P1 只做草稿与合成模拟，投递 0，无外发、无外部 API、无生产迁移。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `GET /api/business-rules/notification-rules/pages`、`GET /api/business-rules/notification-rules/metrics` | 只读代码内注册表 `backend/app/modules/notification_rules/metric_registry.py`；目录依赖 `page:settings:fee-rules:view`，逐指标 `page:pmc:purchase-board:view`；不读 `dws_purchase_board` 业务行；`freshness_max_minutes=null`（1560 仅候选） | candidate |
| `GET/POST/PUT /api/business-rules/notification-rules`（空后缀，无 `/rules`；含 `/{rule_id}/versions`、`/{rule_id}/restore/{version}`）、`POST /api/business-rules/notification-rules/simulate` | 旧草稿存 `biz_notification_templates` 的 `nr2_` 文档；新 `metric_alert` RuleSpec 增加 `page_key/metric_key`；模拟纯合成、`delivery_count=0`；`enabled=true` 写前 409；维护停写 409 | candidate |
| 注册表元数据（`page_key`、`metric_key`、`condition_fields`、`scope_fields`、`authority_table`、`authority_fields`、`freshness_field` 等） | NEW_SYSTEM_OWNED；`metric_registry.py` 代码常量；不落表、无运行时写；`status=READY_FOR_PRP` 仅本期一项 | candidate |
| `ops_notification_rule_quarantine`、`ops_notification_rule_maintenance`（迁移 0124） | NEW_SYSTEM_OWNED；`backend/alembic/versions/20261218_0124_notification_quarantine.py`；隔离记录保留 original_row/actor/reason/rule_version/conflict_detail，持久门禁 `control_key=notification_rule_write` 初始 false；有隔离记录或门禁开时 downgrade 失败关闭 | candidate |
| `dws_purchase_board` 指标字段血缘 | 仅 REBUILD_SYNC 血缘依据，P1 目录/模拟不读业务行；数据源决策已列字段 | candidate |
| 前端：设置 → 业务配置 → 通知规则 通知 tab；数据中心 → API文档 →「通知指标目录」 | `NotificationRulesPanel` + `notificationRulesApi.ts`；帮助 `/help/notification-metrics-catalog.html`；API 文档模块注册于 `apiDocsMockData.ts`（`data_center.api_docs.view` 控制） | candidate |

## Walmart V3 部署策略同步（candidate）

| ID | 来源和目标 | 归属与权限 | 留存与依据 |
|---|---|---|---|
| WM-V3-POLICY-SYNC | 已审核版本的接口注册表和固定店铺规则 → 现有控制表逐店策略与 `registry-sync:v1` 部署记录 → 独立审批端 | Walmart 集成维护人，独立发布身份写入，审批端只读策略，主服务与 SCF 不获得发布权限 | 控制表保留当前版本、基准和策略摘要，变更意向沿用审计流。无新增业务数据、数据库表或 HTTP API。见 `PRPs/walmart-v3-policy-sync.md` 和 `docs/runbooks/walmart-v3-read-approval.md` |

## Walmart V3 自动只读审批（candidate）

| ID | 来源和目标 | 归属与权限 | 留存与依据 |
|---|---|---|---|
| WM-V3-READ-APPROVAL | 受保护网关的签名 POST → Redis 临时请求 → 独立审批端 → 现有云端一次性批准单与回执 | Walmart 集成维护人，沿用操作权限和店铺范围，独立策略额外限制发起人、操作和报表时间窗 | 无新业务 RAW、清洗、Core、页面或 HTTP API。短期请求和回执 15 秒过期，复用调用审计和写入账本。见 `PRPs/walmart-v3-read-approval.md`、`docs/runbooks/walmart-v3-read-approval.md` 及同一 PR |

## 2026-12-18 PMC WFS 货件看板 PR-4：看板结果表与只读接口（迁移 0133，candidate）

PRP：`PRPs/pmc-wfs-shipment-board-pr4.md`；接口：`docs/api/pmc-wfs-shipment-board.md`；规则：`docs/business-rules/pmc-wfs-shipment-board.md`。只读已同步的表，不调任何外部接口。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `gov_wfs_board_publications`（0133） | 每次计算一行（published / failed），`is_current` 部分唯一索引保证最多一份当前；已发布留 7 份、失败留 7 天 | candidate |
| `mart_wfs_shipment_board` / `mart_wfs_shipment_item_board` / `mart_wfs_product_board`（0133） | 由 `ods_lingxing_wfs_shipments` / `_items`、`ods_lingxing_shipping_lists` / `_items`、WFS 成本计价流水「货件补货」行、新系统建货件记录算出，按来源账号及店铺隔离，按发布版本整批替换；外键 CASCADE 到发布表；只有件数 / 日期 / 状态，无价格 | candidate |
| Celery beat `pmc-wfs-shipment-board-tick`（`pmc_wfs.shipment_board_tick`，integration 队列，300 秒） | 有来源新同步或换天才重算；advisory lock 防并发 | candidate |
| `POST /api/pmc/wfs/pending-packing/inbound-preview` | 单票试算普通货件和 ITS，经公共网关 wfs_inbound_preview，要求页面查看和 preview 或 create、账号及店铺范围。无业务写入。[决策](../data-sources/decisions/pmc-wfs-inbound-preview-decision.md) | testing |
| `GET /api/pmc/wfs/shipments`、`/shipments/{store_id}/{shipment_id}`、`/products`、`/board/meta` | 只读当前发布与 dim_lingxing_stores 店铺名称；`page:pmc:wfs-shipment-board:view` + 来源账号范围 + 店铺数据范围 | candidate |

## 2026-12-16 WFS 费用证据只读展示（基础联动补充，candidate）

`GET /api/warehouse/wfs-fee-evidence/orders`, `/orders/{fact_id}/snapshots`, `/raw-pages`, `/raw-pages/{ref_id}`, `/raw-transactions`（同前缀）：读取 V2 费用快照、当前订单、现有每日销售账面标准费、同步批次及领星脱敏 RAW；超级管理员及 source_account scope；原始数据主列表按交易行分页，展开全部返回字段，保留原始正负号和请求来源；无新表、无外部请求、无利润发布。详见 `docs/api/wfs-fee-evidence.md` 和 `docs/data-sources/decisions/wfs-fee-evidence-readonly-decision.md`。
## 2026-12-14 PMC WFS 货件看板 PR-1：领星 WFS 货件 / 平台仓发货单（迁移 0124，candidate）

PRP：`PRPs/pmc-wfs-shipment-board.md`；表说明：`docs/api/pmc-wfs-lingxing-shipments-tables.md`；运行手册：`docs/runbooks/pmc-wfs-shipment-sync.md`。登记后全关，不调领星。

两项任务共用任务中心「立即同步」入口。手动入队校验领星接口规格、任务和接口开关，沿用执行权限与来源账号范围。数据来源、调度和落表规则不变。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| 任务中心 `lingxing` / `wfsShipmentList`（handler `lingxing.pmc_wfs.shipment_list.v1`，家族 `pmc_wfs`） | 领星 `LX-C95DBD64F2A9` `POST /cepf/warehouse/api/openApi/queryWFSCargoPage`，query-sign；请求体只有 offset / length（200）/ start_time / end_time（按创建时间，默认北京明天往前 366 天整窗重拉），全部店铺；默认关闭，打开后建议 cron `10 5,17 * * *`（UTC） | candidate |
| 任务中心 `lingxing` / `wfsShippingList`（handler `lingxing.pmc_wfs.shipping_list.v1`，家族 `pmc_wfs`） | 领星 `LX-C99E2D00C76D` `POST /cepf/warehouse/api/openApi/queryShippingListPage`（v1，仅 Walmart，全部状态）；同上；建议 cron `30 5,17 * * *`（UTC） | candidate |
| `ods_lingxing_wfs_shipments` / `ods_lingxing_wfs_shipment_items`（0124） | 当前状态，按 账号 + 店铺键 + 货件号 / 货件行 + MSKU + GTIN 覆盖写；不删，`missing_since` / `last_seen_at` / `content_changed_at`；数量空存 NULL；时间 UTC；无价格列。财务 WFS 费用以后只读复用 | candidate |
| `ods_lingxing_shipping_lists` / `ods_lingxing_shipping_list_items` / `ods_lingxing_shipping_list_logistics`（0124） | 当前状态，按 账号 + 发货单号 覆盖写；商品行带货件号（关联货件表），运单号单独一张（众壹 PR-3 用）；价格 / 费用不进 ODS。与财务 `ods_lingxing_fin_shipping_*`（v2）互不读写 | candidate |
| 原始层 `ods_api_raw_blobs` / `ods_api_raw_request_refs` | 每页响应（脱敏凭证）；保留策略 `lingxing-pmc-wfs-shipment-list-v1`、`lingxing-pmc-wfs-shipping-list-v1`（热存 365 天） | candidate |

## 2026-12-21 财务 WFS 费用明细手工导入

`POST /api/finance/wfs-fees/imports` 仅接收卖家后台的入库运输报告（CSV 或 ZIP）。结算与仓储费报表继续由现有报表拉取任务处理。

## 2026-12-12 WFS 费用报表自动拉取（WF-1，迁移 0119，candidate）

运行手册：`docs/runbooks/finance-wfs-fee-report-sync.md`；API：`docs/api/finance-wfs-fees.md`「自动拉取」。登记后全关，不调沃尔玛。

**线路（刘云龙终审 #427）**：只走店铺子服务器（公共层 `backend/app/integrations/walmart/store_server/`，和 PMC 建货件共用；执行脚本加财务 5 个操作、逐项校验）；没有云函数直连。能跑的店 = `FINANCE_WFS_REPORT_STORES` ∩ 子服务器别名表 ∩ 店铺映射。评价加速器契约 `review_accelerator_items` 请求体改为只许 `filter.itemStatus` + `filter.dateRange`。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| 财务 WFS 定向补拉 | 模拟验证；授权店铺和精确闭区间 → 运行工作项快照 → 财务报表任务 → 既有导入链。选项、预览、提交和重试契约见[接口说明](../api/integration-sync-task-api.md)，线路沿用 WF-1 | 本地实现 |
| 任务中心 `walmart` / `walmartWfsFeeReports`（handler `walmart.wfs_fee_reports.v2`，家族 `walmart_wfs_fee`，运行上限 10 分钟） | 每 5 分钟：排期（每店结算报表「今天往前 45 天～昨天」，截止日结束后最早于北京时间次日 08:00 申请，未决仅回查、每月 3 日起上个自然月仓储费）+ 挑出到点的步骤投 Celery；本身不调沃尔玛；登记脚本 `scripts/bootstrap_walmart_wfs_fee_governance.py`，接口可用、配置关、定时关 | candidate |
| Celery `wfs_fees.report_step`（integration 队列） | 一步一个任务：列请求 / 下单 / 查状态 60 秒，下载 120 秒（硬限 +30 秒）；只走店铺子服务器线路，只许 `GET/POST /v3/reports/reportRequests`、`GET /v3/reports/reportRequests/{id}`、`GET /v3/reports/downloadReport`（zip）、`POST /v3/growth/reviews-accelerator/items` | candidate |
| `ops_walmart_wfs_report_jobs`（0091 表，0119 加列） | `report_type` 白名单加 `REVIEW_ACCELERATOR`；加 `walmart_status`、`warnings`（JSONB，只存文字）、`dispatch_token` / `dispatched_at`（防重复投递） | candidate |
| `raw_walmart_wfs_fee_files`（0119） | `storage_path` 可空 + `archive_skipped` / `archive_skip_reason`（约束：跳过 ⇔ 没路径）；自动拉取的仓储费 / 空报表无新行不另存原件，结算报表一律存 | candidate |
| `ods_walmart_review_accelerator_snapshots`（0119） | 加 `date_range`（7DAYS / 30DAYS）；评价加速器每周快照单独开关、默认关；走 v4、不改通道约定，一家店只读试拉核对返回结构后再开 | candidate |

## 2026-12-08 WFS settlement V2 (PR #410, candidate)

`wfsProfitOrder`: governed versioned cutover to POST `/basicOpen/finance/settlement/profitList` (query sign); existing task key, permissions and retention. RAW response pages and `gov_data_lineage` trace sales and fee source rows to `fact_walmart_wfs_fee_actual` (`lingxing_profit_order_v2`). Complete scoped API pagination remains mandatory. Valid V2 order facts are persisted independently of unmatched, ambiguous, credited or unresolved Listing orders. Existing `gov_integration_sync_anomalies` records order-level reviews; immutable `gov_integration_sync_run_events` isolation evidence protects partial snapshots and excludes affected MSKUs from detection. Exact-window retries re-collect the provider data; snapshots and case uniqueness prevent repeat accumulation. No DDL or new API. See `docs/delivery/wfs-settlement-v2-20261208.md`. V2 production validation (2026-12-10): nonzero delivery charges with unverified fulfilment are isolated by order/MSKU when identity and transaction type are valid; HTTP 200 provider code 500 shares the three-attempt page retry budget. Daily Sales accepts Walmart platform codes `10008` and `walmart` with exact account/store/item/MSKU identity. PR #417: reuse the current Product Management base fee; compare each V2 order against its applicable USD 1 retail-price surcharge (standard items under USD 10 only). Read the exact sale-row lineage and dynamic Product Price mapping (commonProductAmount/salesAmount or explicitly configured Walmart product amount); actual production field coverage must be verified. Missing price is unresolved, not zero. Verified fresh positive order evidence allows case creation independent of lifetime sales coverage; incomplete/mixed samples use actual sample excess rather than lifetime extrapolation. Normal evidence is append-only and excluded from the historical case's positive evidence display; existing workflows and claim amounts remain unchanged. The read-only review module reports prior cases by selected run/window without changing cases. Runtime activation remains explicitly controlled; scheduled execution is not enabled by this change.

## 2026-12-23 WFS 待创建货件发货状态（方案 A）

GET /api/pmc/wfs/pending-packing/rows 复用原权限和数据范围。按来源账号、映射店铺、货件号关联 #452 领星货件、发货单明细、单头及物流，批量读取并在分页前计算 shipped。无写入或新同步任务。见 [来源决策](../data-sources/decisions/pmc-wfs-pending-shipping-decision.md)。

## 2026-12-08 WFS 待创建货件（C2a 只读列表，迁移 0114）

PRP：`PRPs/pmc-wfs-creation.md`；API：`docs/api/pmc-wfs-pending-creation-api.md`。C2a 不调领星 / Walmart、不写数据。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `ops_wfs_creation_operations` / `ops_wfs_creation_tickets` / `ops_wfs_box_holds` / `evt_wfs_creation_events`（迁移 0114） | NEW_SYSTEM_OWNED；C2a 只读（C2b 写入）；迁移不写数据，有数据时拒绝回滚 | candidate |
| `GET /api/pmc/wfs/pending-packing/rows`、`/options` | 查看 `page:pmc:wfs-pending-packing:view`；创建 `action:pmc:wfs-pending-packing:create`（high，只登记不授权）；读国内仓打包单 / 装箱 + 上面四张表，按来源账号和店铺数据范围过滤 | candidate |
| 前端：WFS › 待创建货件 `/pmc/wfs/pending-packing`（`pmc_wfs_pending_packing`，status testing） | `frontend/src/pages/pmc/wfs/PendingCreation*`；右上角跳 WFS 店铺设置；满 3 天标红；「创建 WFS 货件」C2b 前置灰 | candidate |

## 2026-12-08 Listing 当前判定说明修复（candidate）

| 接口或字段 | 数据来源与边界 |
|---|---|
| `POST /api/listings/evaluation-preview/batch`，`explain_current=true` | 当前已结束业务日；原页面权限和来源账号范围；最多50项；只读；原显式试算开关保持不变 |
| `lifecycle_history` | 当前归档、人工状态或最近匹配自动变更记录；缺失时不补造 |
| `grade_history` | 精确 Listing、账号、店铺、Item、MSKU 的最新正式发布快照；原试算指标不能当正式重算明细 |
| `short_financial` / `medium_financial` | 现有每日销售合格日，USD 金额和百分比利润率，空样本为 null |
| `weekly_valid_days` / `weekly_average_sales` | 同现有生命周期算法的四周有效销量样本，空样本均值为 null |
| `failures` / `preview_error` / `*_history_error` | 单商品安全错误或独立读取错误；不返回敏感异常，不更新正式状态 |

仅调整已有读取接口，不新增表、同步任务、外部调用，不改变评级、生命周期、财务或正式发布规则。

## 2026-12-08 WFS 店铺设置（C1，迁移 0113）

PRP：`PRPs/pmc-wfs-creation.md`（Rocky 2026-12-08 确认）；数据源决策：`docs/data-sources/decisions/pmc-wfs-store-settings-decision.md`（READY，无外部接口）；API：`docs/api/pmc-wfs-store-settings-api.md`；SOP：`docs/sop/pmc-wfs-store-settings.md`。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `ref_wfs_store_creation_defaults`（迁移 0113） | NEW_SYSTEM_OWNED；每来源账号 × 店铺一行，`store_id = '*'` 为全部店铺通用；迁移不写数据 | candidate |
| `evt_wfs_settings_changes`（0113） | NEW_SYSTEM_OWNED，只追加；每次保存的改前 / 改后 / 原因 / 操作人 | candidate |
| `GET /api/pmc/wfs/store-settings`、`PUT /api/pmc/wfs/store-settings/{store_id}` | 查看 `page:pmc:wfs-store-settings:view`；保存另需 `action:pmc:wfs-store-settings:manage`（只登记不授权）；店铺读 `dim_lingxing_stores`，按来源账号和店铺数据范围过滤 | candidate |
| 前端：PMC 设置 › WFS 店铺设置 `/pmc/settings/wfs/stores`（`pmc_wfs_store_settings`，status testing） | `frontend/src/pages/pmc/wfs/`；React Query + backendRequest | candidate |

## 2026-12-03 国内仓耗材清单与打包费（D3，PR #390，merged 2026-12-06）

PRP：`PRPs/pmc-domestic-packing-materials-print-fee.md`（Rocky 2026-12-03 确认）；数据源决策：`docs/data-sources/decisions/pmc-domestic-packing-fee-decision.md`（READY，无外部接口）；API：`docs/api/pmc-domestic-packing-materials-api.md`；SOP：`docs/sop/pmc-domestic-packing-warehouse.md`。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `ops_domestic_packing_materials`（迁移 0108） | NEW_SYSTEM_OWNED；纸箱 / 快递袋规格主表；迁移只写 15 + 18 个规格，**不写价格** | merged |
| `ops_domestic_packing_material_prices`（0108） | NEW_SYSTEM_OWNED，只追加；页面录入，按生效日取价 | merged |
| `ops_domestic_packing_labor_rates`（0108） | NEW_SYSTEM_OWNED，只追加；每月打包单价（元 / 件），页面录入 | merged |
| `ops_domestic_packing_box_lines` 新列 `packaging_mode`、`carton_material_id`、`bag_material_id`、`bags_per_box`（0108；0109 放宽 `bags_per_box` 上限） | 仓库装箱录入；上线前的箱行为空（不计费） | merged |
| `GET/POST /api/pmc/domestic/packing-warehouse/materials`、`POST …/materials/{id}/prices`、`…/materials/{id}/active`、`…/labor-rates` | 页面查看权限 `page:pmc:domestic-warehouse-board:view`；写另需 `action:pmc:domestic-warehouse-board:packing-materials-manage`（只登记不授权） | merged |
| 仓库打包列表 / 详情 `packing_fee` 字段 | 读时计算，不落表；不回写领星，不进财务凭证 | merged |
| 前端：仓库打包页「耗材清单」抽屉、装箱表单、「打包费」列 | `frontend/src/pages/pmc/domestic-warehouse/packing/`；React Query + backendRequest | merged |

## 2026-12-04 国内仓打印 / 现场新增规格 / 打包费审核（D4，PR #396，merged 2026-12-07）

PRP：`PRPs/pmc-domestic-packing-materials-print-fee.md`（同 D3）；API：`docs/api/pmc-domestic-packing-materials-api.md` D4 节；SOP：`docs/sop/pmc-domestic-packing-warehouse.md`。叠在 D3（#390）之上，迁移 0110 接 0109。

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `ops_domestic_packing_print_logs`（迁移 0110） | NEW_SYSTEM_OWNED，只追加；每打印一次一行，不改打包单 | merged |
| `ops_domestic_packing_fee_reviews`（0110） | NEW_SYSTEM_OWNED；每张单一行当前审核状态 + 审核通过时冻结的金额快照 | merged |
| `ops_domestic_packing_fee_review_events`（0110） | NEW_SYSTEM_OWNED，只追加；修改 / 审核流水 | merged |
| `ops_domestic_packing_materials` 新列 `source`、`created_from_order_id`（0110） | 区分正式录入 / 仓库现场新增；旧行一律 `catalog` | merged |
| `POST …/print-logs`、`POST …/materials/custom`、`GET …/materials/unpriced`、`GET …/fees`、`GET …/fees/{id}/events`、`POST …/fees/{id}/edit`、`POST …/fees/approve` | 前缀 `/api/pmc/domestic/packing-warehouse`；4 个新权限只登记不授权（custom-create / fee-view / fee-edit / fee-review） | merged |
| 前端：仓库打包页打印单 + 打印次数列 + 现场新增规格 + 未设单价提醒 + 延迟备注就地编辑；新页「打包费」`/pmc/domestic/packing-fee`（`pmc_packing_fee`，status testing） | `frontend/src/pages/pmc/domestic-warehouse/packing/`；价格仍只在页面录入，不进仓库 | merged |

## 2026-12-03 Sales report product image repair

| Interface / consumer | Change / boundary | Status |
|---|---|---|
| Daily sales and order profit read models | Preserve existing product picture URL in report responses and aggregation; no new database table or migration | in_review |
| Daily sales and order profit frontend | Map picture_url to pictureUrl and reuse the shared product image preview component | in_review |

Existing calculation, pagination, authorization and report totals are unchanged. Production data and image availability remain subject to acceptance.


## 2026-12-01 沃尔玛 SEM 广告同步（PR-SEM-1，in_review）

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `POST /v3/advertising/sem/billing-history` | 沃尔玛 API，V4 通用通道 `call_walmart`；请求体 `{"page":{"offset":页码,"limit":200}}`，全量历史；扣费为负、返还为正 | in_review |
| `POST /v3/reports/reportRequests`（SEM_PERFORMANCE）、`GET /v3/reports/reportRequests/{id}`、`GET /v3/reports/downloadReport` | 同上；请求体 `rowFilters` 按日期范围；同类报表每店每小时 1 次 | in_review |
| 任务中心 `walmart` / `walmartSemAds`（`walmart.sem_ads.v1`） | 默认关闭；打开、定时（建议每天 3 次）、补数据都在任务中心；每店扣费 / 报表各一条任务明细 | in_review |
| `ods_walmart_sem_billing_records` | 每店每天一笔扣费 / 返还；行身份 店铺 + 扣费时间；不再返回的行记 `missing_since` | in_review |
| `ods_walmart_sem_performance_daily` | 日期 × 广告活动 × 商品的展示、点击、花费、销售额；按请求日期范围覆盖 | in_review |
| `ods_walmart_sem_report_requests` | 报表请求状态和日期范围，跨运行下载 | in_review |
| `GET /api/ads/sem/billing`、`/campaigns`、`/freshness`、`/stores` | 只读，超管；账单扣费 / 返还以沃尔玛账单为准，接口数据只核对；可切人民币（财务月汇率）；`/stores`（PR-SEM-3）= 店铺下拉，只列账单 SEM 行、扣费记录、效果报表任一有数据的店，店名只从店铺维表取 | in_review |

## 2026-11-28 新品管理 Listing 独立首批采购（0103，本地候选）

读取兼容：旧采购结构缺 item_id 时保留未知历史归属；实际采购须验证 0102 字段、唯一索引及约束，未就绪禁止提交。

| 既有接口/数据 | 变更 |
|---|---|
| GET `/api/new-products/sku-progress/list` | Listing 增加 plan_label/proc_label/domestic_shipping_status；原 owner_display 保留；SKU 分页不变 |
| GET `/api/new-products/sku-progress/summary`、`/facets` | plan/proc 值取 Listing 独立状态，按 SKU 去重；ship 仍未知 |
| POST `/api/new-products/sku-progress/purchase` | 请求不变，独立 Listing claim；固定20，旧未知身份阻塞，沿用权限与签名 |
| biz_new_product_sku_purchase_plans | 0103 增加 item_id、按 Listing 唯一索引、旧事件可证回填，不丢历史 |
| 新品管理前端 | 当前行固定店铺/Item/MSKU，独立勾选及回执，保留原筛选与统计 |

来源：[数据源决策](../data-sources/decisions/sku-progress-listing-purchase-0103-decision.md)，[API](../api/sku-progress-listing-purchase-0103.md)，[SOP](../sop/sku-progress-listing-purchase-0103.md)。未执行迁移、真实采购、数据库验收或 CI。

## 2026-11-28 WooCommerce store credential configuration (approved for local acceptance)

| Interface/data set | Source/boundary | Status |
|---|---|---|
| `sys_woocommerce_stores` | NEW_SYSTEM_OWNED store metadata and Fernet-encrypted Consumer Key/Secret; audit reuses `biz_config_audit` | approved |
| `GET/POST/PUT /api/system-config/woocommerce/stores` | Protected store configuration APIs; secrets are never returned | approved |
| `POST /api/system-config/woocommerce/stores/{store_id}/test` | Explicit super-admin, bounded read-only WooCommerce products-list probe; no provider payload is persisted | approved |
| System Config WooCommerce panel | `/settings/system-config` -> Integrations tab; super-admin only | testing |

## 2026-11-28 新品管理负责人解析修复（本地候选）

既有 `GET /api/new-products/sku-progress/list`、`/summary`、`/facets` 共用账号范围内的 SKU 负责人解析：保留原 Listing `owner_ref`；缺失时通过已核实的 SKU 身份读取当前 ProductInfo `owner_name` / `owner_uid`，不跨账号、不猜测店铺负责人。列表增加可空 `owner_display`，筛选 label 使用同一解析结果，value 使用账号加已核实负责人 UID 或来源值。仅只读查询，不写 MART、不新增接口/表/任务。真实数据、性能与 CI 尚待验收。

[数据源决策](../data-sources/decisions/sku-progress-owner-resolution-20261128.md)。

## 2026-11-27 SKU进度列表、统计及筛选接入（candidate）

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `GET /api/new-products/sku-progress/list` | 0100 SKU汇总、原业务表、PMC DWS；按SKU分页，多选/日期/关键词/排序 | candidate |
| `GET /api/new-products/sku-progress/summary` | 同一账号及筛选口径；独立统计、不依赖分页 | candidate |
| `GET /api/new-products/sku-progress/facets` | 11维自排除计数、开发日期边界、未知证据保留 | candidate |
| SKU进度前端及单个采购 | 原页面样式，真实查询/提交，固定20及既有采购校验；无新外部接口 | candidate |

[数据源与实施说明](../../PRPs/sku-progress-list-facets-frontend-0100.md)。真实数据库、完整 CI 和生产验收待完成。

## 2026-11-27 SKU进度（0100，candidate）

| 接口/数据集 | 来源/边界 | 状态 |
|---|---|---|
| `mart_new_product_sku_progress_current` / `new_products.sku_progress_refresh` | 已同步SKU、Listing、广告状态；600秒差异核对；仅写新MART | candidate |
| `GET /api/new-products/sku-progress/list` | 新MART、分页业务记录、PMC计划单号；国内发货未知 | candidate |
| `POST /api/new-products/sku-progress/purchase` | LX-A4E9258A3B23，复用工作台签名和严格门禁；固定20，独立持久化防重 | candidate |

[实施及来源决策](../../PRPs/sku-progress-list-purchase-0100.md)。未实际迁移、外部调用或部署。

## 2026-11-26 审批工作台统一读取（本地候选）

`GET /api/approvals/workbench/read`：当前页审批列表、分类计数、同版本新品采购预加载；复用现有审批记录、已保存测评快照、经营事实、产品管理字段权限及月汇率。负责人缺失时复用已授权且商品身份及SKU匹配的Listing负责人；采购成本按商品管理实际页面权限、现有数据范围及成本字段权限读取。无写入、新表或外部调用。候选，待本地验收、CI 和 PR 审核。参见 `docs/api/approval-workbench-unified-read-v1.md`。

Registry Status: `draft; approved only after owner review and merge`

## 2026-11-26 打品跟踪人工判定说明校验

| 接口／数据集 | 来源与粒度 | 本轮变更及边界 | 状态／文档 |
|---|---|---|---|
| `PUT /api/new-products/tracking/decision` | 现有打品人工决策与事件；账号、店铺、Item ID | 四类人工结果均须填写至少10个非空白字符；原 reason 字段、权限、版本、锁定与存储不变，无新增物理字段 | 实现候选，待本地验收；[SOP](../sop/new-product-tracking-review-reason.md) |

## 2026-11-26 打品详情日期范围筛选

| 接口／数据集 | 来源与粒度 | 本轮变更及边界 | 状态／文档 |
|---|---|---|---|
| `GET /api/new-products/tracking/listings` | 既有 scoped_projection + saved tracking decisions；账号、店铺、Item ID；`entry = first_wfs or launch` | 前端复用公共日期选择器，传递已存在的 from/to；保留钻取、周期、权限和分页；无新增后端接口或写入 | 本地候选、待验收；[筛选说明](../sop/new-product-tracking-date-filter.md) |

## 2026-11-26 新品表现 WFS 首次可售日期筛选（候选）

| 接口 | 数据源与粒度 | 变更及边界 | 状态 |
|---|---|---|---|
| `/api/new-products/summary`、`/api/new-products/listings` | 既有 scoped_projection；授权账号/店铺/Item ID；新品表现快照首次可售日及首次可售锁定日期 | 可选双日期闭区间（LA）；分页前筛选，统计同口径；不建表、不改评分、不调用外部 API | 实现候选，待验收；[接口](../api/new-product-performance-first-wfs-filter.md)、[SOP](../sop/new-product-performance-first-wfs-filter.md) |

## 2026-11-25 Walmart SCF 通用代理 v4（内部传输）

| 接口／数据集 | 来源与粒度 | 本轮变更及边界 | 状态／文档 |
|---|---|---|---|
| `call_walmart(store_code, method, path, query, body, response_kind)` / SCF v4 | Walmart 官方 Marketplace API；独立店铺单次请求 | 内部签名通用转发；不新增业务数据集、表、公开 route、业务权限或实际调用；旧协议保留 | 实现候选，CI 与审核待完成；[PRP](../../PRPs/walmart-scf-generic-v31.md)、[集成说明](../../backend/app/integrations/walmart/INTEGRATION.md)、[交接](../delivery/walmart-scf-generic-v31-handoff-20261125.md) |

## 2026-10-28 打包审批增量登记（验收暂停）

字段纠错（负责人已批准）：arrival_received ← 同版本采购明细 ODS payload_json.quantity_entry（到货入库量）；arrival_pending ← quantity_receive（待到货量）。分别汇总原明细，不累加计划拆行或采集快照；缺字段不按差值推算。未新增物理字段，未运行修复后测试；前序测试结果不能代替此次验收。

| 接口／数据集 | 来源与粒度 | 本轮变更及边界 | 状态／文档 |
|---|---|---|---|
| `/api/pmc/domestic/packing-approval` 既有 pending、summary、orders、manual、edit-options、approve | 当前 published 入库 MART＋Listing DIM＋采购原明细 DWD＋成功同步采购明细／计划 ODS＋产品资料当前 DWD；账号、惠州仓16168、入库单、SKU、店铺、ItemID | 仅履约类型1可审批；数量比例建议；累计已到／未到；独立 split_arrival 筛选；受阻继续待审。无新端点、物理字段或迁移，无真实数据库操作，无外部调用 | 代码已修改，未合并验收；[接口](../api/pmc-domestic-packing-approval-allocation-arrival-api.md)、[决策](../data-sources/decisions/pmc-packing-approval-allocation-arrival-decision.md)、[交接](../delivery/pmc-packing-approval-allocation-arrival-handoff-20261028.md) |

上述本轮条目覆盖历史记录中“GET 不查 ODS”“类型0/1均可审批”“到货固定 unknown”的对应说明。历史执行记录保留，不表示本轮已执行同步或生产变更。

## Registry Rules Summary

- GitHub 中本文件是真源；外部表格仅是只读镜像。
- 空表不表示能力不存在；条目只有在 PR 合并且验证通过后才可为 `implemented`。
- 未知值写 `TBD` 并保持 `candidate/blocked`；Secret 只写 `secret_ref`。

## External Contract Evidence Index

| Index ID | Provider Scope | Contract Status Coverage | Source Paths | Priority Coverage | Inventory | Source Map | Notes |
|---|---|---|---|---|---|---|---|
| `contract-inventory-lingxing-walmart-v1` | Lingxing / Walmart repository evidence | `READY_FOR_PRP`, `PARTIAL_CONTRACT`, `PROVIDER_CONTRACT_MISSING`, `CONTRACT_SOURCE_CONFLICT`, `DO_NOT_USE`, `DELETED`, `NOT_WALMART`, `NEED_OWNER_DECISION` | `old-system/source/docs/lingxing/**/*.md`; `docs/integrations/lingxing-walmart-openapi/**`; existing governance/data-map registries | `P0`–`P3` as recorded by the normalized index | `docs/integrations/lingxing/API_CONTRACT_INVENTORY.csv` | `docs/integrations/lingxing/API_CONTRACT_SOURCE_MAP.md` | Evidence index only; contract class does not authorize implementation, credentials, provider traffic, or database writes. High-priority redacted snapshots are under `docs/integrations/lingxing/contracts/`. |

## External Interface Registry

| Interface ID | Provider | Interface Name | Direction | Method | Endpoint / Source Path | Auth Type | Secret Ref | Business Purpose | Platform / Store Scope | Sync Type | Sync Cadence | RAW Required | RAW Storage Location | Standardized Layer | Core Table | Read Model | Backend API | Frontend Page | Permission Key | Owner | Status | PRP | PR | Last Updated | Risk / Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ext-lingxing-fx-rate-v1` | Lingxing | 领星月汇率（LX-C6759B059E67） | Outbound business read | POST | `/erp/sc/routing/finance/currency/currencyMonth` | Existing Lingxing Token Manager and query-sign client | `secret_ref` only | 全系统统一汇率来源，折人民币只用 `my_rate` | 公司级，不分店；`source_account_ref` 只用于治理配置 | Governed Integration Sync，一个月一次请求，往回 13 个月 | 手动触发；每周一上海时间 02:00（默认关闭，打开同步时一起开） | Yes | `ods_api_raw_blobs`、`ods_api_raw_request_refs` | L4 FACT | `fact_lingxing_fx_rate` | `app/modules/fx_rates/reader.py` | 无（内部读取）；任务中心手动触发 | 无新增页面 | 沿用任务中心权限 | rocky | approved；默认关闭，未上线 | `PRPs/lingxing-fx-rate-v1.md` | TBD | 2026-11-05 | 生产开启和首次运行要单独授权；某月没有汇率时不兜底 |
| `ext-lingxing-wfs-profit-order-v1` | Lingxing | Walmart WFS settlement order report | Outbound business read | POST | `/basicOpen/multiplatform/profit/report/order` | Existing Lingxing Token Manager and query-sign client | `secret_ref` only | Collect traceable order-level WFS settlement evidence, calculate actual unit fees, and drive review-only anomaly candidates | Dynamic authorized `source_account_ref` and exact Lingxing multi-platform `store_id` used as request `sids`; never infer from Walmart external ID, `storeName` or cross-store MSKU | Governed multi-store paginated Integration Sync with exact store/window collection proof and non-overlapping date split | Daily-capable T-2/60-day window, but schedule and outbound are default disabled | Yes | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | `gov_wfs_settlement_collections` + collection-bound `fact_walmart_wfs_fee_actual` | Existing Product Management/Daily Sales/WFS case tables + append-only `ops_wfs_fee_detection_evidence` | Existing WFS alert/case APIs plus read-only detection preview | `/warehouse/wfs-fee-alert` | Existing Integration Sync execution boundary; preview restricted to real super-admin and account scope | Project Owner | `approved_for_implementation` | `PRPs/wfs-fee-anomaly-auto-detection-v1.md` | `#257` | 2026-10-27 | Remote `6695114a` CI 13/13 passed; local unpushed `064bad82` adds exact-scope read-only probe, explicit current-only standard blocking and partial-run failure semantics, so remote CI must rerun after authorized push. No real provider/Token request, database access or production validation occurred. Offline contract calls `platformLogisticsAmount` generic platform logistics and separately exposes WFS fields, so scope remains unverified. Production migration/collection/case write/schedule/deploy and current-only/default standard fee use remain blocked pending separate evidence and approvals. |
| `ext-walmart-monitor-result-push-v1` | Walmart Product Status monitor | Unified logical-check RAW event | Inbound event push | POST | `/api/integrations/walmart-monitor/raw-events` | Dedicated bearer service token; exact route only | `secret_ref` only | Preserve complete monitor evidence for replay and later analysis | Target keys carry opaque `source_account_ref + store_id + item_id`; receiver writes RAW only | Producer outbox push | After each completed logical check with bounded retry | Yes | `raw_walmart_monitor_events` | None in this PR | None | None | Same protected receiving endpoint | None | `integrations:walmart-monitor:write` | Project Owner | `approved_for_implementation` | `PRPs/walmart-monitor-raw-ingestion.md` (Approved) | TBD | 2026-10-22 | One event contains Chrome/Decodo/fallback attempts; no external call, RAW read API, business write, historical import or production authorization |
| `ext-lingxing-p0-raw-candidates` | Lingxing | P0 RAW endpoint allowlist | Inbound | POST | `/basicOpen/multiplatform/walmart/list`<br>`/basicOpen/platformStatisticsV2/saleStat/pageList`<br>`/erp/sc/routing/data/local_inventory/batchGetProductInfo`<br>`/pb/mp/shop/v2/getSellerList`<br>`/basicOpen/multiplatform/profit/report/order` | Lingxing Token Manager；client integration implemented in PR #51 | `secret_ref` only | 为获批 P0 业务响应保存脱敏、可回放 RAW 证据 | 代码不硬编码；真实调用必须显式传入非空 store allowlist | Bounded capture implementation scope | None；真实运行另行批准 | Yes | `storage-raw-lingxing-api-candidate` | None approved | None | None | None | None | Default deny；reserved `lingxing_raw:write` / `lingxing_raw:read` | Project Owner | `approved` | `PRPs/lingxing-raw-foundation.md` | `#43` planning；`#44` approval；`#51` client Token integration (`e946503`) | 2026-09-11 | Client Token Manager integration 已通过 mock-only PR #51 合并；真实业务调用和 P0 sampling 仍未批准或验证；`page_size <= 3`、`max_pages = 1`、禁止 full sync 和认证明文存储 |
| `ext-lingxing-auth-access-token-candidate` | Lingxing | 获取 access_token 与 refresh_token | Outbound auth request | POST | `/api/auth-server/oauth/access-token` | AppID/AppSecret credential exchange | `secret_ref` only | 为后端 Token Manager 获取短期访问令牌 | Enterprise credential scope；不涉及 store scope | On demand；internal client implemented, default disabled | None | No | None；Token 明文禁止写 RAW | None | None | None | None | None | Backend internal only；不暴露业务 API | Project Owner | `implemented` | `PRPs/lingxing-token-manager.md` | `#46` evidence；`#47` approval；`#48` implementation；`#49` controlled validation（`0032e4e`）；worker-lifecycle repair PR TBD | 2026-10-16 | Backend MVP 已在 PR #48 合并；2026-09-11 controlled validation 仅确认 GetToken 成功、Token 字段存在及 `expires_in` 观察值 `7199`/`7092` 与当前按秒处理兼容；不构成固定两小时 SLA；当前修复让同一 worker 进程复用 Token snapshot，避免每个调度 run 都重新 GetToken；未写 RAW/DB/Redis，未记录凭据 |
| `ext-lingxing-auth-refresh-token-candidate` | Lingxing | 续约接口令牌 | Outbound auth request | POST | `/api/auth-server/oauth/refresh` | AppID + single-use refreshToken | `secret_ref` only | 为后端 Token Manager 刷新访问令牌 | Enterprise credential scope；不涉及 store scope | On demand；internal client implemented, default disabled | None | No | None；Token 明文禁止写 RAW | None | None | None | None | None | Backend internal only；不暴露业务 API | Project Owner | `implemented` | `PRPs/lingxing-token-manager.md` | `#46` evidence；`#47` approval；`#48` implementation；`#49` controlled validation（`0032e4e`）；worker-lifecycle repair PR TBD | 2026-10-16 | 2026-09-11 controlled validation 确认 RefreshToken 成功、refresh token 与 snapshot 轮换且旧 refresh token 未复用；立即刷新时 access token 字符串未变化，因此不得以字符串变化作为成功条件；当前修复仍仅使用进程内 lock/single-flight，不增加 Redis/DB 或跨实例共享，也未记录凭据 |
| `ext-lingxing-product-list-candidate` | Lingxing | 查询本地产品列表 | Outbound business read | POST | `/erp/sc/routing/data/local_inventory/productList` | Query Params signing implemented in PR #57；credential values remain behind `secret_ref` | `secret_ref` only | 服务器正式 ProductList-only 分页同步，保存 RAW/request evidence 并发布 Lingxing SKU identity | 官方 endpoint 未列 store/seller/company/warehouse 参数；当前授权仅限既有账号范围，不建立 store-level scope | Formal server paginated sync | Manual and Owner-configured automatic schedule through the common Celery scheduler | Yes | `APPLICATION_DATABASE` database: `ods_api_raw_blobs` + `ods_api_raw_request_refs` | `APPLICATION_DATABASE` database: `ods_lingxing_productlist_sku_refs` -> `dwd_lingxing_sku_identity_index` | Existing Product Core remains separate | None | Protected integration trigger/status APIs only | Sync Task page | `integrations:execute` and protected metadata reads | Project Owner | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#57` client；`#61` governance；`#176` automatic scheduling | 2026-10-01 | ProductList and required Token only；PR #176 added queue/scheduler runtime；this repair adds the common five-minute lease, per-page heartbeat, and bounded legacy orphan recovery；no legacy MySQL, new table, migration, or additional provider endpoint |
| `ext-lingxing-batch-product-info-candidate` | Lingxing | 批量查询本地产品详情 | Outbound business read | POST | `/erp/sc/routing/data/local_inventory/batchGetProductInfo` | Endpoint-specific real auth and request-field selection remain unverified；implementation transport stays disabled | `secret_ref` only | 已合并 SKU 详情 RAW-first/DWD/DWS skeleton；contract-aligned fixture publication extension pending review | Non-secret `source_account_ref`；no inferred store scope | `id_batch_page` dry-run/mock/fixture only | Disabled；real cadence requires separate Owner approval | Yes | `storage-ods-api-raw-blobs-planned` + request refs | `dwd_lingxing_sku_product_info_*` foundation | Product Core remains manual authority；`OD-ProductInfo-Bootstrap-01` permits only minimal exact-SKU create/link | `dws_sku_base_profile_current` foundation | Implemented backend-only SKU contracts | None；backend-only | `integrations:execute` / protected SKU read keys | Project Owner | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` (`e8bc130`) | 2026-09-14 | Contract snapshots `productinfo-lx-bb8d0df598af.md` and `productinfo-lx-dcb0c142100b.md` support offline response parsing；real parameters, Token, provider calls and schedule remain blocked |
| `ext-lingxing-domestic-warehouse-list` | Lingxing | 国内仓仓库列表 | Outbound business read | POST | `/erp/sc/data/local_inventory/warehouse` | Gate 2 query-sign；handler on `dev` | `secret_ref` only | Append-only ODS `ods_lingxing_domestic_warehouses` | `source_account_ref` | `domesticWarehouseList` | Owner CLI；默认不调度 | Yes | `ods_api_raw_*` + ODS | Alembic `0047` adopt | None | None | None | `integrations:execute` | Project Owner | `candidate` | `docs/delivery/domestic-warehouse-ods-tables.md` | TBD | 2026-10-19 | 生产四表可能已手工创建；0047 校验不 stamp |
| `ext-lingxing-domestic-inventory-details` | Lingxing | 国内仓库存明细 | Outbound business read | POST | `/erp/sc/routing/data/local_inventory/inventoryDetails` | Gate 2 query-sign | `secret_ref` only | ODS `ods_lingxing_domestic_inventory` | `source_account_ref` | `domesticInventoryDetails` | Owner CLI | Yes | same | `0047` | None | None | None | `integrations:execute` | Project Owner | `candidate` | same doc | TBD | 2026-10-19 | Index `ix_ods_domestic_inventory_wh_sku` |
| `ext-lingxing-domestic-batch-detail-list` | Lingxing | 国内仓批次明细 | Outbound business read | POST | `/erp/sc/routing/data/local_inventory/getBatchDetailList` | Gate 2 query-sign | `secret_ref` only | ODS `ods_lingxing_domestic_batches` | `source_account_ref` | `domesticBatchDetailList` | Owner CLI | Yes | same | `0047` | None | None | None | `integrations:execute` | Project Owner | `candidate` | same doc | TBD | 2026-10-19 | 看板 DWD 来自收货 ODS，非本表直读 |
| `ext-lingxing-domestic-batch-statement-list` | Lingxing | 国内仓批次流水 | Outbound business read | POST | `/erp/sc/routing/data/local_inventory/getBatchStatementList` | Gate 2 query-sign | `secret_ref` only | ODS `ods_lingxing_domestic_inventory_events` | `source_account_ref` | `domesticBatchStatementList` | Owner CLI；≤90d | Yes | same | `0047` | None | None | None | `integrations:execute` | Project Owner | `candidate` | same doc | TBD | 2026-10-19 | `statement_id` nullable |
| `ext-lingxing-walmart-bill-statement-v1` | Lingxing | 沃尔玛账单明细列表（LX-727003CFF7B4） | Outbound business read | POST | `/basicOpen/multiplatformFinance/walmart/bill/statement/list` | Existing Lingxing Token Manager | `secret_ref` only | 回款对账 / 现金利润 / 结算利润共用的账单底数，只拉一次 | 系统里的领星沃尔玛店铺（`dim_lingxing_stores`），`sids` 一次一店 | Governed per-store paginated Integration Sync（offset/length ≤ 200，按交易日期分月），默认关闭 | 手动同步（回款对账页面）+ 每周三上海 03:00 重拉最近 35 天；回填 2026-10-01 起（Rocky 11-10；均需负责人授权打开） | Yes | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | L3 ODS | `ods_lingxing_walmart_bill_lines` | `mart_walmart_bill_periods` | `GET /api/finance/walmart-bills/periods`；`GET` / `POST /api/finance/walmart-bills/sync` | `/finance/settlement-reconciliation`（PR-2） | `page:finance:settlement-reconciliation:view`；手动同步 `action:finance:settlement-reconciliation:sync` | Rocky 侧代码 AI（财务板块） | `in_review`；默认关闭，未上线 | `PRPs/finance-walmart-settlement-sync-v1.md` | TBD | 2026-11-08 | Rocky 2026-11-08：只用这一个接口（payout/list 不接）；`startDate/endDate` 按交易日期筛（10-26 本地数据核对）；行身份 = 组合键 + 同键出现序号；时间段拉完后消失的行标 missing 不删；长账单自动往前补拉；收货地址不入业务层 |
| `ext-lingxing-walmart-bill-payout-v1` | Lingxing | Walmart 回款明细列表（LX-63E99B54ED72） | Outbound business read | POST | `/basicOpen/multiplatformFinance/walmart/bill/payout/list` | Existing Lingxing Token Manager and query-sign client | `secret_ref` only | 结算对账的平台侧「每期打款汇总」 | 同上 | Governed per-store paginated Integration Sync，默认关闭 | 与账单同节奏 | Yes | `ods_api_raw_blobs` + refs | `ods_lingxing_walmart_bill_payouts` | 同 | `mart_walmart_settlement_periods`（payout 侧字段） | PR-C | 同上 | 同上 | 同上 | `cancelled`（Rocky 2026-11-08：只用账单接口，不接回款明细） | 同上 | TBD | 2026-11-08 | 无真实 JSON 样例；实现前需一次受控只读探测（一店一月一页）确认字段与分页 |
| `ext-walmart-recon-report-payment-summary-v1` | Walmart Marketplace API（按店铺路由） | 对账报表可用日期 + 对账报表第一页的 `PaymentSummary`（每期实际打款） | Outbound business read | GET | `/v3/report/reconreport/availableReconFiles`<br>`/v3/report/reconreport/reconFileJson`（offset 从 0 按 nextOffset 推进, noOfRecords=500） | 公共网关或原通道；业务层只允许这两个路径 | 云函数侧 SSM，主系统不存凭据 | 回款对账「应付」以沃尔玛实际打款额为准（领星账单不含保证金扣留 / 释放等账户级交易） | `reviewed_store_id_map` 的店铺，一次一店 | Celery 任务 `walmart_bills.recon_payout_sync`：每店 1 次可用日期 + 缺期与不完整期逐页获取；逐页保存点、每期单独提交 | 开关默认关；打开后每周三上海 04:30（领星账单同步后）+ 页面「拉沃尔玛打款额」；只拉账单日 ≥ 2026-11-01（Rocky 11-26） | Yes | `raw_walmart_recon_report_pages` | — | — | `mart_walmart_bill_periods`（`walmart_*`、`payable_source`） | `POST /api/finance/walmart-bills/recon-payout-sync` | `/finance/settlement-reconciliation` | 手动同步 `action:finance:settlement-reconciliation:sync` | Rocky 侧代码 AI（财务板块） | `in_review`；默认关闭 | `docs/data-sources/decisions/finance-walmart-recon-payout-decision.md` | #368 | 2026-11-26 | 历史补页不改应付和审核。首次写入或显式刷新时，已配对 / 审核过的期应付变化 > 0.01 → 追加 `reset` 事件退回待初审 |
| `ext-lingxing-fin-shipping-list-v2` | Lingxing | 查询平台仓发货单列表 v2（LX-9D5A176AC470） | Outbound business read | POST | `/basicOpen/multiplatform/query/shippingList` | Existing Lingxing Token Manager and query-sign client | `secret_ref` only | 结算利润 / 订单审核的发货单当前状态（物流商、渠道、发货时间） | `platformCodes=["10008"]` 只查 Walmart；`storeIds` 一次一店（`dim_lingxing_stores`） | Governed per-store paginated Integration Sync（offset/length ≤ 100，按发货时间 `timeField=2`），默认关闭 | 手动 + 每周三上海 04:00 重拉最近 90 天；回填 2026-05-01 起（均需负责人授权） | Yes | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | L3 ODS | `ods_lingxing_fin_shipping_lists` | PR-3 计算读取 | 任务中心 | 无新增页面 | 沿用任务中心权限 | Rocky 侧代码 AI（财务板块） | `in_review`；默认关闭，未上线 | `PRPs/finance-settlement-profit-v3.md` §10 PR-2 | TBD | 2026-11-26 | 决策 `docs/data-sources/decisions/finance-settlement-profit-pr2-sync-decision.md`；内容没变不动 `updated_at`（明细同步靠它判断重拉） |
| `ext-lingxing-fin-shipping-detail-v1` | Lingxing | 查询平台仓发货单详情（LX-418571887440） | Outbound business read | POST | `/basicOpen/multiplatform/query/shippingDetail` | Existing Lingxing Token Manager and query-sign client | `secret_ref` only | 发货单 × MSKU 的货本：采购价、出库头程、头程费用、税、单位成本（PRP §8.3） | 一张发货单一次请求，单号来自 `ods_lingxing_fin_shipping_lists`（已发货、在窗内、没有明细或发货单比明细新） | Governed Integration Sync，一次运行每店最多 `max_pages`（默认 2000）张，默认关闭 | 手动 + 每周三上海 05:00（错开在发货单、出库单之后）；回填同上 | Yes | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | L3 ODS | `ods_lingxing_fin_shipping_detail_items` | PR-3 计算读取 | 任务中心 | 无新增页面 | 沿用任务中心权限 | Rocky 侧代码 AI（财务板块） | `in_review`；默认关闭，未上线 | `PRPs/finance-settlement-profit-v3.md` §10 PR-2 | TBD | 2026-11-26 | 同一 MSKU 在一张单里出现多次把发货量加总、单价取第一条；货币只给符号，￥→CNY、$→USD |
| `ext-lingxing-fin-wms-outbound-v1` | Lingxing | 查询销售出库单列表（LX-FD9302CF208A） | Outbound business read | POST | `/erp/sc/routing/wms/order/wmsOrderList` | Existing Lingxing Token Manager and query-sign client | `secret_ref` only | 非 WFS 自发货订单的尾程物流费用（PRP §8.5），按平台订单号 | `sid_arr` 一次一店（`dim_lingxing_stores`）；`time_type=update_at` | Governed per-store paginated Integration Sync（page/page_size ≤ 200），默认关闭 | 手动 + 每周三上海 04:30；回填同上 | Yes | `ods_api_raw_blobs` + `ods_api_raw_request_refs`（收件人等个人信息落库前删除） | L3 ODS | `ods_lingxing_fin_wms_outbound_orders` | PR-3 计算读取 | 任务中心 | 无新增页面 | 沿用任务中心权限 | Rocky 侧代码 AI（财务板块） | `in_review`；默认关闭，未上线 | `PRPs/finance-settlement-profit-v3.md` §10 PR-2 | TBD | 2026-11-26 | 2026-10-26 拉取过 2026-05~08 作对照（单数与本地归档一致，数字不入库）；`platform_order_no` 取数组第一个；`items` 只留计算要用的键 |
| `ext-lingxing-wfs-cost-valuation-detail` | Lingxing | 查询WFS成本计价明细（`LX-8437AD0BCB9E`，手工键） | Outbound business read | POST | `/basicOpen/multiplatform/wfs/cost/valuation/detail` | query-sign（与其他 basicOpen 接口一致；适用性待探测） | `secret_ref` only | WFS 库存出入流水（含丢失 / 损坏 / 找回原因码与成本），供库存索赔与结算利润 V3（原 V2，2026-11-24 由 V3 取代） | `source_account_ref`；全店铺（不传 sidList）；不传 businessType | `wfsCostValuationFlow`（`lingxing.wfs.cost_valuation_flow.v1`） | 默认关闭（is_enabled=false、schedule_enabled=false）；开启后建议每日滚动 60 天；窗口 ≤92 天 | Yes | `ods_api_raw_*` | ODS | `ods_lingxing_wfs_cost_valuation_flow`（Alembic `20261126_0098_wfs_cost_valuation_flow`） | None（PR 2 读时计算） | None（PR 2） | None（PR 3） | `integrations:execute` | Project Owner（rocky） | `candidate` | `PRPs/wfs-inventory-claim.md`；`docs/data-sources/decisions/warehouse-wfs-inventory-claim-decision.md` | 库存索赔 PR 1 | 2026-11-03 | 流水号不唯一、跨批次会变；身份键 (raw_request_ref_id, source_item_ordinal)；按窗口整段替换 is_current；首次开启与补历史须 rocky 书面同意；时区、币种待探测 |
|  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |

## Internal Backend API Registry

2026-11-24 商品计划店铺展示与筛选（本地待验收）：既有 GET `/api/operations/plans/products` 新增 `store_names`（字符串数组）并返回当前关联店铺数量 `store_count`；既有 `store_id` 参数支持逗号分隔多选、任一店铺匹配。GET `/api/operations/plans/options` 的 `stores` 来自 `mart_listing_management_current`，按当前计划周期、Item ID、store_id 去重并统计计划数。保持完整商品账号授权及商品级计划金额口径，不新增接口、物理字段或迁移。


2026-10-19 国内仓增量：负责人已确认补齐选项和当前产品负责人筛选，PRP 为 `PRPs/pmc-domestic-filter-options.md`，数据源决策为 `docs/data-sources/decisions/pmc-domestic-filter-options-decision.md`。本地实现和合成测试不等于已合并或部署；既有批次接口新增重复 `owner_uid`（最多50项），列表与统计共同查询SKU身份和当前负责人DWD，数据范围不变，不新增表/同步/写操作。

| API ID | Method | Route | Purpose | Source Layer | Read Model / Table | Permission Key | Data Scope | Frontend Page | Status | PRP | PR | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `api-walmart-monitor-raw-events-v1` | POST | `/api/integrations/walmart-monitor/raw-events` | Validate and append one unified monitor RAW event; atomically project every stable target identity | L0/L1 → L2 RAW → L3 standardized → L9 monitor projection | `raw_walmart_monitor_events`, `std_walmart_monitor_listing_observations`, `mart_walmart_monitor_listing_current` | `integrations:walmart-monitor:write` | Dedicated machine principal; no RAW read scope or human page | None | `approved_for_implementation` | `PRPs/walmart-monitor-raw-ingestion.md`; `PRPs/walmart-monitor-listing-projection.md` | TBD | Idempotency-Key must equal event_id; exact replay is safe, changed replay conflicts; one Item observation may project to multiple account/store identities; never writes `mart_listing_management_current` |
| `api-walmart-monitor-target-source-v1` | GET | `/api/integrations/walmart-monitor/targets` | 稳定分页提供未归档 Listing 监控目标、负责人、来源类目、可空 WFS 库存和预留资格字段 | L9 MART + L3 DWD | `mart_listing_management_current`、`listing_archive_states`（仅归档过滤）、`dwd_lingxing_sku_identity_index`、`dwd_lingxing_sku_product_info_current`（仅负责人唯一兜底） | `integrations:walmart-monitor:read` | 独立 machine principal；仅读取未归档 Listing MART 行；只返回获批字段 | None；machine-to-machine | `approved_for_implementation` | `PRPs/walmart-monitor-target-source.md` | TBD | `source_account_ref + store_id + item_id` 稳定排序；Listing 负责人为空时按同账号+SKU取唯一当前负责人，歧义保持空；返回行 V1 `monitoring_eligible=true`；不会写库、触发同步或调用外部 API；本分支待评审，未部署 |
| `api-pmc-domestic-filter-options-v1` | GET | `/api/pmc/domestic/filter-options` | 可见收货批次的店铺与当前产品负责人选项 | Existing DWD + DIM | `dwd_domestic_receipt_batch`, `dwd_domestic_receipt_batch_link`, `dim_lingxing_stores`, `dwd_lingxing_sku_identity_index`, `dwd_lingxing_sku_product_info_current` | `pmc:domestic-batch:read` / existing page policy | Trusted source-account scope; fail closed | 国内仓批次看板 `ReportFacetSelect` | `approved_for_implementation` | `PRPs/pmc-domestic-filter-options.md` | TBD | 本地实现待评审合并；value为ID/UID，名称仅展示；歧义不猜，不返回跨模块数量；无外部API/写入 |
| `api-rbac-user-data-scopes-v2` | GET/PUT | `/api/settings/rbac/users/{user_id}/data-scopes` | 查看或替换单个普通用户的数据范围，并返回 user/role 有效来源 | IAM/Governance | `app_user_data_scopes`, `app_role_data_scopes`, governance-configured source accounts, `iam_audit_events` | `page:settings:user-management:view` + `action:settings:user-management:configure-data-scope` | 管理动作受 grant boundary；精确 `source_account` 必须已登记；普通管理员不能授予超出自身有效范围的值 | 用户管理 | `approved` | N/A — Owner-authorized RBAC post-0041 hardening | `#226` | Current branch ready for review, not merged/implemented；GET/PUT 都要求 page + 高风险 action；`*` 需前端二次确认，后端仍校验；不返回业务数据或 secret |
| `api-product-list` | GET | `/api/v1/products` | 分页查询内部 SKU 产品 | L4 Core, manual-write exception | `products`; optional listing filters join `product_platform_listings` | `products:read` | Future `platform + store_name`; trusted module provider required, absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; no legacy runtime source, external API or read model |
| `api-product-detail` | GET | `/api/v1/products/{product_id}` | 查询单个内部 SKU 产品 | L4 Core, manual-write exception | `products` | `products:read` | Trusted Product module scope; absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; product response excludes listing collection |
| `api-product-create` | POST | `/api/v1/products` | 人工创建一个产品 | L4 Core, manual-write exception | `products` | `products:create` | Trusted Product module scope; absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; API-only write, no bulk/import/direct DB path |
| `api-product-update` | PATCH | `/api/v1/products/{product_id}` | 人工更新一个产品 | L4 Core, manual-write exception | `products` | `products:update` | Trusted Product module scope; absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; no delete, restore or version rollback |
| `api-product-options` | GET | `/api/v1/products/options` | 返回 MVP 静态平台选项 | L5 Reference, in-code approved enum | N/A | `products:read` | Trusted Product module scope; absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; only `walmart`, `amazon`, `temu`, `other`; no speculative reference table |
| `api-product-listings-list` | GET | `/api/v1/products/{product_id}/listings` | 分页查询产品的平台销售关系 | L4 Core, manual-write exception | `product_platform_listings` | `product_listings:read` | Future `platform + store_name`; trusted module provider required, absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; no external API or sync |
| `api-product-listing-create` | POST | `/api/v1/products/{product_id}/listings` | 人工创建一个平台销售关系 | L4 Core, manual-write exception | `product_platform_listings` | `product_listings:create` | Future `platform + store_name`; trusted module provider required, absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; one relation per request, no import/direct DB path |
| `api-product-listing-update` | PATCH | `/api/v1/products/{product_id}/listings/{listing_id}` | 人工更新一个平台销售关系 | L4 Core, manual-write exception | `product_platform_listings` | `product_listings:update` | Future `platform + store_name`; trusted module provider required, absent provider fails closed | `products_product_management` | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; no delete, external sync or bulk update |
| `api-integration-interfaces-list-v1-planned` | GET | `/api/integrations/interfaces` | 分页读取安全的外部接口元数据 | Governance | `gov_integration_interfaces` | `integrations:read` | Catalog metadata；不返回 credential/base URL | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | 当前分支 contract 已准备；待复审/合并，不标记 implemented |
| `api-integration-sync-configs-list-v1-planned` | GET | `/api/integrations/sync-configs` | 分页读取安全同步配置 | Governance | `gov_integration_sync_configs` | `integrations:read` | Trusted `source_account_ref` scope；fail closed | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Excludes credentials and real-call controls |
| `api-integration-sync-config-update-v1-planned` | PATCH | `/api/integrations/sync-configs/{id}` | 更新安全调度/分页配置 | Governance | `gov_integration_sync_configs`, safe application audit record | `integrations:update` | Trusted account scope；actor/request ID/changed-field-name audit；no values | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Cannot update credentials, source account, interface, or enable real transport |
| `api-integration-sync-config-run-v1-planned` | POST | `/api/integrations/sync-configs/{id}/run` | 创建 manual sync run | Governance | `gov_integration_sync_runs` | `integrations:execute` | Trusted account scope；disabled outbound fails closed | None；backend-only | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | Returns 202 run metadata；route does not call provider inline；ProductList real execution requires the 2026-09-13 Source Decision and merged follow-on implementation |
| `api-integration-sync-run-retry-v1-planned` | POST | `/api/integrations/sync-runs/{id}/retry` | 由失败/取消 run 创建 retry run | Governance | `gov_integration_sync_runs` | `integrations:execute` | Trusted account scope；new idempotency key and audit reason | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Shares common execution chain |
| `api-integration-sync-config-backfill-v1-planned` | POST | `/api/integrations/sync-configs/{id}/backfill` | 创建 bounded UTC backfill run | Governance | `gov_integration_sync_runs` | `integrations:execute` | Trusted account scope；Owner-approved source window | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | V1 contract only；no real backfill execution authorized |
| `api-integration-sync-runs-list-v1-planned` | GET | `/api/integrations/sync-runs` | 分页查询同步 run | Governance | `gov_integration_sync_runs` | `integrations:read` | Trusted account scope；safe counters/errors only | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | No raw values or ID lists |
| `api-sync-failures-v1` | GET | `/api/integrations/sync-failures` | 运行级同步异常巡检 | L12 → L9 | `gov_integration_sync_runs` | `page:data-center:task-center:view` | 授权来源账号；仅异常摘要 | API 文档 → 同步异常巡检 | `approved_for_implementation` | `PRPs/sync-patrol.md` | `docs/api/sync-patrol.md` | 时间窗最多 24 小时，无请求参数原文或密钥 |
| `api-integration-sync-run-detail-v1-planned` | GET | `/api/integrations/sync-runs/{id}` | 查询同步 run 详情 | Governance | `gov_integration_sync_runs`, events | `integrations:read` | Trusted account scope | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Sanitized metadata only |
| `api-integration-sync-run-work-items-v1-planned` | GET | `/api/integrations/sync-runs/{id}/work-items` | 查询分页/批次工作单元 | Governance | `gov_integration_sync_run_work_items` | `integrations:read` | Trusted account scope | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Safe params only；no complete ID list |
| `api-integration-sync-run-raw-refs-v1-planned` | GET | `/api/integrations/sync-runs/{id}/raw-request-refs` | 查询 RAW request/blob 元数据 | L2/Governance | `ods_api_raw_request_refs`, `ods_api_raw_blobs` metadata | `integrations:raw_metadata:read` | Trusted account scope；high-sensitivity metadata | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Must never return `payload_json`, source values, or archive URI value |
| `api-product-skus-list-v1-candidate` | GET | `/api/products/skus` | 分页查询 Lingxing SKU identity/current profile | L6/L3/L9 | Identity + DWD current + DWS current | `products:read` | Trusted source-account scope；fail closed | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | 当前分支 persisted-projection contract 已准备；待复审/合并，不标记 implemented |
| `api-product-sku-detail-v1-candidate` | GET | `/api/products/skus/{sku_id}/detail` | 查询 SKU 详情、图片、标签和共享计算 | L6/L3/L9 | Identity, DWD current/children, DWS current | `products:read`; costs additionally `products:cost:read` | Trusted account scope；staff fields excluded by default | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | No RAW fallback or request-time calculations |
| `api-product-sku-sync-history-v1-candidate` | GET | `/api/products/skus/{sku_id}/sync-history` | 查询 SKU 同步历史元数据 | Governance/L3 | Runs, work items, snapshots | `products:sync_history:read` | Trusted account scope | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Metadata only |
| `api-product-sku-raw-lineage-v1-candidate` | GET | `/api/products/skus/{sku_id}/raw-lineage` | 查询 SKU RAW-to-DWD/DWS lineage 元数据 | L12/L2 | `gov_data_lineage` + RAW metadata | `products:raw_lineage:read` | Trusted account scope；high sensitivity | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | No RAW payload/source value/archive credential |
| `api-product-sku-platform-listings-v1-candidate` | GET | `/api/products/skus/{sku_id}/platform-listings` | 通过 confirmed mapping 读取现有 Product listing | L6/L4 | Identity `product_id` -> `product_platform_listings` | `products:read` | Account scope plus existing Product scope | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Unmapped returns empty；never infer by SKU string |
| `api-product-sku-cost-history-v1-candidate` | GET | `/api/products/skus/{sku_id}/cost-history` | 查询 source snapshot 成本历史 | L3 | Detail snapshots | `products:cost:read` | Trusted account scope；field-sensitive and audited | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Currency fields follow the Owner Source Decision；no FX calculation |
| `api-product-sku-operation-logs-v1-candidate` | GET | `/api/products/skus/{sku_id}/operation-logs` | 查询 SKU 同步/解析操作事件 | L12/Governance | Run events + parse jobs | `products:operation_logs:read` | Trusted account scope | None；backend-only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | V1 excludes general Product CRUD audit history |
| `api-product-management-bff-list-v1` | GET | `/api/product-management/skus` | Bounded Product Management BFF rows | L4/L6/L3/L9 | Active identity + optional Product Core + ProductInfo current/image/source tags + DWS projections + manual_product_sales_specs.value as sales_spec | `products:read`; monetary fields additionally `products:cost:read` | Trusted Product and source-account scopes; fail closed | Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Stable server pagination/sort; exact case-preserving batch search is server-filtered and capped at 1,000; persisted data only; no route-time provider/RAW access |
| `api-product-management-bff-summary-v1` | GET | `/api/product-management/skus/summary` | Count-only Product Management statistics for current filters | L6/L3 | Active identity + ProductInfo current/image/source tags + DWS quality score | `products:read` | Same Product and source-account scope and filters as list | Product Management statistics cards | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Total comes from filtered active identities; no current-page derivation or business-field values |
| `api-product-management-bff-detail-v1` | GET | `/api/product-management/skus/{sku_id}` | Active identity with optional Product/detail/image/tag/pricing composition | L4/L6/L3/L9/L10 | Current projections + manual_product_sales_specs.value as sales_spec | `products:read`; costs additionally `products:cost:read` | Product + source-account scope; `{sku_id}` is internal identity UUID | Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Staff fields excluded by default; no history/RAW preload |
| `api-product-management-options-v1` | GET | `/api/product-management/options` | Approved grade/status/tag options | L5/L10 | Static allowlists + active `manual_product_tags` | `products:read` | Product scope | Future existing Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | No unscoped business-row distinct scan |
| `api-product-management-export-v1` | POST | `/api/product-management/skus/export` | Bounded export request contract | BFF | Same approved persisted projections | `products:export` + `products:read` | Same Product/source-account/field scope; max 5000 | Future existing Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | V1 returns `not_implemented_safe`; no file is generated |
| `api-product-management-pricing-rules-v1` | GET/PUT | `/api/product-management/pricing-rules` | Read/publish immutable pricing rule versions | L5/G5 | `ref_product_pricing_rule_versions` | `products:pricing_rules:read/update` | Product + explicit source-account scope; protected config writers | Future settings surface | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Transactional rollover closes the prior open version; partial unique index prevents concurrent open versions; no bundled real WFS rate |
| `api-product-management-recalculate-v1` | POST | `/api/product-management/skus/recalculate-pricing` | Bounded preview/execute pricing recalculation | L9 | `product_pricing_recalculation_runs` + `dws_product_management_pricing_current` | `products:pricing:recalculate` + `products:read` | Product/source-account scope; max 100 identities | Future existing Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Preview is default and writes only a safe run; execute may update current pricing; zero-result runs persist; idempotency is principal/account/capability/mode scoped |
| `api-product-management-pricing-breakdown-v1` | GET | `/api/product-management/skus/{sku_id}/pricing-breakdown` | Persisted pricing status/version/components | L9 | `dws_product_management_pricing_current` | `products:read`; components additionally `products:cost:read` | Product/source-account/field scope | Future existing Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | No RAW/provider response; missing rule is safe 424 |
| `api-product-management-table-view-v1` | GET/PUT | `/api/user-table-views/product-management` | Principal-owned column keys and widths | Application state | `user_table_views` | `products:read` / `products:table_views:update` | Trusted principal owner only | Future existing Product Management page | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Allowlisted UI metadata only; no SKU/filter/business data |
| `api-pmc-purchase-board-v1` | GET | `/api/pmc/purchase/board` | 采购看板列表（采购单明细行 × 计划） | L9 DWS | `dws_purchase_board` | `pmc:purchase:read` | Trusted source-account scope; fail closed | `/pmc/purchase-board` PurchaseBoardPage (Gate 4a, #171) | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | #159 (API), #171 (page) | Read-only; no ODS/RAW; plans not yet ordered are not rows |
| `api-pmc-purchase-board-summary-v1` | GET | `/api/pmc/purchase/board/summary` | 采购看板七张统计卡 | L9 DWS + L6 DWD plan | `dws_purchase_board`, `dws_purchase_sku_cycle`, `dwd_purchase_plan` | `pmc:purchase:read` | Trusted source-account scope | `/pmc/purchase-board` 统计卡 (Gate 4a, #171) | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | #159 (API), #171 (page) | Request-time aggregates over filtered DWS rows |
| `api-pmc-purchase-order-detail-v1` | GET | `/api/pmc/purchase/orders/{order_sn}` | 采购单详情（单头 + 明细×ItemID + 收货单号 + 计划链 + 交期样本） | L9 DWS + L6 DWD plan | `dws_purchase_board`, `dws_purchase_sku_cycle`, `dwd_purchase_plan` | `pmc:purchase:read` | Trusted source-account scope; 404 outside scope | `/pmc/purchase-board` 详情 Modal (Gate 4a, #171) | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | #159 (API), #171 (page) | Receipt numbers only; no ODS line quantities |
| `api-pmc-purchase-sku-cycles-v1` | GET | `/api/pmc/purchase/sku-cycles` | SKU 实际采购交期（近 5 样本 / 剔除 / 基准 / 不稳定） | L9 DWS | `dws_purchase_sku_cycle` | `pmc:purchase:read` | Trusted source-account scope | Future hover / product detail | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | TBD | Batch `sku[]` ≤ 100; missing SKUs echoed |
| `api-pmc-purchase-pending-plans-v1` | GET | `/api/pmc/purchase/plans/pending` | 待采购计划（status=2 未转单，S2 卡片下钻） | L6 DWD | `dwd_purchase_plan`, `dws_purchase_board`, `dim_lingxing_stores` | `pmc:purchase:read` | Trusted source-account scope | `/pmc/purchase-board` 待采购计划抽屉 (Gate 4a, #171) | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | #159 (API), #171 (page) | Overdue vs `rule_purchase_thresholds.s2_pending_days`; unattributed stores never overdue |
| `api-pmc-purchase-sku-cycle-overrides-list-v1` | GET | `/api/pmc/purchase/sku-cycles/{sku}/overrides` | SKU 交期人工修正记录（含已失效） | Manual layer | `manual_purchase_cycle_override` | `pmc:purchase:read` | Trusted source-account scope | Future 修正记录 Drawer | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | TBD | Read-only history; nothing deleted |
| `api-pmc-purchase-sku-cycle-override-create-v1` | POST | `/api/pmc/purchase/sku-cycles/{sku}/overrides` | SKU 交期人工修正：剔除 / 恢复 / 改到仓日 / 基准 | Manual layer + L9 DWS rebuild | `manual_purchase_cycle_override` → `dws_purchase_*` | `pmc:purchase:override` | Trusted source-account scope; body account must be in scope | Future 交期修正 Modal | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | TBD | Append-only with before/after/operator/reason/request_id; idempotent by request_id; not reachable via preview principal; no ItemID override (Owner 2026-09-21) |
| `api-pmc-domestic-batches-v1` | GET | `/api/pmc/domestic/batches` | 国内仓批次看板列表（一行一张收货单的一行） | L6 DWD | `dwd_domestic_receipt_batch`, `dwd_domestic_receipt_batch_link` | `page:pmc:domestic-warehouse-board:view` | Trusted source-account scope; fail closed | `/pmc/domestic-warehouse-board` 仍是占位页 | `approved_for_implementation` | 2026-10-19 执行方案任务 2 的查询切片 | TBD | 不读 ODS。在仓天数按台北日历日。至少一条 matched 链接算已对应 |
| `api-pmc-domestic-batches-summary-v1` | GET | `/api/pmc/domestic/batches/summary` | 国内仓批次看板统计 | L6 DWD | `dwd_domestic_receipt_batch`, `dwd_domestic_receipt_batch_link` | `page:pmc:domestic-warehouse-board:view` | 与列表同一套筛选和账号范围 | 占位页统计卡 | `approved_for_implementation` | 2026-10-19 执行方案任务 2 | TBD | 统计按收货行，不按采购单去重 |
| `api-pmc-domestic-batch-detail-v1` | GET | `/api/pmc/domestic/batches/{batch_id}` | 国内仓收货批次详情 | L6 DWD | `dwd_domestic_receipt_batch`, `dwd_domestic_receipt_batch_link` | `page:pmc:domestic-warehouse-board:view` | 账号范围外返回 404 | 占位页详情 | `approved_for_implementation` | 2026-10-19 执行方案任务 2 | TBD | 收货日为空时 arrival_date_status=unknown |
| `api-pmc-domestic-batch-trace-v1` | GET | `/api/pmc/domestic/batches/{batch_id}/trace` | 收货批次追溯 | L6 DWD | 同上 | `page:pmc:domestic-warehouse-board:view` | 账号范围外返回 404 | 占位页追溯 | `approved_for_implementation` | 2026-10-19 执行方案任务 2 | TBD | 出库分配表未建，outbound.status=unknown，reason=source_not_published |
| `api-finance-cashflow-imports-create-v1` | POST | `/api/finance/cashflow/imports` | 上传一个流水文件，按内容认账户、解析、去重 | L1 / L2 / L3 写入 | `landing_finance_cashflow_imports`、`raw_finance_cashflow_files`、`std_finance_cashflow_lines`、`std_finance_cashflow_line_occurrences`、`dq_run_finance_cashflow_import` | `page:finance:cash-flow:view`  + journal-import | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 按文件原子；同 sha256 只在未作废批次内算重复；上限 20 MB |
| `api-finance-cashflow-imports-list-v1` | GET | `/api/finance/cashflow/imports` | 导入批次列表 | L1 + L12 | `landing_finance_cashflow_imports`、`raw_finance_cashflow_files`、`dq_run_finance_cashflow_import` | `page:finance:cash-flow:view`  + journal-imports-view | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 本期没有前端界面 |
| `api-finance-cashflow-imports-get-v1` | GET | `/api/finance/cashflow/imports/{import_id}` | 单批详情 | L1 + L12 | 同上 | `page:finance:cash-flow:view`  + journal-imports-view | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 本期没有前端界面 |
| `api-finance-cashflow-imports-void-v1` | POST | `/api/finance/cashflow/imports/{import_id}/void` | 整批作废，行归属退回最近未作废批次 | L1 / L3 状态 | `landing_finance_cashflow_imports`、`std_finance_cashflow_lines` | `page:finance:cash-flow:view`  + 暂停 | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 必填原因；本期没有前端界面 |
| `api-finance-cashflow-accounts-v1` | GET | `/api/finance/cashflow/accounts` | 账户、流水条数、最近文件、覆盖区间 | L7 DIM + L3 | `dim_finance_cash_accounts`、`std_finance_cashflow_lines`、`raw_finance_cashflow_files` | `page:finance:cash-flow:view` | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 不返回识别用完整账号 |
| `api-finance-cashflow-fx-sync-v1` | GET/POST | `/api/finance/cashflow/fx-rates/sync` | 查看、手动发起领星汇率同步 | 任务中心运行记录 | `gov_integration_sync_runs` | 超级管理员（`require_super_admin`），不新增权限点 | 无（本期只有超管） | 财务 → 财务设置 → 资金 汇率 | `approved` | `PRPs/lingxing-fx-rate-v1.md` | TBD | 不新写同步逻辑，复用 `lingxingFxRate` |
| `api-finance-cashflow-fx-rates-v1` | GET | `/api/finance/cashflow/fx-rates` | 领星美元月汇率，只读 | L4 FACT | `fact_lingxing_fx_rate` | 超级管理员（`require_super_admin`），不新增权限点 | 无（本期只有超管） | 财务 → 财务设置 → 资金 汇率 | `approved` | `PRPs/lingxing-fx-rate-v1.md` | TBD | 只列 USD |
| `api-finance-cashflow-categories-v1` | GET | `/api/finance/cashflow/categories` | 类别字典 | L7 DIM | `dim_finance_cash_categories` | `page:finance:cash-flow:view` | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 26 个类别 |
| `api-finance-cashflow-lines-v1` | GET | `/api/finance/cashflow/lines` | 日记账流水，含类别、配对、单号、剔除、审核阶段、折人民币 | L3 + 读时计算 | `std_finance_cashflow_lines`、`manual_finance_cash_line_state`、`cfg_finance_cash_classify_rules`、`manual_finance_cash_exclusions`、`ref_product_pricing_rule_versions` | `page:finance:cash-flow:view` | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 汇率不兜底 |
| `api-finance-cashflow-anomalies-v1` | GET | `/api/finance/cashflow/anomalies` | 日记账异常 | 读时计算 | 同上 | `page:finance:cash-flow:view` | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 余额不连续、内部转账未配对、要剔除的款没找到 |
| `api-finance-cashflow-alert-closures-v1` | GET | `/api/finance/cashflow/alert-closures` | 已关闭的日记账异常 | 人工处理记录 | `manual_finance_cash_alert_closures` | `page:finance:cash-flow:view` | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `docs/api/finance-cashflow-import.md` | #339 | 用于从异常统计中排除已关闭项 |
| `api-finance-cashflow-close-alert-v1` | POST | `/api/finance/cashflow/alert-closures` | 关闭异常 | 人工处理记录 | `manual_finance_cash_alert_closures` | `page:finance:cash-flow:view` + journal-close-alert | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `docs/api/finance-cashflow-import.md` | 一期 | 记录操作者 |
| `api-finance-cashflow-reopen-alert-v1` | POST | `/api/finance/cashflow/alert-closures/reopen` | 重开异常 | 人工处理记录 | `manual_finance_cash_alert_closures` | `page:finance:cash-flow:view` + journal-reopen-alert | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `docs/api/finance-cashflow-import.md` | 一期 | 记录操作者 |
| `api-finance-cashflow-approvals-v1` | GET | `/api/finance/cashflow/approvals` | 飞书审批单列表（含已付情况） | L3 读取 + 读时计算 | `std_finance_feishu_approvals`、`std_finance_cashflow_lines`、`manual_finance_cash_line_state`、`app_users` | `page:finance:cash-flow:view` | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-approvals-v1.md` | TBD | 审批单差额、审批单无付款流水 |
| `api-finance-cashflow-approvals-sync-status-v1` | GET | `/api/finance/cashflow/approvals/sync` | 最近一次同步审批单的状态 | L12 读取 | `gov_integration_sync_runs` | `page:finance:cash-flow:view`  + journal-sync-status | 全部资金账户 | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-approvals-v1.md` | TBD | 同步失败（错误码带接口名、HTTP 状态和飞书错误码） |
| `api-finance-cashflow-approvals-sync-v1` | POST | `/api/finance/cashflow/approvals/sync` | 手动同步审批单 | 写入 `std_finance_feishu_approvals` | `std_finance_feishu_approvals`、`gov_integration_sync_runs`、`gov_integration_sync_run_work_items`、`manual_finance_cash_line_state`、`evt_finance_cash_line_reviews` | `page:finance:cash-flow:view`  + journal-sync | 全部资金账户 | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-approvals-v1.md` | TBD | 同步失败（错误码带接口名、HTTP 状态和飞书错误码） |
| `api-finance-cashflow-accounts-admin-list-v1` | GET | `/api/finance/cashflow/accounts/admin` | 账户管理列表；识别值只说填了哪几项，不返回内容 | L7 DIM | `dim_finance_cash_accounts` | 超级管理员（`require_super_admin`），不新增权限点 | 无（本期只有超管） | 财务 → 资金流水 → 账户管理 | `approved` | `PRPs/finance-journal-round3-v1.md` | #320 | 识别值只写不读 |
| `api-finance-cashflow-accounts-create-v1` | POST | `/api/finance/cashflow/accounts` | 新增账户 | L7 DIM | `dim_finance_cash_accounts` | 超级管理员（`require_super_admin`），不新增权限点 | 无（本期只有超管） | 财务 → 资金流水 → 账户管理 | `approved` | `PRPs/finance-journal-round3-v1.md` | #320 | 识别值只写不读 |
| `api-finance-cashflow-accounts-update-v1` | PATCH | `/api/finance/cashflow/accounts/{account_key}` | 修改、停用、启用账户，不能删除 | L7 DIM | `dim_finance_cash_accounts` | 超级管理员（`require_super_admin`），不新增权限点 | 无（本期只有超管） | 财务 → 资金流水 → 账户管理 | `approved` | `PRPs/finance-journal-round3-v1.md` | #320 | 识别值只写不读 |
| `api-finance-cashflow-manual-lines-v1` | POST | `/api/finance/cashflow/manual-lines` | 手工录入一笔流水 | L1 / L2 / L3 写入 | `landing_finance_cashflow_imports`、`raw_finance_cashflow_files`、`std_finance_cashflow_lines`、`evt_finance_cash_line_reviews` | `page:finance:cash-flow:view`  + journal-manual-entry | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-round3-v1.md` | #320 | 记成一次手工导入，不存原件；幂等键防重复 |
| `api-finance-cashflow-line-events-v1` | POST | `/api/finance/cashflow/lines/{line_uid}/events` | 初审、终审、改类别、手填单号、剔除 | Manual layer | `evt_finance_cash_line_reviews`、`manual_finance_cash_line_state` | `page:finance:cash-flow:view`  + 按事件授权 | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 只追加事件；版本号 + 幂等键；审过再改自动退回待初审 |
| `api-finance-cashflow-pair-events-v1` | POST | `/api/finance/cashflow/lines/pair-events` | 配对 / 取消配对，几笔全部成功或者都不变 | Manual layer | `evt_finance_cash_line_reviews`、`manual_finance_cash_line_state` | `page:finance:cash-flow:view`  + journal-pair / unpair | `cash_account` | 财务 → 资金流水 → 日记账 | `approved` | `PRPs/finance-journal-round3-v1.md` | TBD | 一个事务；每笔各记事件；版本号 + 幂等键 |
| `api-finance-order-missing-reference` | GET | `/api/finance/order-review/lines/{line_id}/missing-reference` | 无来源订单单行参考单价 | L8 FACT / L9 MART、L0 单笔证据 | 当前行与审核记录、历史 WFS 流水、领星 LX-C4DB859443E2 | `page:finance:order-review:view` | 当前未锁定行 | `/finance/order-review` | `in_review` | `PRPs/order-review-missing-reference.md` | TBD | `docs/api/finance-order-review.md` |
| `api-finance-order-review-read-v1` | GET / POST（只读） | `/api/finance/order-review/periods`、`/lines`、`/lookup`、`/transaction-types`、`/cost-entries/{id}`；POST `/lines/query`（#387，条件放请求体）、POST `/lines/export`（第二批，导出 Excel，≤ 5 万行） | 订单审核：期列表、订单行（含最近一次审核动作、备注和固定值近三月建议 fixed_value_suggestion，另查 manual_settlement_month_close 排除已结账月份）、精确搜索候选、交易类型清单、录入记录、导出 | L8 FACT / L9 MART | `fact_settlement_order_lines`、`mart_settlement_order_review`、`mart_walmart_bill_periods` | `page:finance:order-review:view` | 2026-10-01 起有明细的期 | `/finance/order-review` | `in_review` | `PRPs/finance-settlement-profit-v3.md` §7 | TBD | 接口文档 `docs/api/finance-order-review.md` |
| `api-finance-order-review-write-v1` | POST | `/api/finance/order-review/cost-entries`、`/cost-entries/batch`（第三批：批量 / 导入录成本，一律修正、原因必填、dry_run 预览）、`/cost-entries/{id}/revoke`、`/review`、`/recalc`；PUT `/lines/{line_key}/cost`（PR-B 成本格直接录入，按订单录，迁移 0118 加 `replaces_entry_id`、`review_hash`） | 录成本 / 确认 / 撤销、批量 / 导入录成本、成本格直接录入、初审 / 终审 / 退回 / 撤销审核、重算 | Manual layer / FACT | `manual_settlement_cost_entries`、`manual_settlement_review_actions`、`mart_settlement_order_review`、`fact_settlement_order_lines` | `action:finance:order-review:cost-entry` / `review1` / `review2` / `recalc` | 已结账的月拒绝写 | `/finance/order-review` | `in_review` | `PRPs/finance-settlement-profit-v3.md` §7 | TBD | 同一人不可既初审又终审；录入 Idempotency-Key；审核记录只增不改 |

## Storage / Table / Read Model Registry

| Storage ID | Layer | Object Name | Purpose | Authority Level | Source Interface | Write Owner | Read Owner | Retention | Permission / Sensitivity | Status | PRP | PR | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `storage-ods-lingxing-wfs-cost-valuation-flow-v1` | ODS | `ods_lingxing_wfs_cost_valuation_flow` | 领星 WFS 成本计价流水（全量类型、全店铺），同一接口全仓库唯一 ODS | 流水权威（领星）；`is_current = true` 为当前有效行 | `ext-lingxing-wfs-cost-valuation-detail` | `lingxing.wfs.cost_valuation_flow.v1` 同步独占写入 | 库存索赔（PR 2）、结算利润 V3（只读 is_current，不建外键） | 被替换旧行保留 30 天供核对（清理任务未实现） | sellerName 含员工姓名，仅在 payload_json；API 只出 store_code / 系统店铺 | `candidate` | `PRPs/wfs-inventory-claim.md` | 库存索赔 PR 1 | 唯一键 (raw_request_ref_id, source_item_ordinal)；serial_number 不唯一；store_mapping_status mapped / unmapped |
| `storage-raw-walmart-monitor-events-v1` | L2 RAW | `raw_walmart_monitor_events` | Append complete unified monitor events and compressed source artifacts | Evidence only; never direct Listing or business authority | `ext-walmart-monitor-result-push-v1` | Walmart Monitor ingestion and approved projection services | Typed parser/replay only; no business API or frontend read | V1 no auto-delete; production archive/delete requires separate approval | High sensitivity; default deny; no RAW read API | `approved_for_implementation` | `PRPs/walmart-monitor-raw-ingestion.md`; `PRPs/walmart-monitor-listing-projection.md` | TBD | Isolated event evidence with event_id uniqueness and payload hash; projection remains independently replayable |
| `storage-std-walmart-monitor-listing-observations-v1` | L3 Standardized | `std_walmart_monitor_listing_observations` | Preserve typed, immutable per-event Listing observations and lineage | Monitor authority for approved observed fields; not identity authority | `raw_walmart_monitor_events` | Walmart Monitor projection service and controlled replay CLI | Listing lifecycle evidence and current projection only | No direct frontend/API query; no manual correction | Restricted operational data | `approved_for_implementation` | `PRPs/walmart-monitor-listing-projection.md` | TBD | Stable key is `source_account_ref + store_id + item_id`; an item-page observation is preserved once for every target identity carried by its unified RAW envelope |
| `storage-mart-walmart-monitor-listing-current-v1` | L9 MART | `mart_walmart_monitor_listing_current` | Latest typed monitor observation for efficient Listing overlay | Derived from L3; non-empty field overrides existing Listing display value | `std_walmart_monitor_listing_observations` | Listing Management repository | Existing Listing list/filter/summary API only | No source/manual writes; never replaces Listing identity | Same Listing data scope as parent API | `approved_for_implementation` | `PRPs/walmart-monitor-listing-projection.md` | TBD | Source/image/error/RAW identifiers stay out of page response; absent fields fall back to current Listing MART |
| `storage-application-postgresql-foundation` | Infrastructure | Application PostgreSQL data layer | 提供环境注入的 PostgreSQL 连接、SQLAlchemy metadata/session 与 Alembic scaffold 边界 | Foundation only；不承载业务权威数据 | N/A | 未来获批 Service/use case | 未来获批 Repository | N/A | URL 仅通过环境 secret 注入；本层不存储业务数据 | `implemented` | `PRPs/data-layer-foundation-implementation.md` | `#38` | PR #38 已合并（`63b281b`）；无业务表、Product API、Source Registry、RAW Storage、外部 API、生产数据库连接、CI PostgreSQL、table/read model 或 migration revision |
| `storage-products-core` | L4 Core | `products` | 公司内部 SKU 粒度产品主数据 | `NEW_SYSTEM_OWNED` | Human input through approved Product Management API; no external interface | Product Management service | Product Management repository/service | Retention/delete policy deferred; `deleted_at` reserved only | Purchase price is sensitive; protected API only | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; direct DB writes, legacy migration, import and external sync remain prohibited |
| `storage-product-platform-listings-core` | L4 Core | `product_platform_listings` | 产品与 platform/store/MSKU 的销售关系 | `NEW_SYSTEM_OWNED` | Human input through approved Product Management API; no external interface | Product Management service | Product Management repository/service | Retention/delete policy deferred; `deleted_at` reserved only | Store relationship and fee fields are sensitive; protected API only | `implemented` | `PRPs/product-management-backend-mvp.md` | `#41` | PR #41 merged at `fab3aef`; unique `platform + store_name + msku`; no normalized store table or external sync |
| `storage-raw-lingxing-api-candidate` | L2 RAW | `raw_lingxing_api` | 保存获批领星业务响应的脱敏、append-only 来源证据 | Evidence only；不是业务权威 | `ext-lingxing-p0-raw-candidates` | Approved Lingxing RAW writer | No reader implemented；future reader requires separate approval | MVP no auto-delete；archive/delete requires separate Owner task | High sensitivity；default deny；reserved `lingxing_raw:write` / `lingxing_raw:read`；no credential plaintext | `approved` | `PRPs/lingxing-raw-foundation.md` | `#43` planning；`#44` approval；implementation PR TBD | 表、migration、model、repository/service/writer 已在当前分支实现并通过验证，合并前仍为 `approved`；`raw_hash` 仅普通索引；不允许前端/业务 API 直查，不允许写 DIM/FACT/Core，不授权真实 API 调用 |
| `storage-gov-integration-interfaces-planned` | Governance | `gov_integration_interfaces` | Stable provider/interface/handler contract metadata | `NEW_SYSTEM_OWNED` governance | Approved interface evidence | Integration governance service | Protected integration API/service | Governed metadata retention | No credentials/base URLs；`integrations:read` | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Source Decision and project data-layer naming approved；not implemented |
| `storage-gov-integration-interface-dependencies-planned` | Governance | `gov_integration_interface_dependencies` | Declare ProductLists-to-detail SKU-ID dependency | `NEW_SYSTEM_OWNED` governance | Interface registry | Integration governance service | Dispatcher/handlers | Governed metadata retention | Metadata only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Required dependency key `lingxing_sku_id` |
| `storage-gov-integration-sync-configs-planned` | Governance | `gov_integration_sync_configs` | Safe schedule/page/batch configuration | `NEW_SYSTEM_OWNED` governance | Owner/API configuration | Integration governance service | Scheduler/protected API | Audit-preserving | Opaque account ref；no secret；`integrations:read/update` | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Real calls remain disabled |
| `storage-gov-integration-sync-runs-planned` | Governance | `gov_integration_sync_runs` | Canonical manual/schedule/retry/backfill/import runs | `NEW_SYSTEM_OWNED` governance | All approved triggers | Sync run service | Tasks/protected APIs | Audit-preserving | Sanitized metadata；account scope | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | Schema/model/service implemented；2026-09-13 decision approves ProductList manual-run writes to `APPLICATION_DATABASE` only |
| `storage-gov-integration-sync-run-events-planned` | L12/Governance | `gov_integration_sync_run_events` | Append-only run state/audit events | `NEW_SYSTEM_OWNED` audit evidence | Sync run service | Sync run service | Protected history/log APIs | Retain per audit policy | Safe codes/counts only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | No payload, ID list, or secret |
| `storage-gov-integration-sync-locks-planned` | Governance | `gov_integration_sync_locks` | Leased provider/interface concurrency lock | `NEW_SYSTEM_OWNED` control state | Run execution | Sync run service | Sync run service | Expired locks recoverable | Hash only；never raw lease token | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | At most one running provider/interface |
| `storage-gov-integration-sync-run-work-items-planned` | Governance | `gov_integration_sync_run_work_items` | Durable offset/id-batch units and progress | `NEW_SYSTEM_OWNED` governance | Sync handler | Sync run service | Tasks/protected API | Follows run retention | Safe params only；no full ID list | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | Supports both work-item kinds；formal execution authorizes ProductList `offset_page` writes only |
| `storage-gov-raw-retention-policies-planned` | G8 Governance | `gov_raw_retention_policies` | RAW database/archive/delete policy metadata | `NEW_SYSTEM_OWNED` policy | Owner configuration | Integration governance service | RAW lifecycle service | Policy is the retention source | No archive credential/signed URI | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | V1 does not implement archive transport/deletion |
| `storage-gov-parse-jobs-planned` | Governance | `gov_parse_jobs` | Versioned idempotent RAW parsing jobs | `NEW_SYSTEM_OWNED` governance | RAW request refs | Parse service | Protected operations API | Audit-preserving | Safe errors/counters only | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | No offending raw values in errors |
| `storage-gov-data-lineage-planned` | L12 | `gov_data_lineage` | RAW-to-DWD/DWS field/record lineage | Audit evidence | RAW refs and parsers | Parse/calculation service | Protected lineage API | Retain with source/target evidence | Metadata only；no source value/payload | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Source JSON path plus transform version |
| `storage-ods-api-raw-blobs-planned` | L2 RAW | `ods_api_raw_blobs` | Deduplicated credential-redacted response JSON | Evidence only；not business authority | Approved external response/local capture | RAW service/importer | Parser only；no business API | Policy-driven database/archive state | High sensitivity；default deny | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | Unique SHA-256 response hash；2026-09-13 decision approves ProductList RAW writes to `APPLICATION_DATABASE`；legacy `raw_lingxing_api` remains forbidden |
| `storage-ods-api-raw-request-refs-planned` | L1/L12 | `ods_api_raw_request_refs` | Link request attempts/work items to RAW blobs | Evidence metadata | Work items + RAW blobs | RAW service/importer | Parser/metadata API | Follows blob/run policy | Safe params only；no payload/auth | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | 2026-09-13 decision approves safe ProductList request metadata only；no auth query, full URL, payload or product values |
| `storage-ods-lingxing-productlist-sku-refs-planned` | L3 staging | `ods_lingxing_productlist_sku_refs` | Typed ProductLists SKU-ID observations | Source-derived evidence | `ext-lingxing-product-list-candidate` | ProductLists parser/importer | Identity publisher | Retain for reconciliation | Protected business identifiers | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | Exact response `data.id -> lingxing_sku_id`；formal ProductList writes approved only by the 2026-09-13 decision |
| `storage-ods-lingxing-product-info-batch-items-candidate` | L1/L3 staging | `ods_lingxing_product_info_batch_items` | Freeze every SKU ID assigned to a detail batch | Source-derived control evidence | `ext-lingxing-batch-product-info-candidate` | Detail handler | Detail handler/parser | Follows run policy | Full ID set protected；never API/safe params | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Skeleton/mock/fixture only；real endpoint contract and call remain blocked |
| `storage-dwd-lingxing-sku-identity-index-planned` | L6 Identity | `dwd_lingxing_sku_identity_index` | Lingxing SKU identity, activity, and optional confirmed Product mapping | Lingxing source identity；mapping requires evidence | ProductLists ODS refs | Identity publisher | SKU services/detail handler | No physical deletion | Protected external IDs/account scope | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#61` | Unique provider/account/SKU ID；2026-09-13 decision approves ProductList-driven idempotent upsert in `APPLICATION_DATABASE`；never infer by SKU code |
| `storage-dwd-lingxing-sku-product-info-snapshots-candidate` | L3 standardized | `dwd_lingxing_sku_product_info_snapshots` | Immutable typed Lingxing detail snapshots | Source-derived；not Product Core authority | Batch detail RAW refs | Detail parser/publisher | SKU detail/history/DWS | Append-only in V1 | Cost/staff/source fields sensitive | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Synthetic fixture parser foundation；customs currency nullable；real provider contract unverified |
| `storage-dwd-lingxing-sku-product-info-current-candidate` | L3 projection | `dwd_lingxing_sku_product_info_current` | Current successful detail projection | Rebuildable source projection | Detail snapshots | Detail publisher | SKU detail/DWS | Replaceable from snapshots | Cost/staff/source fields sensitive | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | No failed/older snapshot replacement |
| `storage-dwd-lingxing-sku-product-images-candidate` | L3 child | `dwd_lingxing_sku_product_images` | Ordered normalized `picture_list` children | Source-derived | Detail snapshots | Detail parser | SKU detail API | Snapshot history | Protected URL metadata | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Parser never downloads images；synthetic fixtures only |
| `storage-dwd-lingxing-sku-global-tags-candidate` | L3 child | `dwd_lingxing_sku_global_tags` | Ordered normalized `global_tags` children | Source-derived | Detail snapshots | Detail parser | SKU detail API | Snapshot history | Tags are not permissions/roles | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Synthetic fixture parser foundation only |
| `storage-dws-sku-base-profile-current-candidate` | L9 read projection | `dws_sku_base_profile_current` | Versioned reusable SKU volumes/weights/cost allocation/completeness | Rebuildable calculation；not authority | DWD current/snapshots | SKU calculation service | Protected SKU APIs/modules | Rebuildable current row | Cost fields require `products:cost:read` | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Fixed V1 formulas/checklist；no request-time RAW calculation |
| `storage-manual-product-tags-v1` | L10 manual | `manual_product_tags` + `manual_product_tag_assignments` | Internal operational tag vocabulary and effective Product assignments | `NEW_SYSTEM_OWNED` | Protected internal configuration | Product Management service | Product Management BFF/options | Deactivate/end-date; no history hard delete | Actor/reason/request ID; separate from Lingxing tags | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | This implementation exposes reads only; mutation API is not added outside the approved route set |
| `storage-product-pricing-rule-versions-v1` | L5/G5 reference | `ref_product_pricing_rule_versions` | Immutable WFS/storage/first-leg/FX/margin/ROI/grade rule versions | `NEW_SYSTEM_OWNED` | Protected pricing-rule API | Product Management service | Pricing calculator/BFF | Preserve versions and effective periods | Amounts Decimal; evidence refs contain no credentials | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | WFS rates remain empty until controlled publication; no runtime Walmart API |
| `storage-product-pricing-recalculation-runs-v1` | Governance/audit | `product_pricing_recalculation_runs` | Safe durable preview/execute status, idempotency binding, rule reference and counts | `NEW_SYSTEM_OWNED` control record | Protected recalculation API | Product Management service | Product Management service/audit review | Retain for operational audit; no business payload | Principal/account/request/rule/capability/count metadata only; no SKU text, amounts, RAW or payload | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Database uniqueness isolates principal/account/page/capability/mode/key; request digest detects changed replay; zero-result runs persist |
| `storage-product-management-pricing-current-v1` | L9 read projection | `dws_product_management_pricing_current` | Rebuildable current WFS/storage/price/ROI/grade result and safe recalc reference | Rebuildable calculated projection | DWD/DWS input + active rule | Product Management service | Product Management BFF | Current row replaceable; snapshots unchanged | Cost/price/ROI components require `products:cost:read` | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Important results are typed columns; controlled breakdown JSON never reaches unauthorized fields |
| `storage-user-table-views-product-management-v1` | Application state | `user_table_views` | Principal-owned Product Management column view | `NEW_SYSTEM_OWNED` preference | Protected table-view API | Product Management service | Same principal only | Replace current preference | Allowlisted UI metadata only; no business data/secrets | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Schema version 1; page/view keys fixed server-side |
| `storage-dim-finance-cash-accounts-v1` | L7 DIM | `dim_finance_cash_accounts` | 现金账户主数据，含识别特征 | NEW_SYSTEM_OWNED | 无外部接口；上线导入脚本 | `scripts/finance_cash_deploy_load.py` | finance_cashflow service | 永久 | 银行账号不进仓库；识别用完整账号只在库内，接口不返回 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 迁移不带种子 |
| `storage-landing-finance-cashflow-imports-v1` | L1 Landing | `landing_finance_cashflow_imports` | 每次上传一批 | NEW_SYSTEM_OWNED | 上传接口 | finance_cashflow service | finance_cashflow service | 永久 | 超管 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 作废只改状态 |
| `storage-raw-finance-cashflow-files-v1` | L2 RAW | `raw_finance_cashflow_files` | 原件记录；文件存 `MEDIA_STORAGE_ROOT/finance/cashflow/` | ARCHIVE_ONLY | 银行 / 平台导出原件 | finance_cashflow service | finance_cashflow service | 永久 | 原件不脱敏、不提供下载接口 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 只记相对路径和 sha256 |
| `storage-std-finance-cashflow-lines-v1` | L3 Standardized | `std_finance_cashflow_lines` | 标准化流水 | NEW_SYSTEM_OWNED | 由 RAW 确定性解析 | finance_cashflow service | finance_cashflow service | 永久 | 对方户名、卡号尾号敏感；读取需日记账页面权限，写操作需超管 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | `line_uid` 唯一；Asia/Shanghai 业务日 |
| `storage-std-finance-cashflow-line-occurrences-v1` | L3 Standardized | `std_finance_cashflow_line_occurrences` | 一行流水出现在哪些批次，作废回退用 | NEW_SYSTEM_OWNED | 解析 | finance_cashflow service | finance_cashflow service | 永久 | 无敏感字段 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD |  |
| `storage-dq-run-finance-cashflow-import-v1` | L12 Audit | `dq_run_finance_cashflow_import` | 每文件行数、新增、重复、余额链、告警 | NEW_SYSTEM_OWNED | 解析 | finance_cashflow service | finance_cashflow service | 永久 | 无敏感字段 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD |  |
| `storage-dim-finance-cash-categories-v1` | L7 DIM | `dim_finance_cash_categories` | 类别字典 26 条 | NEW_SYSTEM_OWNED | migration 种子 | migration | finance_cashflow service | 永久 | 无敏感字段 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD |  |
| `storage-cfg-finance-cash-classify-rules-v1` | L7 配置 | `cfg_finance_cash_classify_rules` | 分类规则，无版本、无维护接口 | NEW_SYSTEM_OWNED | migration 种子 + 上线导入 | migration、`scripts/finance_cash_deploy_load.py` | finance_cashflow service | 永久 | 带供应商、对方名字的规则不进仓库 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | `source=seed` / `deploy` |
| `storage-evt-finance-cash-line-reviews-v1` | L12 Audit | `evt_finance_cash_line_reviews` | 人工动作事件 | NEW_SYSTEM_OWNED | 事件接口 | finance_cashflow service | finance_cashflow service | 永久 | 超管 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 只追加 |
| `storage-manual-finance-cash-line-state-v1` | Manual layer | `manual_finance_cash_line_state` | 每行人工当前状态 | NEW_SYSTEM_OWNED | 事件接口 | finance_cashflow service | finance_cashflow service | 永久 | 超管 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 规则类别、配对、异常读时计算，不落表 |
| `storage-manual-finance-cash-exclusions-v1` | Manual layer | `manual_finance_cash_exclusions` | 剔除清单 | NEW_SYSTEM_OWNED | 上线导入脚本 | `scripts/finance_cash_deploy_load.py` | finance_cashflow service | 永久 | 含业务原因；数据文件不进仓库 | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | 本期无页面入口 |
| `storage-std-finance-feishu-approvals-v1` | L3 Standardized | `std_finance_feishu_approvals` | 飞书资金类审批单（费用报销、付款申请、备用金申请、备用金核销） | SOURCE_SYNC | 飞书审批只读接口 | 任务中心财务审批单同步任务 | finance_cashflow service | 永久 | 收款人、事由敏感，只有超管能读；收款账号只存尾号，不存附件链接，不存姓名 | `approved` | `PRPs/finance-journal-approvals-v1.md` | TBD | 主键是实例编码，单号唯一；可重复同步 |
| `storage-std-finance-payoneer-statement-rows-v1` | L3 Standardized | `std_finance_payoneer_statement_rows` | 派安盈月结明细：只补提现的实际到账金额，不新增流水 | NEW_SYSTEM_OWNED | 上传接口（月结 CSV） | finance_cashflow service | finance_cashflow service | 永久 | 摘要含完整邮箱；证件号去掉，长数字只留尾 4 位；超管 | `approved` | `PRPs/finance-journal-round3-v1.md` | #320 | 迁移 `20261105_0081`；有数据时拒绝降级 |
| `storage-ods-lingxing-walmart-bill-lines-v1` | L3 ODS | `ods_lingxing_walmart_bill_lines` | 沃尔玛账单明细，一行一笔；常用字段拆列，其余放 `extra_fields`（不含收货地址） | REBUILD_SYNC | `ext-lingxing-walmart-bill-statement-v1` | Integration Sync handler `lingxing.walmart_bill_statement.v1` | 每期汇总刷新；结算利润 / 现金利润（之后） | 永久（消失行标 `missing_since` 不删） | 结算敏感域；订单号只在本表；收货地址不入 | `in_review` | `PRPs/finance-walmart-settlement-sync-v1.md` | TBD | 唯一键（account, store, `line_key`）；`line_key` = 组合键 + 同键序号摘要；金额 numeric(18,4) |
| `storage-manual-walmart-payout-recon-v1` | L6 MANUAL / EVT | `cfg_walmart_payout_accounts`、`manual_walmart_payout_matches`、`evt_walmart_payout_reviews`、`evt_walmart_payout_follow_ups` | 回款对账：店铺收款账户映射、到账配对（自动 / 手动，撤销留痕）、初审终审记录、打款异常跟进 | APPEND_ONLY（配对撤销只写 undone_*） | `mart_walmart_bill_periods` + `std_finance_cashflow_lines` | `/api/finance/payout-recon/*` | 回款对账页面；配上后改日记账备注 / 空分类填平台回款 | 永久 | 结算敏感域；收款户名 / 邮箱只在生产库录入，不进仓库 | `in_review` | `PRPs/finance-walmart-settlement-sync-v1.md` §16 | TBD | 生效中一期只配一次、一笔到账只在一组；审核阶段按记录重放 |
| `storage-ods-lingxing-walmart-bill-payouts-v1` | L3 ODS | `ods_lingxing_walmart_bill_payouts` | 每期打款汇总（店铺 × reportKey） | REBUILD_SYNC | `ext-lingxing-walmart-bill-payout-v1` | Integration Sync handler | MART 刷新 | 永久 | 结算敏感域 | `cancelled`（Rocky 2026-11-08：两层表，取消本表） | 同上 | TBD | 字段以受控探测为准 |
| `storage-fact-walmart-settlement-lines-v1` | L8 FACT | `fact_walmart_settlement_lines` | 规范化结算行：store_id、report_key、report_date、amount numeric(18,4)+currency_code、类型枚举原值 + 标准映射、订单 / 商品标识 | REBUILD_SYNC | ODS 账单明细 | 规范化任务 | PR-C 读取 API、结算利润（未来） | 永久 | `page:finance:settlement-reconciliation:view` + 店铺 data scope + 字段权限（PR-C 定） | `cancelled`（Rocky 2026-11-08：两层表，取消本表） | 同上 | TBD |  |
| `storage-fact-lingxing-fx-rate-v1` | L4 FACT | `fact_lingxing_fx_rate` | 领星月汇率，主键「月份 + 币种」，全系统唯一汇率来源 | SOURCE_SYNC | `ext-lingxing-fx-rate-v1` | `lingxingFxRate` 同步（`source=sync`）；部署导入种子（`source=seed`，只补缺，不覆盖） | `app/modules/fx_rates/reader.py` | 永久 | 无敏感字段 | `approved` | `PRPs/lingxing-fx-rate-v1.md` | #319 | 同步行带 `raw_request_ref_id` 指向原始响应；`my_rate` 是折算用的唯一值 |
| `storage-mart-walmart-bill-periods-v1` | L9 MART | `mart_walmart_bill_periods` | 店铺 × 一期账单：账单日、账期、有效 / 排除行数、明细合计、应付金额（账单总额或明细合计）、按金额类型小计、状态（normal / not_payable / voided） | REBUILD_SYNC | ODS 账单明细 | 同步任务每店拉完后重算 | 回款对账（PR-2）、结算利润、现金利润 | 可由明细重算 | `page:finance:settlement-reconciliation:view` | `in_review` | `PRPs/finance-walmart-settlement-sync-v1.md` | TBD | 一期 = 一个 reportKey = 一次打款 |
| `storage-ods-lingxing-fin-shipping-lists-v1` | L3 ODS | `ods_lingxing_fin_shipping_lists` | 发货单当前状态（店铺 × 发货单号） | REBUILD_SYNC | `ext-lingxing-fin-shipping-list-v2` | Integration Sync handler `lingxing.fin_shipping_list.v1` | PR-3 计算 | 永久 | 结算敏感域 | `in_review`（表由 #365 建，本 PR 写入；迁移 0099 加 `detail_synced_at`） | `PRPs/finance-settlement-profit-v3.md` | TBD | upsert；`row_hash` 变了才动 `updated_at` |
| `storage-ods-lingxing-fin-shipping-detail-items-v1` | L3 ODS | `ods_lingxing_fin_shipping_detail_items` | 发货单 × MSKU 货本 | REBUILD_SYNC | `ext-lingxing-fin-shipping-detail-v1` | Integration Sync handler `lingxing.fin_shipping_detail.v1` | PR-3 计算 | 永久 | 结算敏感域 | `in_review`（表由 #365 建，本 PR 写入） | `PRPs/finance-settlement-profit-v3.md` | TBD | 按发货单整单替换（不在新明细里的 MSKU 删掉）；发货单 `detail_synced_at` 与 `updated_at` 比较决定是否重拉 |
| `storage-ods-lingxing-fin-wms-outbound-orders-v1` | L3 ODS | `ods_lingxing_fin_wms_outbound_orders` | 销售出库单（店铺 × 出库单号）：平台订单号、物流费用、币种、出库时间、明细 JSON（海外仓 seller_statement 保存仓库、SKU、流水 ID、CNY 采购单价与单位头程） | REBUILD_SYNC | `ext-lingxing-fin-wms-outbound-v1`、`ext-domestic-warehouse-statement` | Integration Sync handler `lingxing.fin_wms_outbound.v1` | PR-3 计算 | 永久 | 结算敏感域；不含收件人信息 | `in_review`（表由 #365 建，本 PR 写入） | `PRPs/finance-settlement-profit-v3.md` | TBD | upsert |

## Frontend Usage Registry

| Page Key | Page Name | Data Dependency | Backend API | Read Model | Display-only Calculation | Mock Status | Permission Key | Status | PRP | PR | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `pmc_domestic_warehouse_board` | 国内仓批次看板 | Scoped receipt/link DWD + store DIM + current product-owner DWD | `/api/pmc/domestic/filter-options` and existing batches/summary/trace | Existing five tables in options API registry; no new read model | None; age remains backend-defined | No runtime mock; synthetic browser tests only | `pmc:domestic-batch:read` / existing page policy | `approved_for_implementation` | `PRPs/pmc-domestic-filter-options.md` | TBD | 本地testing；店铺ID和当前负责人UID多选，列表统计同条件；未部署，业务状态/出库仍缺契约 |
| `products_product_management` | 产品管理 | Product Core plus approved Product Management BFF dependency | Existing CRUD APIs plus the `api-product-management-*` contracts above | `dws_product_management_pricing_current` | None; WFS/storage/pricing/ROI/grade are backend-only | Existing page is not modified by this backend task | Backend API keys are recorded above; field/action permissions remain enforced server-side | `approved` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Frontend integration requires a separate task; it must display backend statuses/breakdown and perform no pricing calculation |

## Sync / Import / Export Registry

| Flow ID | Type | Source Interface / File | RAW Location | Target Layer / Object | Run / Batch ID | Idempotency Key | Cadence / Trigger | Permission Key | Owner | Status | PRP | PR | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `flow-lingxing-wfs-cost-valuation-v1` | External sync (REBUILD_SYNC) | `ext-lingxing-wfs-cost-valuation-detail` | `ods_api_raw_blobs` / `ods_api_raw_request_refs` | `ods_lingxing_wfs_cost_valuation_flow` | `gov_integration_sync_runs.id` | 行身份 (raw_request_ref_id, source_item_ordinal)；窗口整段替换（全部页成功且行数 = total 后单事务切换 is_current） | 默认关闭；同账号同时只允许一个批次（运行表检查 + PostgreSQL advisory lock） | `integrations:execute` | Project Owner（rocky） | `candidate` | `PRPs/wfs-inventory-claim.md` | 库存索赔 PR 1 | 失败批次不动旧数据；首次开启与补历史须 rocky 书面同意 |
| `flow-walmart-order-sample-integrity-v1` | Existing external sync integrity correction | Existing approved Order V2 + SaleStat chain | Existing governed RAW; no new RAW object | Immutable physical order versions + one canonical current identity + provider/effective Item ID lineage + versioned `platform_order_no` / `reference_no` source snapshots + physical transition audit + sample facts + Daily Sales MART | Existing Data Pages sync run | `source_account_ref + store_id + source_order_id + source_order_line_id`; sample identity remains provider order-line scoped | Existing Owner-configured cadence only; this PR does not enable or execute it | Existing integration execution and data scopes | Project Owner | `approved` | N/A — Owner-authorized P0 integrity correction | `#237`；merge commit TBD | Additive 0047 is not executed here；Order V2 offline evidence does not prove both external numbers are always present or immutable, so late population creates an audited version and identical replay stays idempotent；Listing Item fill is lineage-marked；data-bearing downgrade fails closed；v3/v5 evidence changes fail closed；production migration/sync/backfill/recalc/rollback require separate authorization |
| `flow-lingxing-productlist-server-sync-v1` | Formal server external sync | `ext-lingxing-product-list-candidate` | `APPLICATION_DATABASE` database: `ods_api_raw_blobs` + `ods_api_raw_request_refs` | `ods_lingxing_productlist_sku_refs` -> `dwd_lingxing_sku_identity_index` in `APPLICATION_DATABASE` | `gov_integration_sync_runs`; `offset_page` work items；`gov_integration_sync_locks` lease | Run idempotency key plus RAW response hash and identity uniqueness | Manual or Owner-configured automatic schedule；single integration worker queue | `integrations:execute` plus controlled server/database access | Project Owner | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#176`; lease-recovery repair PR TBD；worker-token repair PR TBD | ProductList/required Token only；five-minute lease renewed per page；同一 worker 进程复用 Token snapshot，业务 client 仍按 run 隔离；expired or legacy missing-lease runs are failed with safe audit state before later queued work proceeds；no other API, legacy MySQL/RAW table, RAW file commit or product-value output |
| `flow-lingxing-productlist-local-raw-import-v1-planned` | Local RAW import | Recorded ProductList manifest/checksums/pages outside Git | `ods_api_raw_blobs` + request refs | ProductList ODS refs -> Lingxing SKU identity index | `gov_integration_sync_runs`; trigger `import`; work items `offset_page` | Deterministic capture/import identity plus blob response hash | Explicit local CLI only；no cadence | Backend operator authorization plus protected DB boundary | Project Owner | `approved_for_implementation` | `PRPs/integration-sync-governance-backend-v1.md` | TBD | Importer and confirmed-local-PostgreSQL validation approved；no Lingxing/Token call；missing DB URL skips safely；RAW never enters Git |
| `flow-lingxing-batch-product-info-v1-candidate` | External batch sync foundation | `ext-lingxing-batch-product-info-candidate` fed by active identity index | `ods_api_raw_blobs` + refs + protected batch membership | DWD detail snapshots/current/children -> DWS profile；optional `OD-ProductInfo-Bootstrap-01` minimal Product create/exact-link | Common run; work items `id_batch_page` | Run ID + deterministic ordered ID hash/batch number | one-time dry-run/mock/fixture only；schedule/retry/backfill and real calls disabled | `integrations:execute` | Project Owner | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Contract-aligned offline parser/publisher and bootstrap recovery implementation pending review；no real batchGetProductInfo/Token request, Product overwrite, listing write or automatic schedule authorized |
| `flow-integration-scheduler-v1-planned` | Celery scheduler orchestration | Due `gov_integration_sync_configs` | N/A | Common sync-run execution chain | `execute_sync_run(run_id)` / `scheduler_tick()` | Deterministic schedule slot plus config/interface identity | 60-second schedule tick；manual/retry/backfill/import share run model | `integrations:execute` for user actions | Project Owner | `implemented` | `PRPs/integration-sync-governance-backend-v1.md` | `#176`；worker-token repair PR TBD | Redis/Celery worker and Beat are deployment dependencies；single integration queue preserves healthy running work and queues later tasks；ProductList/Data Pages/ProductInfo/purchase client factories share one process-local Token Manager per worker without changing schedule cadence or endpoint contracts；five-minute leases are recovered only after heartbeat expiry or the bounded legacy ProductList missing-lease condition |
| `flow-listing-management-mart-refresh-v1` | Internal current-projection refresh | `dim_walmart_listings` plus approved sales/ad facts | Existing protected source tables; no new RAW object | `mart_listing_management_current` | Existing sync run and stable `source_account_ref + store_id + item_id` business key | Stable-key UPSERT; existing UUID is never replaced | Existing Owner-configured `walmartListingList` schedule or approved shared refresh caller | Existing integration execution boundary | Project Owner | `approved` | N/A — Owner-authorized P0 defect correction | TBD | Stable-key UPSERT retains business-owned fields, source-absent rows and listing-ID associations. The Listing read API joins the DIM by the same stable key and exposes `listing_start_source_raw` unchanged so the page can fall back when normalized time is absent; no timezone inference, migration, production recovery, external call, deployment or schedule mutation is included. |
| `flow-product-management-pricing-recalculation-v1` | Bounded internal preview/execute | Confirmed identity + persisted DWD/DWS + immutable account-scoped rule version | None | `product_pricing_recalculation_runs`; execute also updates `dws_product_management_pricing_current` | Internal run UUID, normalized digest and scoped caller idempotency key | Principal/account/capability/mode/key | Manual protected request; max 100 identities; preview default | `products:pricing:recalculate` | Project Owner | `approved_for_implementation` | `PRPs/product-detail-sync-product-management-api-v1.md` | TBD | Preview writes no pricing projection; zero-result run persists; no external call, historical rewrite or automatic full recalculation |
| `flow-finance-cashflow-statement-import-v1` | Human file import（finance） | 银行 / 平台原始导出（xls / xlsx / csv），按内容认账户 | `raw_finance_cashflow_files` + `MEDIA_STORAGE_ROOT/finance/cashflow/`（sha256） | `landing_finance_cashflow_imports` → `std_finance_cashflow_lines`（L3）+ `dq_run_finance_cashflow_import` | `import_id`（UUID）/ `file_id` | 文件 sha256；行 `line_uid` = sha1(account\|date\|time\|amount\|balance\|ref\|desc\|ordinal)[:16] | 财务每周二 15:00 前手动上传；无 schedule | 超级管理员（`require_super_admin`），不新增权限点 | Rocky 侧代码 AI（财务板块） | `approved` | `PRPs/finance-journal-backend-v1.md` | TBD | Source Decision `docs/data-sources/decisions/finance-cashflow-statement-import-decision.md`；不接任何银行 / 平台 API（Rocky 2026-10-31）；原件存储、上传入口、大小上限、xlrd 已由 Rocky 2026-11-04 定 |
| `flow-finance-walmart-bill-sync-v1` | Formal server external sync | `ext-lingxing-walmart-bill-statement-v1` | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | `ods_lingxing_walmart_bill_lines` → `mart_walmart_bill_periods` | `gov_integration_sync_runs`（一次运行全部店，一页一 work item） | store + 时间段 + offset；行 `line_key` | 手动同步 + 每周三 03:00 + 回填（均需负责人授权打开） | `action:finance:settlement-reconciliation:sync`；任务中心 `action:data-center:task-center:execute` | Rocky 侧代码 AI（财务板块） | `in_review` | `PRPs/finance-walmart-settlement-sync-v1.md` | TBD | 替代 Demo 侧逐期批准的 lx_pull；决策 `docs/data-sources/decisions/finance-walmart-settlement-sync-decision.md`（2026-11-08 变更） |
| `flow-finance-settlement-pr2-sync-v1` | Formal server external sync | `ext-lingxing-fin-shipping-list-v2`、`ext-lingxing-fin-shipping-detail-v1`、`ext-lingxing-fin-wms-outbound-v1`、`ext-domestic-warehouse-statement`（海外仓 3801，按仓库及出库周分页，不更新国内仓快照） | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | `ods_lingxing_fin_shipping_lists` / `ods_lingxing_fin_shipping_detail_items` / `ods_lingxing_fin_wms_outbound_orders` | `gov_integration_sync_runs`（一次运行全部店，一页一工作项） | run id + 店铺 + 时间窗 + 页号（明细：店铺 + 发货单号） | 手动 / 每周三上海 04:00、04:30、05:00 错开 / 回填；默认关闭 | 沿用任务中心权限 | Rocky 侧代码 AI（财务板块） | `in_review` | `PRPs/finance-settlement-profit-v3.md` §10 PR-2 | TBD | 一个店失败不影响其他店；运行级 `SYNC_FIN_STORE_PARTIAL` / `SYNC_FIN_ALL_STORES_FAILED` |
| `flow-pmc-domestic-task-center-sync-v1` | Governed task-center external sync | 领星仓库列表 / 批次明细 / 库存流水（入库） | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | `ods_lingxing_domestic_batches`、`ods_lingxing_domestic_warehouse_statements` → 每个本地仓一版 `gov_domestic_board_publications` + `mart_domestic_inbound_batch_board` | `gov_integration_sync_runs`（manual / schedule / retry） | 调度槽 + config | 任务中心定时（上线默认关闭）或立即同步；流水默认最近 30 个上海日 | `integrations:execute` | Rocky | `approved_for_implementation` | `PRPs/pmc-domestic-inbound-board-m1.md` | TBD | 全部 type=1 未删除本地仓逐仓取数，批次带零库存；成功配对后各仓在同一事务里一起发布，任一仓失败则全部不发布、都保留上一版 |
| `flow-pmc-purchase-task-center-sync-v1` | Governed task-center external sync | 领星采购计划 / 采购单 / 采购入库 | `ods_api_raw_blobs` + `ods_api_raw_request_refs` | 采购 ODS → `dwd_purchase_*` → `dws_purchase_board` 等 | `gov_integration_sync_runs`（manual / schedule / retry） | 调度槽 + config | 任务中心定时（上线默认关闭）或立即同步；默认最近 7 个上海日（更新时间） | `integrations:execute` | Rocky | `approved_for_implementation` | `PRPs/pmc-purchase-board.md` | TBD | 成功后自动 DWD 发布 + DWS 刷新，失败保留上一状态 |

PR #61 merged the Integration Sync Governance + Lingxing SKU Detail Foundation V1 at `e8bc130`.
The new server ProductList flow remains `approved_for_implementation`, not implemented or executed.
It is limited to the 2026-09-13 Source Decision; no real `batchGetProductInfo`, other provider call,
automatic schedule, legacy MySQL/`raw_lingxing_api` write, frontend change or RAW artifact commit is approved.

## Listing 生命周期边界与发布前核查（后续候选）

- 生命周期复用真实库存、销量及历史流程证据；启动期、修复期、销量与趋势按已确认的自然日规则计算。经营起点后无每日销售行且无已知对应同步异常时按零经营活动处理；不补造库存、起点或历史业务决定。
- `app.modules.listing_rule_config.release_preflight` 在只读事务内复用正式周期、`inspect_listing` 和批次共享缓存；扫描当前全部 Listing，按账号、店铺统计生命周期候选、评级动作、待处理业务流程和阻塞原因。删除独立旧 SQL 判定，不使用最低有效日或全店广告费必须大于零的旧限制。不创建快照、不发布、不调用外部接口。
- 验收及注册步骤见 `docs/sop/listing-auto-release-acceptance.md`；与 #411 配套，真实数据及 CI 尚需验收，不在此 PR 操作生产。

## Notification / Webhook Registry

| Notification ID | Provider | Purpose | Source Event | Secret Ref | Recipient Scope | Dedup / Cooldown | Permission Key | Owner | Status | PRP | PR | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
|  |  |  |  |  |  |  |  |  |  |  |  |  |

## Status Definitions

| Status | Meaning |
|---|---|
| `planned` | 已规划，未批准实现 |
| `candidate` | 候选，证据不足 |
| `approved_for_implementation` | Owner 已批准精确实现范围，尚未实现或合并 |
| `approved` | 精确范围获批，未必实现 |
| `implemented` | 已合并并有验证证据 |
| `blocked` | 存在明确阻塞 |
| `deprecated` | 不再新增使用 |
| `superseded` | 已被另一条目取代 |

## Update Checklist

- [ ] 状态有 PRP/PR 或负责人决定证据。
- [ ] 来源、RAW、目标层、读写方和前端依赖可追溯。
- [ ] 权限、data scope、敏感性和 freshness 已说明。
- [ ] 只记录 `secret_ref`，没有秘密值。
- [ ] 同一 PR 同步更新受影响的 Page/Task/Module catalog。


## 国内仓入库批次 M1（2026-10-20，本地实现待真实验收）

| ID | 类型 | 来源/目标 | 权限/边界 | 状态 |
|---|---|---|---|---|
| ext-domestic-warehouse-statement | External | LX-F0CE5B7F589B wareHouseCenterStatement → RAW/独立ODS | 领星只读、显式账号/仓库/窗口、默认关闭 | implemented_local |
| ext-domestic-inbound-batch | External | LX-1181D4F827FB getBatchDetailList → 既有RAW/批次ODS | 包含零库存，账号/仓库隔离 | implemented_local |
| storage-domestic-warehouse-statements | Storage | ods_lingxing_domestic_warehouse_statements | RAW引用、来源run，append-only | applied_production_20261020; source_runs_published |
| storage-domestic-inbound-board | Read model | mart_domestic_inbound_batch_board + gov_domestic_board_publications | 有版本的IB×SKU×归属；不改收货DWD | applied_production_20261020; source_runs_published |
| export-domestic-inbound-csv | Export | 上述两来源 → CSV/脱敏JSONL/manifest | 不连接数据库，未执行真实采集 | implemented_local |
| api-domestic-inbound-board | API | GET /api/pmc/domestic/inbound-batches（列表/summary/detail/trace） | pmc:domestic-batch:read，经页面权限策略与source-account scope；只读mart | implemented_local; not_deployed |
| frontend-domestic-inbound-board | Frontend dependency | inbound-batches列表/summary/trace + 用户主动选择的预览CSV/manifest | API按来源权限；文件只在浏览器内存校验，不上传/写库 | implemented_testing; pending_real_data_acceptance |

Owner：项目负责人。PRP：PRPs/pmc-domestic-inbound-board-m1.md。来源决策：docs/data-sources/decisions/pmc-domestic-inbound-board-decision.md。实现本次不含Git上传/部署；真实任务结果另行验收。密钥只通过安全运行配置，不写入registry。


2026-10-20国内仓执行结果：0049已应用；惠州仓16168批次1528/30天流水1264成功，当前入库mart1441行，版本化保留两版。时区负责人确认Asia/Shanghai；CSV同源、哈希和汇总已核对。DOMESTIC同步开关已关闭；公共gov_parse_jobs只用于DWD，本模块ODS使用已有run/work-item与DataLineage，不改其结构。前端接新API，当前开发后端需重启加载路由；未部署生产服务。精确证据见PRPs/pmc-domestic-inbound-production-execution.md。

## 2026-10-20 入库批次选项增量（本地实现）

| 接口/消费 | 来源及用途 | 边界 |
|---|---|---|
| GET /api/pmc/domestic/inbound-batches/filter-options | 当前入库 MART/GOV 的完整可见范围；DIM店铺名称、DWD SKU当前负责人 | pmc:domestic-batch:read + 页面策略 + 账号范围；warehouse_id；业务状态只返回禁用能力 |
| 入库 list/summary owner_uid | DWD identity + product_info_current，account+SKU唯一active身份，EXISTS | 当前负责人语义；不查询收货DWD，不复制行/数量 |
| 批次页三个下拉 | backendRequest + React Query用户范围/仓库key + ReportFacetSelect/AntD Select | loading/empty/error+retry；packing不请求；不写DB/不调领星 |

决策：pmc-domestic-inbound-filter-options-decision.md；PRP：pmc-domestic-inbound-filter-options.md。无新增表/字段/迁移、无生产变更。状态建设方案为候选，不表示实施。

## 2026-10-20 国内仓最新本地数据发布

当前开发环境已明确为local 127.0.0.1:55432/LOCAL_DATABASE_NAME，0049已就绪。重新只读拉取领星惠州16168近30天W3（1296）及当前完整W1（1541），通过RAW/ODS审计后发布1个版本，MART1454行。所列是本地数量，不替代上午生产审计。真实来源新鲜度17:43北京时间。GET入库list/summary/options/detail/trace读取本地当前版本；原收货/batches保持不变。没有生产DB连接/修改、无migration/env/权限变化；本地必要治理配置默认关闭，无定时。路由真实本地DB合成鉴权联调200，运行服务匿名401，本地IAM用户/会话为0，未验证浏览器登录。详细证据见PRPs/pmc-domestic-inbound-local-execution.md。


## 2026-10-20 采购看板本地数据已导入

负责人授权全量采购看板依赖复制到local 127.0.0.1:55432/LOCAL_DATABASE_NAME/public。源生产只读，未重新采集领星；采购来源最新观察时间10-17 18:00:43，不能把10-20本地重算时间视为采集时间。27张非空来源表及完整FK父记录、每条相关记录最新血缘已导入，人工覆盖源为0。核心结果：DWD计划1119/采购单784/明细867，DWS看板867/周期652/重算后待处理711；店铺9、Listing3223、SKU当前资料1435、产品1301。接口只读真实本地DB合成鉴权联调200：看板867、待采购计划196、负责人17；店铺/负责人筛选和带收货详情通过，匿名401，真人浏览器登录态未代替验证。原国内仓1454/用户29保留，所有本地同步/定时/外呼关闭。没有改schema/env/认证/生产或部署。执行与逐表清单：PRPs/pmc-purchase-local-data-execution.md；Navicat：docs/delivery/local-purchase-import-verification.sql，7查询已实跑。仍dev、未提交推送。


## 2026-10-20 国内仓打包单审批本地M1

来源决策READY_FOR_PRP及负责人本轮授权；四表OPS发号/订单/分配+EVT事件，0050接本地0049，保留已有迁移及业务资料。候选来自当前入库MART×符合条件Listing；builder v2把既有ODS良品/锁定证明规范化到MART payload，本地重新发布保留旧版，当前1454行。GET不查ODS、不调用外部。8个API见pmc-domestic-packing-approval-api.md；POST独立动作权限，可信账号隔离、幂等/并发库存/统一北京日发号/不可变事件。前端真实列表、审批弹窗、筛选/重试/分页及历史审计已接通。所有写入仅本地验证is_test=true，生产写保护；原采购与IAM保留，未自动授权角色。AD/manual/OWS/装箱/六态为后续切片。验证与逐表记录：docs/delivery/pmc-domestic-packing-approval-verification.md。继续dev，未新建分支/提交/推送/部署。

## 国内仓打包审批M2：最终手工流程（2026-10-21）

2026-10-21，当前dev，本地127.0.0.1:55432/LOCAL_DATABASE_NAME。最终范围是手工添加打包单与审批前同SKU商品身份修改；系统打包单管理已按负责人要求删除。没有生产访问、提交、推送或部署。

流程：先选择当前批次看板的入库单×SKU，再选择同账号同SKU的有效Listing目标店铺/ItemID；GTIN/MSKU跟随Listing，不能自由修改SKU。填写数量、报关、收货仓备注和原因后，仅保存待审批申请，不发PK、不分配库存。通过审批时重新核对当前来源和Listing指纹、库存上限，并在单事务中发PK、分配原来源库存和写不可变审计；驳回需要原因。多个手工申请共用原入库库存池，可分批审批但不可超量。

跨店铺以当前批次看板入库单为依据，保存原始和目标快照，不要求不存在的领星审批/转移单，不修改领星库存归属。缺少报关信息默认不报关并标记default；人工选择标记manual。未知到货数量保持未知。全部审批仍受local-only/is_test保护，不创建领星OWS或调用WFS。

手工新增需独立packing-manual-create动作权限；页面只读权限不能提交。既有approve/reject动作和来源账号隔离继续生效，不自动授予角色或用户权限。

本轮本地历史：0051已执行，保留其迁移历史；0052接0051，已在全库备份并检查pg_restore目录后仅应用本地。0052确认OWS关联表为空后删除，停用3条系统管理动作定义；新增ops_domestic_packing_manual_requests，保存来源复合外键、来源/目标快照、数量、报关、备注、原因、操作者、请求JSON/哈希、账号幂等键和UTC提交时间。原发号/审批/分配/事件四表沿用；orders的原快照与最终身份字段用于审批，0051剩余兼容字段不代表存在系统管理功能。

负责人最新要求：后续本地开发不再自动新增或执行迁移编号。本次不增加0053，不回退现有0051/0052。未来结构调整记录SQL及影响；上线前必须单独整理最终生产迁移方案，从生产实际版本验证，不把本地迁移历史直接当作发布批准。当前代码依赖新表/字段，不能只部署代码。现有local-only审批保护也不代表生产写入已开放。

前缀 /api/pmc/domestic/packing-approval，复用标准success/data/error/meta/request_id响应。

|方法/路径|用途/参数|权限与校验|
|---|---|---|
|GET /manual/sources|入库单×SKU来源，keyword/page/page_size及既有PackingQuery筛选|页面读+来源账号；当前发布惠州仓；余额含本地分配扣减|
|GET /manual/{board_id}/options|source_account_ref，返回来源指纹与同SKUListing身份及listing_version|页面读+来源账号；不跨账号|
|POST /manual|source_account_ref、warehouse_id=16168、board_id、source_version、target_store_id、target_item_id、listing_version、qty、customs、rwh、reason、idempotency_key|manual-create+local guard；同SKU/当前有效Listing/可用量/原因；响应id和pending|
|GET /pending/{candidate_id}/edit-options|source_account_ref，读取候选与目标身份|适用于自动候选或手工申请|
|GET /pending、/pending/summary|沿用现有列表及统计，追加origin=manual待审行|手工来源变化时阻断，成功审批后退出待审|
|POST /pending/{candidate_id}/approve、/reject|沿用既有命令，approve扩展目标店铺/ItemID、listing_version、edit_reason|独立approve/reject；单事务幂等、并发库存、审计|

其余历史及事件接口保持。/packs及/orders/{id}/link、/void、/test-flag已删除。来源、Listing、库存或状态变化返回冲突而非假成功。完整原接口契约见pmc-domestic-packing-approval-api.md；具体模型以packing_schemas.py为准。

验收证据：docs/delivery/pmc-domestic-packing-approval-m2-verification.md。

## 2026-10-21 报关与操作列最终调整

下拉仅有“报关”和“不报关”，列表、手工添加、审批弹窗一致，没有可选“默认规则”。初次显示服务端自动结果，未修改时内部命令仍为default，并非前端第三个选项；用户选择后命令declare/skip，结果标记manual，随审批保存，列表暂存不直接写库。

优先产品purchase_remark（当前DWD产品快照所指原始成功响应，按商品ID精确匹配）。字段存在但为空视为无明确备注，默认false；字段不可用时回退同账号同SKU当前DWD所指ODS采购计划/采购明细item_purchase_remark/remark/plan_remark。否定词优先。采购兜底最新明确不报关优先，否则任一历史当前单据明确报关则报关，否则默认false。单据只读取DWD当前版本所指ODS，不能累加同一单据历史旧版本；拆分采购行去重。

既有MART payload新增customs_proof：value(bool)、source(default/product_remark/purchase_remark)、rule(domestic.customs.v1)、field、remark(最多500字)、ref(来源RAW引用或ODS记录UUID)、observed_at。Candidate映射customs_default、customs_default_src与customs_proof，来源证据进入candidate_version；default命令由后端取当前自动结果，人工选择记manual。订单现有customs_value/customs_src及JSON快照/不可变事件保存审批结果，不覆盖历史。旧无证据快照兼容默认false，不追写历史审批。

数据整理在既有发布流程完成，正常业务GET不访问RAW/ODS、不调用领星；CSV不带该新增数据库备注证据，不能声称CSV和本次备注富化字段相同。未改库存、商品身份和到仓日期。

本地备份后重建当前1454行发布版本，其中155行产品采购备注判定报关，1299行默认不报关；旧发布版本保留，MART历史总4362。迁移仍0052，无新表/字段/约束、无0053，历史4审批/3分配/4事件和用户29保留。

操作列“修改”普通按钮、“审批通过”蓝色主按钮、“驳回”普通按钮，统一间距和最小280px列宽（兼容已有窄列设置），权限/业务阻断逻辑不变。当前仅进行本地本模块验证，不进行全局测试；全局回归待用户后续功能全部完成后统一安排。


## PMC 仓库打包（2026-10-21 本地开发中）

- 决策：`docs/data-sources/decisions/pmc-packing-warehouse-decision.md`；API/字段：`docs/delivery/pmc-packing-warehouse-api.md`；SOP：`docs/sop/pmc-domestic-packing-warehouse.md`。
- NEW_SYSTEM_OWNED：ops_domestic_packing_box_sets（PK唯一当前装箱头/首次完成与版本）、ops_domestic_packing_box_lines（当前箱行）、ops_domestic_packing_notes（延迟备注投影）、ops_domestic_packing_variance_cases（未装/超发处置投影）、ops_domestic_packing_notification_outbox（待配置通知任务，无发送器）。历史由只INSERT的evt_domestic_packing_events记录。
- 只读来源：已批准PackingOrder、当前MART/GOV、产品CURRENT、可靠关联收货DWD。业务GET不访问RAW/ODS/外部接口。
- API前缀 /api/pmc/domestic/packing-warehouse；GET orders/summary/filter-options/detail/events；POST boxes/done/rebox/unpacked/customs/notes；登录/IAM/账号范围，动作分别授权，不自动授予角色。
- 未装resend在同事务减少原PackingAllocation的有效qty（保留原Order.qty和审计），下轮人工审批余额读取该有效占用；void保留排除占用且不改领星库存。
- 状态：本地业务及模拟联调已验证，新增ops_domestic_packing_extra_allocations；POST supplemental-inbound/supplemental-sync由中台独立授权。多装足额确认占用，不足记录blocked与本地outbox；真实领星provider未配置，mock仅回滚验收app。异常卡片、来源审计、并发预算已验证；外部消息与货件/领星写入未接入。
- 本地schema SQL独立存档并有备份；0052未改。生产必须另行整合Alembic迁移并完整验证。


> 占位名称说明：`LOCAL_DATABASE_NAME` 与 `ISOLATED_TEST_DATABASE_NAME` 分别表示负责人已批准的本地开发库和隔离测试库；执行前必须与获批本地配置中的实际数据库名逐字核对，并同时核对环境、host、port及连接后数据库身份。占位名称不是可直接执行的数据库名，也不授权其他本地库或生产库。历史数量、指纹及备份哈希保持原记录。
# 2026年10月27日 采购与批次ItemID集合契约补充

范围：既有PMC采购列表/订单详情ItemIdRef.identities与国内仓入库批次item_identities。权威输入为现有采购计划/明细ODS及同账号店铺SKU的Listing DIM；采购DWS刷新物化集合、检索索引及证据至既有JSON，采购GET仅映射DWS；批次沿用既有来源加载位置。多值不重复数量，采购标量仅唯一时填写；批次multiple表示多值关联，不表示错误。权限不变，无迁移和新同步任务。决策与回滚见docs/delivery/pmc-itemid-legacy-alignment-20261027.md，SOP见docs/sop/pmc-itemid-multiple.md。

## PMC-PURCHASE-UNIFIED-SYNC（2026-10-27）

状态：已撤回（2026-10-28）。按负责人要求，任务中心、采购父子接管及统一调度变更恢复 main；不注册或启用采购父任务。原同步入口保持 main 行为。当前整改证据见 `docs/delivery/pmc-scope-rectification-20261028.md`。


## PMC 采购看板 / 国内入库 · ItemID 归属规则 v2（2026-10-31，local）

- 触发：某采购单（案例）采购备注有 ItemID、Listing 管理能搜到，看板却「待打包单」。探查：`dim_walmart_listings` 该行 `local_sku` 为空，旧规则要求「同店铺 + 本地 SKU 相等」才采信备注号码。
- 规则 v2（负责人决定）：备注 ItemID 以**店铺**验证（同店铺 Listing 存在即采信）；Listing 本地 SKU 非空且 ≠ 采购 SKU → 标 `sku_mismatch`（lineage `item_identities[].sku_mismatch`、`item_id_evidence.sku_mismatch`，证据规则号 `purchase.remark.store.v2`）；无备注时第 2 档在 Listing 本地 SKU 为空时按采购明细 `payload.msku` 匹配（`OdsRemarkTexts.line_msku_by_key`）。
- 规则只有一份：`pmc_purchase/item_id_resolution.py`（纯函数 `resolve_item_identities`），采购看板 DWS（`pmc_purchase/refresh.py`）与入库看板 / 打包单候选（`pmc_domestic/board_item_ids.py`）都调用它，各自只负责收集输入（哪些备注、哪些候选 Listing）和存放结果；打包单候选的 Listing 查找与编辑选项同时按归属到的 ItemID 查（`packing_repository.py` / `packing_service.listing_rows`）。存储是否也合并（统一归属表）待运行一段后再定。
- 不改表结构；生效需重跑采购 DWS 刷新（`scripts/refresh_pmc_purchase_dws.py`）。
- 待办：`dim_walmart_listings.local_sku` 为空的根因（领星配对 / 接口字段）与同步侧回填，另行处理。
## Approval applicant display-name resolution

- Existing approval and clearance GET responses add `applicant_name`.
- Source: `app_users.id`, `display_name`, `username`.
- Resolve only identities in already authorized result rows.
- Applicant IDs remain unchanged for authorization and audit.
- Missing or unverified identities return null.
- No new tables, migrations or historical record updates.
- Status: local implementation pending runtime verification.

## 2026-11-25 历史打品跟踪兼容（热修复回归 Git）

- 既有打品看板、明细、单商品详情/已保存评分读取及打品判定接口复用原登录/账号范围，不新增端点、物理字段、表、迁移、前端或调度。
- 来源：`mart_listing_management_current` 的真实 Listing；应用库 `biz_new_product_registry`、`biz_new_product_performance_current`、`biz_new_product_tracking_current` 的显式历史登记、原始评分及初始评级；完整身份 `source_account_ref + store_id + item_id`；两数据源独立查询。人工补录证据 `data_coverage_json.historical_tracking_import_v1`，来源 `manual_historical_import`。普通新品列表和采购入口仍要求原小批量测品标签。原始风险与供应链评分独立留存，不映射为现行 trust。
- 仅已登记的历史商品获得打品读取兼容，不按代采标签自动批量入选。现有 WFS 证据与最终判定锁定规则继续有效；历史原始数据不随 PR 分发，不重复补录。打品自动规则分析不是本次范围。
- 生产热修复已由负责人页面验收；Git 版本尚待完整预检、PR 审核和正式发布。回滚代码会恢复旧筛选范围，历史数据保留，不随代码回滚直接删除已产生业务记录。

<!-- SKU_PROGRESS_MANUAL_BATCH_0100 -->

## SKU progress manual/batch continuation (0100, local candidate)

| Interface | Method | Source / scope | Consumer | Status |
|---|---|---|---|---|
| /api/new-products/sku-progress/manual | PUT | biz_new_product_sku_progress + biz_new_product_sku_progress_events; scoped account and version, deny split DB / preview | NewProductSkuProgressPage | Candidate, not deployed |
| /api/new-products/sku-progress/list | GET | existing MART + progress version / edit flag | NewProductSkuProgressPage | Candidate |
| /api/new-products/sku-progress/purchase | POST | existing durable per-SKU/store claim; sequential batch UI; no new provider path | NewProductSkuProgressPage | Existing gates unchanged |

Source decision: docs/data-sources/decisions/sku-progress-manual-0100-decision.md. API: docs/api/sku-progress-manual-0100.md. SOP: docs/sop/sku-progress-manual-batch-0100.md.

## WooCommerce product storage foundation (0104)

| Dataset | Layer / authority | Status |
|---|---|---|
| raw_woocommerce_products | RAW / sanitized source observations | local schema only |
| dim_woocommerce_products | DIM / WooCommerce observed current product | local schema only |
| map_woocommerce_listing | L6 / confirmed existing Walmart identity | local schema only |
| biz_woo_publish_brand_rules | New-system configuration | local schema only |
| biz_woo_publish_settings | New-system versioned configuration | local schema only |
| biz_woo_submission_store_configs | New-system external submission ID mapping | local schema only |

No API, scheduler, or export activated. See PRPs/woocommerce-products-storage-foundation.md.

## WooCommerce real catalog and rules (local acceptance)

| Interface | Authority | Access |
|---|---|---|
| GET /api/woocommerce/products | DIM + exact Listing mapping; page-scoped current Listing MART / successful monitor MSKU, brand, sale and strike price + currencies (same Listing projection; explicit no-strike flag); SQL pagination/count/filter | authenticated |
| GET /api/woocommerce/products/description/{store_id}/{product_id} | DIM plain-text descriptions, on-demand full content | authenticated |
| GET /api/woocommerce/products/rules | Current local config | authenticated |
| PUT /api/woocommerce/products/rules | Versioned new-system config | authenticated |
| POST /api/woocommerce/products/listing-links | Exact confirmed mapping batch lookup (read only); Listing 主表独立站列（V21）按现有账号/店铺/Item 关联显示商品数量，无确认关联不等于未上架；仅展示，不新增导出、排序或筛选接口 | authenticated |
| GET /api/woocommerce/products/sync-stores | Store labels and task-account refs, no secrets | authenticated |
| Task Center: woocommerce/woocommerceProducts | Verified stored credential; read-only upstream -> RAW / DIM | existing task-center permissions and account scope |
| Manual CLI woocommerce_products.sync | Verified saved credentials; read-only upstream -> RAW / DIM | explicit operator |

Automatic upstream catalog read scheduling is opt-in via the existing Task Center; default off. No publishing, submission, export, or notifications. See `docs/data-sources/decisions/woocommerce-products-catalog-rules-decision.md`.

<!-- NP_REVIEW_TABLE_FIELDS_20261203 -->
新品测评复核列表本地候选：`review_details` 为可空字段，仅对当前页已授权复核记录返回。以正式审批快照账号、店铺、Item ID 精确匹配 `mart_listing_management_current`，按同账号 SKU 读取 `dwd_lingxing_sku_product_info_current` 负责人；缺失或不唯一不猜测。申请来源为人工提交复核。仅补充展示字段，不读成本、不改快照、审批动作、数据范围或分页统计；沿用经营只读源及账号范围。新增批量查询而非逐行接口。真实数据、权限及性能验收、完整 CI 待执行。

<!-- NP_REVIEW_WORKBENCH_PRELOAD_V1 -->
Evaluation review current-page preload (local candidate): `review_details.preloaded` contains the same authorized review detail fields (snapshot, evidence, events, version) and a read model shaped like `PurchasePageRead`, with `unit_purchase_cost_cny=null`. Current Listing and operating data reuse the existing page-bounded purchase batch readers and read-only source scope; they are not the immutable review snapshot. Only exact account/store/Item ID and authorized review application/version/status/applicant are joined. Normal valid-cache drawer opens make no detail GET; missing/invalid cache keeps the old guarded fetch path. Direct review actions keep their fresh read and existing versioned review endpoint. No new endpoint, database write, external provider call or scoring change. List latency and full project tests pending local acceptance.

<!-- NP_REVIEW_APPROVE_OPTIONAL_REASON_20261203 -->

## 2026-12-03 新品测评复核审批意见（本地候选）

既有 `POST /api/new-products/evaluation-reviews/{application_id}/decision`：`approved` 时 `reason` 选填（省略或空字符串均可）；`rejected` 时去除首尾空白后至少 5 个字符；最大长度 4000 不变。请求模型与业务服务同步校验。审批账号、版本、原始证据、风险、后续业务保护、审计及重新核算流程均不变。仅本地候选，完整项目测试及页面验收待完成。

## 打品成功可选补货（本地实现候选）

| 接口 | 权威来源及隔离 | 行为 |
| --- | --- | --- |
| `POST /api/new-products/tracking/replenishment` | 0088 独立补货申请及真实打品成功记录；登录、账号/店铺/Item ID 范围（与新品首采一致，不额外检查动作权限） | 可选组合确认，事务原子性，客户端 request_id 幂等，待审批防重复 |
| `GET /api/new-products/tracking/listings` | 当前页独立补货状态 | 只读批量预加载，不覆盖首采状态 |
| `GET /api/approvals/workbench/read` | 独立补货申请、账号及申请人/审批人可见范围 | 后续补货分类，随当前页返回 |
| `GET /api/approvals/new-products/purchases/{id}`、`/stores`、`POST .../{id}/decision` | 独立补货与现有首采各自记录 | 复用店铺/数量审批和领星写入安全门禁，补货审批不改打品结果；待真实验收 |

### 打品跟踪操作入口调整（本地候选）

复用当前页 `tracking_replenishment` 和首采状态，待审批时只读显示当前采购摘要，成功商品可直接通过 `POST /api/new-products/tracking/replenishment` 申请补货；无需读取新的接口、无数据模型变更，不改变首采数量、审批权限和打品锁定。

## 2026-12-03 新品表现人工备注（本地候选）

`GET /api/new-products/listings` 当前页新增 `performance_remark`；`PUT /api/new-products/performance/remark` 按精确三元组写入独立 L10 人工版本表 `manual_new_product_performance_remarks`。仅已有新品表现页面权限及原数据范围，版本冲突拒绝覆盖；记录 before/after、actor、request_id、UTC 时间；无外部调用、无评分采购写入。候选迁移 0107，非空拒绝降级。见 `docs/api/new-product-performance-remark.md`。

## 2026-12-03 新品表现测评进度排序及WFS展示

`GET /api/new-products/listings` 新增可选参数 `elapsed_days_order=asc|desc`；现有 `listing.wfs_available_quantity` 用于 WFS数量列。排序在原有筛选后、分页前处理，复用测评天数证据及冻结快照；无数据结构变更。见 `docs/api/new-product-performance-progress-order.md`。

## 2026-12-03 五个产品业务报表导出（candidate）

| 接口 | 来源、权限与状态 |
|---|---|
| `GET /api/report-exports/{report}/columns` | 当前用户授权字段分组；page/action/field permission；candidate |
| `POST /api/report-exports/new-products/performance` | 原新品表现列表及备注/Woo映射；现有 Listing export action；candidate |
| `POST /api/report-exports/new-products/tracking` | 原打品详情、跟踪/采购记录；现有 Listing export action；candidate |
| `POST /api/report-exports/new-products/sku-progress` | 原SKU进度列表；一SKU多Listing展开；现有 Product export action；candidate |
| `POST /api/report-exports/clearance/clearance-analysis` | 原风险池列表、库存/销售/任务；完整筛选及全局排序；现有 Listing export action；candidate |
| `POST /api/report-exports/clearance/clearance-management` | 原清货申请和经营数据；现有 Listing export action；candidate |
| `iam_audit_events` | 复用已有审计记录，不新建表；操作者/范围/列/筛选指纹/状态/文件引用 |

[数据源决策](../data-sources/decisions/product-report-exports-20261203.md)，[API](../api/product-report-exports-20261203.md)，[SOP](../sop/product-report-exports-20261203.md)。真实数据库、完整 CI、页面及性能验收未完成；不执行迁移。

## 2026-12-03 每日销售 / 订单利润图片展示（本地候选）

- 每日销售：既有 `GET /api/sales/daily-sales` 返回 `items[].picture_url`，来源为 `mart_daily_sales_item_day.picture_url`；前端接入原有 ImageCell。
- 订单利润：既有 `GET /api/sales/order-profit` 增量返回可空 `items[].picture_url`，使用原有范围聚合的同账号、同 Item ID、已筛选的每日销售记录首个非空图片；单日、范围 SQL 聚合及排序读取路径统一传递该字段。缺失保持 null，不跨账号补图。
- 数据源沿用 `docs/data-sources/decisions/data-pages-daily-sales-listing-order-profit-decision.md`；仅详情读取带图片，汇总查询不新增图片聚合；不新增 SQL 往返、API、权限、表、迁移、同步任务或外部调用。前端沿用现有缩略图和悬停预览。
- 状态：本地补丁候选，完整项目测试与页面验收待执行。

## 2026-12-15 每日销售 / 订单利润 WFS 临时止损

- `mart_daily_sales_item_day` 与 `mart_order_profit_sku_day` 继续使用商品管理标准 WFS 费用；低价附加费按现有规则仅加一次。标准单位费用不包含附加费。
- 结算日实际费用事实 `fact_walmart_wfs_fee_actual` 保留，不作为销售日经营成本，待订单身份、销售日归集、覆盖率及附加费口径独立验收和负责人批准后另行发布。异常监控、结算事实及外部同步不变。
- 生产紧急修复已由负责人执行并验收；本 PR 不执行历史重算、迁移、生产写入或外部调用。完整 CI 待验证，禁止未验收合并。

## 2026-12-15 运营计划自然周期统计

- 运营计划沿用现有每日销售 MART、账号及商品数据权限；当前周期为 LA 业务日左闭右开区间 `[period_start_date, period_end_date)`，月度、季度预测剩余天数不含下一周期首日。
- 上期表现采用完整自然月或自然季度，而非当前周期等长回溯；不改变计划目标、归属及利润来源。无新增 API、字段、表、迁移或外部调用。
- 生产已由负责人完成热修复并抽查五个周期各十款商品，独立 SQL 比对通过；本 PR 完整 CI 待验证。

## 打品跟踪共享商品备注

- `GET /api/new-products/tracking/listings`：打品跟踪页面权限下返回现有 `items[].performance_remark`，按当前分页的账号、店铺、Item ID 批量读 L10 `manual_new_product_performance_remarks`。
- `PUT /api/new-products/performance/remark`：新增可选 `scope=tracking`，默认原 `performance`。校验对应页面权限、原数据范围及精确跟踪登记；复用原版本和审计记录，不新增数据源、迁移、外部调用或同步任务。候选实现，待隔离验收。


## Listing 生命周期与等级任务中心（本地开发候选）

- 单一正式调度入口：`internal/listingLifecycleGrade` 继续复用原任务中心租约、50条批次、同日检查点及双 advisory lock。拒绝非正式/专用测试绑定，不再回退旧计算；历史 Celery 任务名仅用于安全消费旧消息，旧发布任务拒绝执行。保留历史审计表与已有规则版本；旧诊断直接写入、等级发布与生命周期写入均拒绝执行；旧模块中的历史只读/测试辅助逻辑尚需调用方审计后删除。
- C/D跟进：正式评级发布与跟进任务同事务，复用原任务表，按完整商品身份与LA计算日去重；同一正式计算结束时只检查本次已发布且当前仍有效的C/D快照，使用原中国执行日期恢复遗漏，不改既有任务状态。不会自动补造历史备份中的任务、处理人、处理日期或处理说明。历史备份恢复另行核对授权。

- 自然日稀疏记录口径（负责人确认，本地候选）：首次 WFS 可售日期是经营起点；在 Listing 固定计算窗口内，无商品每日销售行且无已知对应同步异常的日期按零销量、零活动财务输入处理，仅用于 Listing 计算，不写回每日销售 MART。起点前缺失、其他 MSKU 的实际销售行、真实无效成本/币种及明确同步失败不补零；库存仅用真实 WFS 事实。
- 复用 `gov_integration_sync_runs` 的账号、接口、显式 LA 日期区间、状态、工作项计数与 `gov_integration_sync_anomalies` 的账号、店铺、商品、MSKU、业务日期、未关闭状态。只作反向异常保护，不以成功状态或首次可售日期冒充上游数据完整性凭证。缺失日期区间的旧任务无法准确映射到具体业务日，不猜测；退款事件区间不直接当作订单财务日。无新表、字段、外部接口、调度或上游写入。
- 同一批次按账号及窗口复用只读同步异常查询；正式发布独立重读并在提交前校验该批证据变化，保留逐商品隔离、历史版本和已有等级审计。尚未真实数据库验收。

- `internal/listingLifecycleGrade` 是内部全量计算任务，不调用外部 API；复用现有任务中心配置、运行记录、工作项、租约、失败记录及账号数据权限。
- 系统强制清货复用现有清货申请、审批和销量读取链路；进行中任务按实际销量更新进度及原事件日志，仅原系统审批身份匹配且实际销量达到审批数量后才完成归档。每批推进检查点之前核对每个商品的快照覆盖，无法取得身份或写入审计的失败必须有明确失败记录；不新增表或外部请求。
- 业务规则配置时间为唯一时钟，默认北京时间 22:30。初次部署注册默认启用并排队首轮全量任务；再次注册不会重置管理员的暂停决策。
- 先生命周期、后等级；同日、同 LA 截止日及同规则版本，严格检查生命周期结束时间。已发布快照不可因重试被删除。
- 五项 Listing 环境配置默认 true，显式 false 仍为停用覆盖。现有两个独立 Beat 入口不再定时投递；不调整其他任务队列。
- 评级仅使用每日销售的有效日数据，不再要求额外闭合凭证；缺失、重复、异常金额、成本或有效天数不足时阻止发布，任务中心记录原因。
- 生产注册命令为 `python -m app.modules.listing_rule_config.task_center --apply`，正式部署及每日销售真实数据验收后执行；本 PR 不操作生产。
- 生产数据覆盖、CI 和任务注册尚需实际验收；不新增上游凭证生产链路。

## 2026-12-15 WooCommerce manual price RBAC (candidate, no migration)

| Interface | Authority / access |
|---|---|
| GET /api/woocommerce/products | Existing authenticated DIM catalog; each row additionally returns canEditPrice from existing pricing action; no change to read visibility |
| PUT /api/woocommerce/products/{store_id}/{product_id}/price | Existing verified WooCommerce price write/readback and biz_config_audit; reuse action:products:product-management:recalculate-pricing, super-admin wildcard retained, no additional Woo store scope |

No new permission catalog entries, migrations, provider endpoints, business tables or automatic grants. The existing pricing action also retains its original recalculate operation. See [API](../api/woocommerce-price-permission.md) and [SOP](../sop/woocommerce-price-permission.md).


## 2026-12-15 WooCommerce 八站覆盖与提交锁修复

| Interface / dataset | Authority / change | Access |
|---|---|---|
| biz_woo_auto_publish_items | NEW_SYSTEM_OWNED；claim_id UUID 主键，(item_id,target_store_id) 唯一；保留未指定站点旧 REVIEW；PREPARED 为发送前检查点 | 任务执行器写，超级管理员分页读 |
| GET /api/woocommerce/products/publish-records | 声明记录；新增 claim_id，状态包含 PREPARED，按更新时间与 claim_id 排序 | 既有超级管理员 |
| woocommerce/woocommerceAutoPublish | 完整八站目录及 Listing MART；逐站补齐，scope_key=host:item_id；WOO_PUBLISH_SITE_PLAN 记录分状态 pair 数；未知仅 GET 原站 | 既有任务中心权限和独占刊登门禁 |

不新增对外 API、权限或队列；历史商品不修改不删除。详见 docs/api/woocommerce-auto-publish.md 和 docs/sop/woocommerce-auto-publish.md。

## 通知规则中心 V2
| 功能 | 数据输入和输出 | 访问 |
|---|---|---|
| 通知规则管理 | /api/business-rules/notification-studio，版本、草稿、试发和投递查询；ops_notice_versions / heads / states / outbox | 超级管理员，持久用户校验，按治理账号绑定 |
| 定时判断 | 八个页面的现有数据表与有效人员映射，逐页字段见 docs/data-sources/decisions/notification-studio.md | business_connectors.notification_tick，按试发与自动发送分别校验，自动发送仅限当前上线版本 |
| 目标复核 | 已启用飞书群机器人、应用可见目录、有效用户绑定，动态归属沿用负责人映射 | 试发或上线时校验，Worker 在投递前复核，沿用投递记录与限额 |

契约见 docs/api/notification-studio.md。启用新规则须明确指定数据有效期。旧版 P1 目录维持草稿范围。

## 2026-12-22 SEM 广告调用迁移（本地）

SEM 广告使用 walmart-sem-sync。扣费查询、报表申请、状态和下载走同一条线路。保留 35 天范围和历史请求号。遇到同店未决申请时，日常任务记录 WALMART_WRITE_PENDING_REVIEW 并顺延，补拉返回忙碌。验收时分别核对两个报错店的云端别名、拒绝原因、扣费页数与日报覆盖。仅凭 EVENT_INVALID 无法确定根因。 数据源仍为 Walmart，见[验收和回退](../runbooks/walmart-sem-sync.md)。

## 2026-12-22 WFS 费用与评价报名调用迁移（本地）

WF-1（2026-12-26，candidate）沿用 [WFS 费用 PRP](../../PRPs/finance-wfs-fees-v1.md) 的评价报名接口、权限与任务记录。仅首请求明确卖家未加入时，采集记录和任务中心优先按 empty 与 WFS_REVIEW_SELLER_NOT_ENROLLED 显示未开通，从 finished_at 满 168 小时后首次适用调度复查。未开通不写快照或 RAW，其他错误沿用原策略。

WFS 费用与评价报名使用 walmart-finance-wfs。已切店按审核映射、网关授权、任务开关和操作人数据权限筛选，无需 FINANCE_WFS_REPORT_STORES 或 SSH 主机别名。未切店仍需原财务白名单、别名和映射。评价报名保留独立开关。先应用 0131 迁移。已有 request_id 直接续查，新申请先保存 submission_ref，同店报表共用写入台账。429 等公共恢复流程核实，未决或查询不完整时禁止重发。 数据源仍为 Walmart，见[验收和回退](../runbooks/finance-wfs-fee-report-sync.md)。

## 2026-12-22 打款额对账调用迁移（本地）

数据源仍为 Walmart。walmart-finance-recon 仅使用两个已审核 GET，见[验收和回退](../api/finance-payout-recon.md)。

## WFS 报表列表与运行进度修复

数据源沿用 [WFS 定向补拉决策](../data-sources/decisions/finance-wfs-report-backfill-decision.md)。按运行事件 WFS_REPORT_JOBS_RESOLVED 的 job_ids 读取 ops_walmart_wfs_report_jobs，按来源账号及当前店铺权限返回可见进度。查询不调远端，不提供报表文件、令牌或申请引用。见[接口说明](../api/integration-sync-task-api.md)。

### fin-store-total-1222 · 店铺结算利润

沿用 GET /api/finance/settlement-profit/summary 与 page:finance:settlement-profit:view。primary 有效回款明细、账期、订单成本及账单汇率经原重算写入 mart_settlement_reconcile_store_period.detail.store_profit。页面独立展示所选店铺整月实扣汇总及日报核差，缺期或旧结果不拼接金额。无新同步、密钥、数据表或权限。见 [数据源决策](../data-sources/decisions/fin-store-total-1222.md) 和 [接口说明](../api/finance-settlement-profit.md)。

### fin-ad-fix-1222 · 结算利润广告

沿用 [财务 V3](../data-sources/decisions/finance-settlement-profit-v3-decision.md) 和 [自动归店决策](../data-sources/decisions/integration-sync-ad-store-decision.md) 既有来源及权限。计算层读取同店相邻期的完整度和 SEM 付款方式。分期 detail 为对平页提供日期异常、渠道覆盖和归属提示，见 [接口](../api/finance-settlement-profit.md) 及 [补充 PRP](../../PRPs/fin-ad-fix-1222.md)。无回填、无新增外部调用。

任务中心 WFS 进度沿用原任务，`wfs_reports[].download_ready` 来自任务最近一次 Walmart READY 状态。已提交时默认显示等待平台生成，就绪显示待下载。仓储费满一小时仍在生成则重新申请，每任务最多提交三次，详见 [WFS 报表运行手册](../runbooks/finance-wfs-fee-report-sync.md)。

ADS-BILLING-1223 增补 · 八店授权读取和受控批次入库使用同一事实表，详见 [八店契约](../api/ads-billing-cn2501.md)。正式来源 ads:店铺编码，设备接口仅限本机，禁止用于财务结算。

ADS-RECON-1223 · [对账接口](../api/ads-billing-reconciliation.md) · [来源决策](../data-sources/decisions/ads-billing-reconciliation-decision.md) · [PRP](../../PRPs/ads-billing-reconciliation.md)。GET /api/ads/billing/reconciliation 按正式店铺、广告主和账期读取 ADS 当前版本、已发布日报及有效结算流水。同一结算报表内的广告抵扣返还与原扣款按唯一证据组合核对。只读候选，不自动审核或核销，不影响利润。

## 2026-12-24 WFS 账期核对查询

GET /api/finance/wfs-fees/periods/reconciliation，reconcileFinanceWfsPeriods，财务 WFS 模块只读，账号 × 店铺 × 账期。来源、权限与新鲜度见[数据源决策](../data-sources/decisions/finance-wfs-period-review.md)和[接口说明](../api/finance-wfs-fees.md)。同一 PostgreSQL 快照汇总有效行，明细和汇总支持 unassigned，0136 登记金额字段，尚未部署。

## WFS 平账（0137）

财务 → WFS 费用明细。GET /api/finance/wfs-fees/lines/{line_id}/amount-edits，POST 同路径及 /api/finance/wfs-fees/lines/{line_id}/amount-preview。manual_wfs_amount_versions 仅追加，fact_walmart_wfs_fee_lines.override_usd 为当前投影。读写授权、撤销和冲突见[接口说明](../api/finance-wfs-fees.md)。未启用审批或利润准入。

## WFS 审批（0138，关闭）

POST /api/finance/wfs-fees/periods/review，GET /api/finance/wfs-fees/periods/history。按账号、店铺、账期、版本读取 cfg_wfs_period_review、audit_wfs_period_actions、ops_walmart_wfs_report_jobs 和核对快照。同步成功后在已批准范围内自动确认容差内金额。超差由 adjust 权限逐期确认并留痕，财务人工初审、终审。详见[接口说明](../api/finance-wfs-fees.md)。

## WFS 账期与结算利润

店月汇总和重算按账单日读取已批准的 cfg_wfs_period_review 和 WFS 当前审批快照，启用范围内使用有效费用并记录 wfs_snapshot。默认关闭，不回填。详见[结算利润接口](../api/finance-settlement-profit.md)。


### #511 M1–M8 既有接口权限更新

沿用 [来源决策](../data-sources/decisions/rbac-phase1-m1-m8.md)。[WFS](../api/finance-wfs-fees.md) 按来源店铺过滤后聚合，任务重新核权。[ADS](../api/ads-billing-reconciliation.md) 按来源、店铺及广告主匹配。[通知](../api/notification-studio.md) 按收件人重读受控引用。无新增外部接口或业务表。


### 日记账导出复核（0147）

`POST /api/finance/cashflow/exports` 读取 std_finance_cashflow_lines、manual_finance_cash_line_state，按资金账户及版本复核后写 iam_audit_events。实现和授权见 [日记账 API](../api/finance-cashflow-import.md)。无新数据源、外发、文件存储或财务写入。导入详情新增可选 void_impact，通知版本 JSON 新增可选 groupFields，沿用原有表。

## 超管业务资格复核

[接口与验收说明](../delivery/permissions-only/business-super-admin.md)覆盖 ADS、采集历史、结算审核、审批补充和清货撤销。沿用会话、权限、范围及原业务事实表，接口字段、来源、粒度和同步条件不变。

### 日记账更正手工流水账户及币种（codex/journal-edit-account-currency）

沿用 PATCH /api/finance/cashflow/manual-lines/{line_uid}，更换账户时提交目标账户及 currency_code。校验双账户权限与月锁，审计变更。见 [数据源决策](../data-sources/decisions/journal-edit-account.md) 和 [接口说明](../api/finance-cashflow-accounts.md)。无迁移。

### 日记账手工编辑（codex/journal-manual-edit）

仅 PATCH /api/finance/cashflow/manual-lines/{line_uid}，沿用账户范围、版本、月锁及事件审计。见 [数据源决策](../data-sources/decisions/journal-manual-edit.md) 和 [接口说明](../api/finance-cashflow-accounts.md)。无新数据源或迁移。

### ALERT-03A 运营业绩日周月报

GET /api/sales/performance-report 从 mart_daily_sales_item_day 读取 LA 两期日行，按账号、店铺、本人绑定及字段权限过滤后仅汇总已有 USD，异常币种仅提示，不换汇。无外部调用、写库或新表。见[来源决策](../data-sources/decisions/sales-performance-report-decision.md)、[接口](../delivery/alert-03a-api.md)及[交接](../delivery/alert-03a-handoff.md)。

### 告警投递重试（#556 后续修复）

五个 alert_scripts 任务复用 ops_alert_script_runs.summary 保存当日已确认的投递 UUID、尝试次数、失败及去重数量。ops_alert_script_marks 中 ARR-05-ACK 记录目标和商品组合的回执，ARR-05 表示商品已获全部当前目标确认。无新表、接口或权限。见[投递与回滚说明](../delivery/alert-delivery-retry.md)。

任务中心 WFS 同批进度复用现有运行查询。以 gov_integration_sync_run_events 的可见任务为起点，从 ops_walmart_wfs_report_jobs 读取同次排期同范围的自动费用任务，按同店同源关联 raw_walmart_wfs_fee_files 统计行数。仅返回授权店铺，详见 [同步任务 API](../api/integration-sync-task-api.md)。

### PMC WFS 已创建货件

`/pmc/wfs/created-shipments` 复用 GET `/api/pmc/wfs/pending-packing/rows` 及 POST `/api/pmc/wfs/pending-packing/label-batch`。见[数据源决策](../delivery/wfs-created-source.md)及[接口、权限和回滚](../api/pmc-wfs-pending-creation-api.md)。无新增同步或建单入口。

- 2026-12-28 [财务结算账单](../api/finance-settlement-bills.md) 读取授权账期，独立下载归档原件。见 [数据源决策](../data-sources/decisions/finance-settlement-bills-decision.md)。
- 2026-12-28 [结算账单计划](../api/finance-settlement-bills.md) 从任务中心和当前应用的 Beat 配置只读投影，无新增任务、表或授权。
- 2026-12-28 [沃尔玛原件及历史明细](../api/finance-settlement-bills.md) 使用官方 v1 原始归档与逐页核验的去敏流水，只读展示，不回写已结财务数据。

## 结算利润页面的只读核对栏

结算利润 stores 提供店铺与账期范围。订单审核 periods、WFS periods/reconciliation、结算利润 reconcile 分别提供订单进度、WFS 审核状态、广告扣款和花费快照。按店铺和账期键匹配。仅复用现有 GET，无新数据写入或权限键。见[操作说明](../runbooks/finance-settlement-profit-store-month.md)。

## 结算利润展示字段

现有 summary 增加 split_fees、income_view、platform_view、hide_zero。月表和原账期商品快照是结算利润的唯一展示依据。订单、账单、WFS、领星费用及资金汇率仅在查询时补充参考字段，不回写，不增减核算金额。资料不足时保留原核算值，新增字段待核实。见 [接口说明](../api/finance-settlement-profit.md)。

## 财务回款与历史归档

- 2026-12-28 财务回款对账沿用 availableReconFiles / reconFileJson，增加稀疏交易期核实和部分失败提示。见 [决策](../data-sources/decisions/finance-walmart-recon-payout-decision.md)。

- 2026-12-28 财务官方历史归档复用 availableReconFiles / reconFileJson，仅写 raw_walmart_recon_report_pages，见 [操作手册](../delivery/walmart-recon-history-1228.md)。

PMC 国内仓复审 | GET orders/{id}/targets、POST return 和 reapprove | ops_domestic_packing_orders、分配、事件及同账号 Listing | 见 pmc-domestic-packing-approval-api.md。

- [PMC 货件管理](../api/pmc-wfs-pending-creation-api.md#货件管理) 扩展已创建列表，复用当前发布的入仓进度及原店铺范围，见[数据源决策](../data-sources/decisions/pmc-shipment-management.md)。

## ADS-GROUP-1230

[SP 广告组商品查询](../api/ads-group-items.md) GET /api/ads/ad-groups/items，读取同步配置及日报归属，不写业务数据。

## 每日销售个人列模板 #646

GET / PUT / DELETE `/api/sales/daily-sales/table-views`，使用 `page:sales:daily-sales:view` 和登录主体本人范围。应用状态 NEW_SYSTEM_OWNED，复用 user_table_views，页面 sales_daily_sales。仅保存列键顺序、模板名称及必要元数据。无业务数据、外部同步、浏览器双写或迁移。参见[接口与接入说明](../api/account-table-views.md)和[来源决策](../data-sources/decisions/sales-daily-table-views-decision.md)。

### 清货单条审批调整（2026-12-30）

[POST /api/clearance/applications/{application_id}/review](../api/clearance-review-plan.md) 沿用清货审批权限和店铺范围。批准数量取 biz_clearance_applications.approved_qty，计划日期优先取 biz_clearance_events 的 running 事件，缺失时沿用申请快照或 submitted 事件。

### FIN-EXPORT-1231 结算利润导出和列配置

POST /api/finance/settlement-profit/export 只读复用月度、分期商品列表和展示投影。GET、PUT、DELETE /api/finance/settlement-profit/table-views 仅操作当前账号的 user_table_views，页面键 finance_settlement_profit。权限、参数、错误见 [接口说明](../api/finance-settlement-profit.md)。无外部同步或新表。

### PMC 国内仓 · 新打包单预留自动核销

既有国内仓批次、仓库流水、批次流水任务成功后，按[来源和字段定义](../data-sources/decisions/pmc-packing-release.md)核对当前已发布批次与 WFS 发货明细。ops_domestic_packing_allocations.reconciled_qty 为已核销件数，NULL 为历史，不回填；evt_domestic_packing_releases 记录分配、SP、数量和证据。无新增接口、同步源或权限，审批候选与预算统一按剩余预留计算。
