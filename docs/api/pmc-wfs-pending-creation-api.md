# WFS 待创建货件 API（C2a 只读列表 + C2b 建货件，迁移 0114）

2026-12-08。来源：`PRPs/pmc-wfs-creation.md`。复用统一 `SuccessEnvelope`。C2a 不调领星、不调 Walmart，也不写任何表。

## 权限与范围

前缀 `/api/pmc/wfs/pending-packing`。查看需 `page:pmc:wfs-pending-packing:view`。`action:pmc:wfs-pending-packing:create`（高风险，会调 Walmart）本期只登记，C2b 才用。两个权限都不默认授予任何角色。打包单按用户的来源账号范围和店铺数据范围过滤。

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/rows` | 一行 = 一个打包单 × 一个货件。待创建行：惠州仓（16168）已审批、已点打包完成、还有箱子没被货件占用的打包单（被挡住的也列出并写明原因）；货件行：`ops_wfs_creation_tickets` 每票一行，建成后每个货件一行。参数：`store_id`、`keyword`（PK / SKU / ItemID / GTIN / MSKU / 单号 / 货件号；另可搜发货单号和运单号）、`only_test`、`completed_from` / `completed_to`（北京日期）、`statuses`（可重复：`pending` / `submitting` / `failed` / `created` / `shipped`）、`only_overdue`、`page`、`page_size`（≤200）。返回 `items`、`total`、`counts`（五种状态 + `overdue`）。 |
| GET | `/options` | 店铺下拉（`dim_lingxing_stores`）和标红天数 `overdue_days`（固定 3）。 |

## 起算日（Rocky 2026-12-08）

只列打包完成（北京日期）不早于起算日的打包单；更早的历史单不列入、不在系统里补建。起算日由服务器环境变量 `WFS_PENDING_FROM`（YYYY-MM-DD）设置，默认 2026-12-08（国内仓 D1～D4 生产上线当天）。因此生产首日页面只会出现 12-08 及以后在新系统里点了打包完成的单；在那之前仓库还用老办法装箱，生产库里没有这样的历史单。本机预览可把起算日调早以看演示数据。

两个端点的 `meta`：`creation_enabled`（C2a 固定 `false`）、`creation_reason`（按钮置灰原因）、`can_create`、`can_view_store_settings`（决定是否显示「WFS 店铺设置」按钮）、`pending_from`（起算日）。

## 标红

打包完成（北京日期）到今天满 3 天、还有箱子没建货件的待创建行 `pending.overdue = true`（被挡住的单也算，Rocky 2026-12-08），页面标红「打包完成 N 天未建货件」。天数固定，不做设置页（Rocky 2026-12-08）。

打包完成人、确认创建人都显示姓名（`completed_by_name`、`created_by_name`，取 `app_users`）。

## 国内仓联动

一旦打包单有箱子被货件占用（`ops_wfs_box_holds` 有行），国内仓改装箱 / 换箱 / 改报关 / 打包完成 / 未装处置返回 409 `WFS_BOXES_OCCUPIED`；备注、补入库单、同步不受影响。

## 表（迁移 0114，不写数据）

`ops_wfs_creation_operations`（一次确认创建）、`ops_wfs_creation_tickets`（计划货件，`inbound_order_id` 唯一）、`ops_wfs_box_holds`（箱子占用，同一箱只能占一次）、`evt_wfs_creation_events`（只追加记录）。任一表有数据时拒绝回退到 0113。

## C2b：建 WFS 货件（Rocky 2026-11-04 / 2026-12-08）

运营有「创建 WFS 货件」权限（`action:pmc:wfs-pending-packing:create`，high）就能直接建，不再逐张批准；点「确认创建」的人和时间记在 `snapshot.confirmation`（`approval_ref = confirm:<幂等键>`），没有这条记录的操作 worker 一律不调 Walmart。是否真的调 Walmart 由服务器变量 `WFS_CREATION_MODE` 决定：`off`（默认）/ `single`（每次只建 1 票，上线单店测试用）/ `batch`。关着时 `meta.creation_enabled=false`、`meta.creation_reason` 写原因，确认创建返回 503 `WFS_EXECUTION_DISABLED`，不占箱子。建货件只走店铺子服务器线路（C2c，`*_WALMART_WFS_ROUTE=store-server`）：主服务器取短期 Token，经 SSH 交给该店子服务器去请求 Walmart。开关打开但线路没开（或已关闭）时置灰写原因，确认创建 503 `WFS_STORE_SERVER_ROUTE_OFF`，不占箱子，不会换成云函数直连（#424 终审；替代 #420 的 `WFS_CHANNEL_READ_ONLY`）。只有 `*_WALMART_WFS_STORE_HOSTS` 里列出的店铺能建，其余店铺确认创建 409 `WFS_STORE_NOT_ENABLED`、不占箱子。线路没准备好（连不上子服务器、执行脚本不在或版本不对、取不到 Token）时确认创建 / 重试 503，错误码分别为 `WFS_STORE_SERVER_SSH_FAILED` / `WFS_STORE_EXECUTOR_MISMATCH` / `WFS_STORE_TOKEN_UNAVAILABLE`，不占箱子；已确认的票在发出前遇到这些情况会判失败、箱子放回，可重试。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/creation-defaults?source_account_ref=&store_id=` | create | 弹窗带出的默认值（WFS 店铺设置：本店铺 → 全部店铺通用 → 系统默认），`expected_delivery_date` = 今天（北京）+ 发货日往后天数 |
| POST | `/allocation-preview` | create | 按箱数分票预览（第一张打包单在顶层，同店铺其他打包单放 `additional_selections`），返回每票实际箱子和 `preview_hash` |
| POST | `/creation-operations` | create | 「确认创建」：同一把国内仓锁下复核版本 / 分票（`preview_hash` 变了 409）→ 占箱 → 记操作；提交后立即在任务中心建一次运行发 Walmart。同一 `idempotency_key` 重放返回原操作，内容不同 409 |
| GET | `/creation-operations?order_id=` | view | 一个打包单的创建记录 |
| GET | `/creation-operations/{id}` | view | 一次确认创建：每票单号、状态、失败原因、回查次数、货件号、FC、箱唛状态、打印次数 |
| POST | `/creation-operations/{id}/actions` `{"action": "retry" \| "reconcile" \| "labels"}` | create | retry：只重试失败的票，先重新占箱，worker 先按同一单号回查、查不到才重发；reconcile：立即回查；labels：补取箱唛 |
| GET | `/creation-operations/{id}/labels/{shipment_id}` | view | 下载箱唛 PDF |
| POST | `/creation-operations/{id}/labels/{shipment_id}/print` | view | 打印箱唛：返回 PDF 并记一次打印 |

执行（`creation_worker`，与 8088 的 14 次真实创建同顺序）：首次提交前分配我方单号 `PMC-<店铺码>-<YYYYMMDD>-<序号>`（= Walmart `inboundOrderId`），先按单号查一次（Walmart 已有就换下一个号），再创建，创建后马上回读拿 FC，再取箱唛。Walmart 拒绝 → 创建失败、写原因、放回箱子；结果不明（超时 / 5xx）→ 提交中，每 3 分钟按单号回查一次，最多 10 次，仍查不到 → 失败、放回箱子。同一单号绝不盲目重发。

任务中心：「WFS 创建结果拉取」（provider `walmart`，interface `wfsCreationResultPoll`，执行族 `wfs_creation`），发版时用 `scripts/bootstrap_wfs_creation_task.py <来源账号>` 登记（配置开、定时关），上线时在任务中心打开每 3 分钟的定时。这个任务只接手动 / 定时 / 重试，不接补数据（建补数据运行 409 `WFS_CREATION_BACKFILL_NOT_SUPPORTED`）。「确认创建」和「重试」只在这个任务已登记、开着、且每 3 分钟的定时已打开时才放行（否则 503 `WFS_CREATION_TASK_NOT_READY`，不占箱子；页面按钮置灰写原因；定时打开但时间写错、不会触发的也算没准备好），保证确认过的票不会停在队列里没人处理（#413 终审）。回查时只有 Walmart 明确回复「没有这票」才计入 10 次；回查本身失败（超时 / 429 / 5xx / 网络）只记一条 `poll_query_failed` 事件，不计次、不判失败、不放箱子，3 分钟后再查。提交过程中程序中途断掉的票（提交中、超过 10 分钟没有回查记录）同样并入 3 分钟回查。立即运行没建出来时，操作记录里有一条 `waiting_task_center` 事件，`evidence.code` 写原因（`WFS_CREATION_TASK_NOT_REGISTERED` / `SYNC_CONFIG_DISABLED` / `SYNC_INTERFACE_DISABLED` / 任务中心的错误码）。

## 方案 A · GET /rows
成功货件的 shipping 提供 message、last_seen_at 和 dispatches。每张发货单含 code、status、shipped_at（优先 actual_delivery_at，其次 delivery_at）、provider_id、numbers 和 last_seen_at。时间按 UTC 返回。作废单不参与发货判断、主单选择或物流查询。有效单中优先选已发货的单据，按实际发货时间（缺失时用领星发货时间）从早到晚排列，无时间的排在同状态组最后，同时间按单号排序。明确待发货的单据不显示发货时间。货件头残留的单号仅在同账号、店铺、货件的明细确认作废时排除。仅有关联作废单时 dispatches 为空，状态为 created。无对应货件时仅提示等待同步。未映射店铺、缺失记录和不属于该来源账号的 SP 不作发货凭证。

已关联且单号齐全、所有有效 SP 均为已发货、已签收或已完成时计入 shipped。状态为空值且有发货时间可作为补充证据。部分发货或待核实仍计入 created。计数在状态筛选和分页前计算。账号、店铺及权限校验与原列表相同。回退本切片无需迁移。
