# ODS · 领星 WFS 货件 / 平台仓发货单（PMC WFS 货件看板 PR-1）

- PRP：`PRPs/pmc-wfs-shipment-board.md` §6.1、§6.2、§6.7、§15（PR-1）
- 接口契约：`backend/app/integrations/lingxing/pmc_wfs_contracts.py`；快照 `docs/integrations/lingxing/contracts/wfs-storage-inbound-transport-lx-c95dbd64f2a9.md`、`docs/integrations/lingxing/contracts/wfs-storage-inbound-transport-lx-c99e2d00c76d.md`
- 迁移：`backend/alembic/versions/20261216_0124_pmc_wfs_lingxing_shipments.py`（down_revision `20261215_0123_settlement_profit_review_permissions`）
- 模型：`backend/app/modules/pmc_wfs/lingxing_models.py`
- 同步：`backend/app/modules/integration_sync/handlers/lingxing_pmc_wfs_sync.py`；登记 `backend/app/modules/integration_sync/pmc_wfs_catalog.py`、`backend/scripts/bootstrap_pmc_wfs_shipment_governance.py`
- 运行手册：`docs/runbooks/pmc-wfs-shipment-sync.md`

本 PR 只建表、接同步、在任务中心登记（默认关闭）；不提供 HTTP 读接口、不做页面（看板在 PR-4）。

## 任务中心

| 任务（模块「仓库」） | interface_key / handler_key | 领星接口 | 写入 |
|---|---|---|---|
| WFS 货件－领星货件列表同步 | `wfsShipmentList` / `lingxing.pmc_wfs.shipment_list.v1` | `LX-C95DBD64F2A9` `/cepf/warehouse/api/openApi/queryWFSCargoPage` | `ods_lingxing_wfs_shipments`、`ods_lingxing_wfs_shipment_items` |
| WFS 货件－领星发货单同步 | `wfsShippingList` / `lingxing.pmc_wfs.shipping_list.v1` | `LX-C99E2D00C76D` `/cepf/warehouse/api/openApi/queryShippingListPage` | `ods_lingxing_shipping_lists`、`ods_lingxing_shipping_list_items`、`ods_lingxing_shipping_list_logistics` |

- 登记后接口 `outbound_enabled=false`、配置 `is_enabled=false`、`schedule_enabled=false`、无 cron；每页 200，最多 100 页（超了整批失败，不截断）。
- 执行家族 `pmc_wfs`（`execution_registry.py`），走任务中心标准租约；补派名单自动包含。
- 「立即同步」复用 `POST /api/integrations/sync-configs/{config_id}/run`，沿用 `integrations:execute` 和来源账号范围。只有任务与接口均已启用，且领星接口键、POST 路径、请求类型和处理器与登记规格一致，才允许手动入队。返回 202 表示已入队，同步结果以运行记录为准。手动触发不改变定时计划。
- 打开后建议定时（UTC）：货件 `10 5,17 * * *`、发货单 `30 5,17 * * *`（北京 13:10 / 13:30、01:10 / 01:30，国内仓、采购同步之后）。常量 `PMC_WFS_SHIPMENT_SCHEDULE_CRONS`，本 PR 不自动套用。

## 一次运行

1. 窗口：运行带了起止日期就用（单次最多 400 天）；没带（定时、任务中心手动）= 北京时间「明天」往前共 366 天。领星只能按**创建时间**过滤，所以每次整窗重拉，不传店铺、状态、更新时间。
2. 请求体只有 `offset`、`length`、`start_time`、`end_time`（`YYYY-MM-DD`）；只能走 `LingxingReadonlyClient.fetch_pmc_wfs_page`，通用抓取入口拒绝这两个路径。
3. 每页先存原始层（`ods_api_raw_blobs` / `ods_api_raw_request_refs`，保留策略 `lingxing-pmc-wfs-shipment-list-v1` / `lingxing-pmc-wfs-shipping-list-v1`）。
4. 全部页成功、条数等于 `data.total`、**按业务键去重后的单数也等于 `data.total`**（否则 `SYNC_PMC_WFS_DUPLICATE_RECORDS`，不写、不标缺失）之后，一个事务按键覆盖写，提交前在同一事务里锁住并续租本批次的任务租约（租约已被回收或**已过期**——过期但还没被清理也算——→ `SYNC_PMC_WFS_LEASE_LOST`，整批回滚；翻页中途的续租同样不续过期的租约）；任何一页失败、total 变化、条数不符、某行**键字段**不能用（货件号 / 发货单号、商品行 MSKU 与 GTIN 同时为空、运单号、数组格式）→ 整批失败，ODS 一行不动（原始层保留）。
5. 非键字段（各时间、数量、状态 / 单号等短文本）认不出不挡整批：该字段存 NULL，行的 `payload_json.parse_warnings` 记 `[{field, raw}]`（原值截 64 字），行哈希照旧；运行结果和日志记 `records_with_warnings`（有 warnings 的单据数）。
6. 同一接口同一账号一次一批：PostgreSQL 咨询锁 + 活租约检查，冲突时错误码 `SYNC_PMC_WFS_CONCURRENT_RUN`，不发请求。货件、发货单两个接口互不挡。

## 通用规则（五张表）

| 规则 | 说明 |
|---|---|
| 不删 | 窗口内创建、这次没返回的货件 / 发货单：记 `missing_since`；单据里不再出现的商品行 / 运单号：记 `missing_since`。再出现时清空。读方默认只读 `missing_since IS NULL` 的行 |
| `last_seen_at` | 每次同步返回这一行就更新；不作变化信号 |
| `content_changed_at` | 只有 `row_hash` 变了才更新（新行 = 首次写入时间）。货件 / 发货单的哈希包含它下面的商品行，所以已收数量变了，货件也算变了。财务按它补分「未分摊」 |
| 数量 | 领星没给就存 NULL，不存 0 |
| 时间 | 一律 `timestamptz`（UTC）；领星的北京时间字符串按 +08:00 解析，毫秒 / 秒时间戳直接换算；`0`、空、`0000-00-00` = 没有；换算出错的异常时间戳、2000～2100 年以外的时间算「认不出」（存 NULL + `parse_warnings`，不挡整批） |
| 价格 | 不建运费 / 价格列；`payload_json` 去掉头程分摊、辅料、附件、图片和名字里带 price / cost / tax / fee / currency / amount 的字段（`head_fee_type` 保留）；原始层保留完整响应 |
| 店铺 | `store_id` = 沃尔玛店铺纯数字 ID（约束 `^[0-9]+$`），用领星店铺维度（和 WFS 成本计价流水同一个目录：先按领星店铺 ID，再按店铺名前 6 位唯一匹配）换算；映射不到为 NULL、`store_mapping_status = 'unmapped'`；`lingxing_store_id` 存领星原值 |

## `ods_lingxing_wfs_shipments`（货件，一张沃尔玛货件一行）

唯一键 `(source_account_ref, store_key, shipment_id)`。`store_key` = `store_id`；没映射时 = `lx:<lingxing_store_id>`，所以未映射店铺同步多少次都只有一行。以后映射上了，同一领星店铺的同一货件**改键**（同一行换成 `store_id`），不新开一行。索引：`(store_id, shipment_id)`、`(content_changed_at)`、`(source_account_ref, lx_created_at)`。

| 列 | 领星字段 | 说明 |
|---|---|---|
| `shipment_id` | `cargo_code` | 沃尔玛 shipmentId（结算 / 入库运费报表按它挂） |
| `lingxing_shipment_ref` / `inbound_order_id` | `id` / `in_bound_order_id` | 领星内部单号 / 入库单号，单独列 |
| `shipment_status` / `lingxing_status_code` / `lingxing_status_name` / `sync_status` | `cargo_status` / `status` / `status_name` / `cargo_sync_status` | 沃尔玛状态、领星状态 |
| `fc_code` | `logistics_code` | FC 代码 |
| `distribution_address` / `return_address` | `distribution_addresses` / `return_addresses` | 配送 / 退货地址 |
| `shipping_list_codes` | `shipping_list_codes` | 发货单号列表（JSONB 数组，去重） |
| `creator` | `creator` | 创建人（空 = 沃尔玛自己建的，见 PRP §6.5） |
| `lx_created_at` / `lx_updated_at` | `cargo_create_date` / `update_date` | 创建 / 领星更新时间 |
| `to_pending_at` / `to_await_at` / `to_receive_at` / `to_closed_at` / `to_cancelled_at` | `to_*_time` | 各状态时间 |
| `last_run_id` / `raw_request_ref_id` | — | 最近一次写入的批次 / 原始页 |

## `ods_lingxing_wfs_shipment_items`（货件商品）

唯一键 `(shipment_ref_id, msku, gtin)`：`shipment_ref_id` 指向上表那一行（上表按 账号 + 店铺键 + 货件号 唯一），等同 PRP 的「店铺 + 货件号 + MSKU + GTIN」，未映射店铺也成立；不用行序号。`msku` / `gtin` 没有值时存空串（两个都空的行整批失败）。同一货件里同一 MSKU + GTIN 出现两次时数量相加。冗余 `store_id`、`lingxing_store_id`、`store_mapping_status`、`shipment_id` 便于读；索引 `(store_id, shipment_id)`、`(content_changed_at)`。

| 列 | 领星字段 |
|---|---|
| `msku` / `gtin` / `local_sku` / `product_name` | `msku` / `gtin` / `sku` / `product_name` |
| `declared_qty` | `declare_num`（申报） |
| `shipped_qty` | `shipments_num`（实际发货） |
| `received_qty` | `received_num`（已收） |
| `damaged_qty` | `dameged_qty`（破损，领星原拼写） |

## `ods_lingxing_shipping_lists`（平台仓发货单 SP）

唯一键 `(source_account_ref, shipping_list_code)`；索引 `(content_changed_at)`、`(source_account_ref, lx_created_at)`。和财务 `ods_lingxing_fin_shipping_lists`（shippingList v2，按发货时间、只含已发货）不是同一张表，互不读写。

| 列 | 领星字段 |
|---|---|
| `shipping_list_code` / `shipping_status` / `logistics_status` | `shipping_code` / `shipping_status` / `order_logistics_status` |
| `logistics_provider_id` / `logistics_channel_id` / `logistics_center_code` / `warehouse_id` / `head_fee_type` | 同名（`logistics_center_code` ← `logistics_code`） |
| `creator` / `principal_user_name` / `remark` | `creator` / `principal_user_name` / `shipping_remark` |
| `cargo_codes` | 发货单商品里出现的货件号（JSONB 数组，去重） |
| `lx_created_at` / `delivery_at` / `actual_delivery_at` / `sail_at` / `expected_arrival_at` / `arrival_at` / `actual_due_at` | `gmt_create` / `delivery_time` / `actual_delivery_time` / `sail_time` / `expected_arrival_time` / `arrival_time` / `actual_due_time`（文档拼作 `actual_due_ime`，两种都认） |

## `ods_lingxing_shipping_list_items`（发货单商品）

唯一键 `(shipping_list_ref_id, cargo_code, lingxing_store_key, msku, local_sku)`（没有值存空串，同一键重复出现时数量相加）。`lingxing_store_key` = 商品行的领星店铺 ID（没有为空串）：同一发货单里两个店铺的同一 MSKU 分开成行，各记各的数量（#452 复审）；用领星 ID 而不是沃尔玛店铺号，店铺后来映射上也还是同一行。`cargo_code` = 货件号，和 `ods_lingxing_wfs_shipments.shipment_id` 按 `(store_id, cargo_code)` 关联。列：`store_id` / `lingxing_store_id` / `store_mapping_status`（按商品行的领星店铺换算）、`gtin`、`product_name`、`shipped_qty` ← `shipments_num`、`applied_qty` ← `apply_num`、`box_count` ← `box_num`、`quantity_in_case`。索引 `(store_id, cargo_code)`、`(cargo_code)`、`(content_changed_at)`。

## `ods_lingxing_shipping_list_logistics`（发货单运单号）

唯一键 `(shipping_list_ref_id, logistics_number, tracking_number)`（没有值存空串，两个都空的条目跳过）。`logistics_number` 是货代运单号（众壹按它查，PR-3），`tracking_number` 是跟踪号；不存费用。索引 `(logistics_number)`、`(tracking_number)`、`(content_changed_at)`。

## 迁移与回滚

0124 只建这五张表，不改别的表、不写数据。downgrade：五张表任何一张有数据就拒绝（`rollback blocked`），不删数据；生产要改结构写新的前向迁移。
