# 财务 · WFS 费用明细（`/api/finance/wfs-fees`）

Rocky 2026-11-12 口径：一个 tab、一张表、一列费用类型；展示已归属到商品的全部 WFS 费用；导入按钮所有店铺可用；
接口拉取已移除（见「同步」节），三类报表人工导入。PRP：`PRPs/finance-wfs-fees-v1.md`、`PRPs/finance-settlement-profit-v3.md` PR-0。

## 费用范围与来源

| 来源 `fee_source` | 报表 | 费用类型 `fee_type` | 到商品 |
|---|---|---|---|
| `settlement` | 沃尔玛结算报表（SETTLEMENT；接口下载或卖家后台「服务费 → 下载」） | Refund、PrepServiceFee、MultiChannelFulfillmentFee、LostInventory、InventoryTransferFee、InventoryRemovalOrder、InventoryDisposalOrder、FoundInventory、DiscountAdjustment、DamageInWarehouse、RC_InventoryDisposalFee、Charge、WFSWalmartFaultReturnRestockedFee、ReturnProcessingFee（以报表为准，新类型照原名收） | 报表自带 GTIN；无 GTIN 按规则分摊 |
| `storage` | 仓储费报表（WFS_STORAGE_FEE） | StorageFee | 报表自带 GTIN / Item ID |
| `inbound` | 入库运输报告（卖家后台） | InboundTransportationFee | 按货件 → 货件商品件数分（沃尔玛远程采集的入库货件明细 `fact_walmart_wfs_inbound_items`：itemQty，没有时 receivedQty）；报告里的货件号都属于同一家店时自动认店 |

结算报表里的 **FulfillmentFee（配送费）不入表**；StorageFee / InboundTransportationFee 的店铺级周汇总行也不入表（另有专门报表），只用于核对。

金额 `amount_usd`：我方视角，正 = Walmart 付我们，负 = 扣费（结算报表 Net Payable 取反）。

## 表

- `raw_walmart_wfs_fee_files`：每个上传 / 同步 / 历史迁入的文件一条（原件按 sha256 存档在 `media_storage_root`）；`status` parsed / rejected / empty；仓储 / 入库记账期和头部总额。
- `fact_walmart_wfs_fee_lines`：一行 = 报表一笔；`(source_account_ref, store_id, line_key)` 唯一。`line_key`：结算 = WFS Reference ID（没有就 日期+类型+Reason+金额+GTIN+PO 的哈希，重复行按序号区分）；仓储 = GTIN × 账期；入库 = 货件 × 账期。分摊子行 `parent_line_id` 指向原行，子行 `attribution=allocated`。`missing_since`：仓储 / 入库同账期重传时上次有、这次没有的行。
- `manual_walmart_wfs_fee_adjustments`：人工调整留痕（realloc / company / verified），不改原行的报表字段。
- `mart_walmart_wfs_fee_checks`：店铺 × 账单期 × 费用类型，领星 vs 本表（ok / diff / lx_only / report_only），可标已核实。

## 归期与归属

- 归期：结算报表按扣费周五（`date_charged`）找领星同店同类同日账单行 → 同店同日任一账单 → 账单期起止包含 → 多期重叠取较晚（`bill_match` 记依据）；RC_InventoryDisposalFee、ReturnProcessingFee 领星按天出账，按交易日。仓储 / 入库按账期止日。
- 归属 `attribution`：matched（GTIN 对上商品表）、unmatched、allocated、allocated_check（新卖家补贴基数 × 10% 与返还额差 > 1%）、unallocated、company。规则见 `app/modules/wfs_fees/attribution.py`，和 7~10 月手工表一致。
- 分摊：按比例最大余数法分到分，每行与原行同号，Σ = 原行；人工分摊过的行重导后原金额变了 → 标「已分摊，基数待核」，依据写「原金额已变，人工分摊需重做」。
- 导入规则：同一文件再传只刷新；仓储报表同一 GTIN 多行：同 SKU 合并、不同 SKU 各一行；仓储 / 入库同账期重传 = 覆盖；账期交叉但起止不同 = 拒收；仓储头部 Total 与明细差 > 0.5 拒收；空报告留 0 行记录。人工调整过的行重新导入不重算。

## 接口

| 接口 | 权限 | 说明 |
|---|---|---|
| `GET /fee-types` | view | 费用类型中英文、来源 |
| `GET /periods` | view | 店铺 × 账单期（领星同步的沃尔玛账单；店铺代码 = 店铺名横杠前编号），页面筛选用；没有账单的沃尔玛店铺（领星店铺表）和只有费用行的店铺也各给一行 |
| `GET /lines?store_id&report_key&fee_type&fee_source&attribution&date_from&date_to&q&include_missing&page&page_size` | view | 原行分页（≤ 500），每行带 `children` 分摊子行；每行另带 `customer_order_no`（客户订单号：按 店铺 + `po_number` 从账单明细 `ods_lingxing_walmart_bill_lines`（purchase_order_no → customer_order_no）反查，没有再查领星订单明细 `fact_walmart_order_items`（platform_order_no → reference_no），按页查、不落库；入库货件号对不上为空；子行同父行；Rocky 2026-12-07 两个单号）；`store_id` / `report_key` / `fee_type` / `fee_source` / `attribution` 都可逗号分隔多选（summary / checks / files 同）；`split=yes|no` 筛有 / 无分摊子行的原行；`q` 搜 ITEM ID / MSKU / SKU / GTIN / 货件号 / Reference |
| `GET /summary`（参数同 `/lines`，不分页） | view | 店铺 × 账单期 × 类型 汇总 + 合计，筛选与明细同一口径 |
| `GET /checks?store_id&report_key&only_problem` | view | 核对结果（默认只给没核实的问题） |
| `GET /files?store_id&fee_source` | view | 文件记录 |
| `POST /imports`（body = 文件；头 `X-File-Name`、`X-Store-Id`、`X-Period-Start`、`X-Period-End`） | import | 上传一份报表（CSV，或卖家后台下载的 ZIP：只取里面的 .csv，≤50 个、每个解压后 ≤16MB、合计 ≤64MB），返回 `items`（每个 CSV 一条）；不用选店铺（Rocky 11-13）：结算报表按 Partner ID（`FINANCE_WFS_PARTNER_STORE_MAP` → 以前导入过的同一 Partner ID）认店，其余按文件里的 SKU / GTIN / Item ID 对商品表投票（只有一家店覆盖 ≥ 80% 的可匹配行、且可匹配行 ≥ 有商品信息行的 50% 才算；学到的 Partner 店铺与投票不一致 → 拒收待人选）；文件名里的 Partner ID 只给没有费用行的文件兜底；同一份文件（按内容）已导入到别的店 → 拒收；认不出才拒收并返回 `needs_store=true`，页面在那一行选店后带 `X-Store-Id` 重传——`X-Store-Id` 只补认不出的，不覆盖认出的；接口下载的仓储报表（没有汇总块）要账期头 |
| `POST /lines/{id}/adjust` `{kind: realloc|company, reason, payload:{shares:[{gtin,item_id,msku,amount}]}}` | adjust | 分摊合计必须等于原金额 |
| `POST /checks/verify` `{store_id, report_key, fee_type, reason}` | adjust | 标已核实；金额变了自动清掉 |
| `GET /report-sync` | view | 自动拉取状态（WF-2）：`enabled`（任务中心这条开没开）、`schedule_enabled`（定时开没开：没开时点一次只推进一步）、`unfinished`（能跑的店里未完成的任务数）、`stores`（能拉的店铺代码）、`planned`（现在拉会新排的，按类型计数，只算不写）、`skipped_today`（今天已排过、会跳过的）、`running`、`last_run`、`active_jobs`、`failed_7d`、`not_ready`（线路未就绪的店和起始时间） |
| `POST /report-sync`（无请求体） | sync | 立即拉取（WF-2，Rocky 定：不选店不选期，当天拉过的跳过）：在任务中心这条同步上建一次手动运行、交现有队列，返回同上 + `started`；已有在排队 / 在跑的不另开（`started=false`）。今天已排过、但能跑的店还有未完成任务（`unfinished > 0`）时照样建一次手动运行推进它们（终审 P1，当天不重复建报表）。409 `WFS_REPORT_TASK_DISABLED` / `WFS_REPORT_NO_STORES` / `WFS_REPORT_NOTHING_TO_PULL`（没有新排的、也没有未完成的，不建运行），503 `WFS_REPORT_DISPATCH_UNAVAILABLE` |
| `GET /report-sync/jobs?store_code&report_type&status&page&page_size` | view | 拉取记录：一店一类一段日期一行，新的在前（≤ 100 / 页）；三个筛选都可逗号分隔多选（页面抽屉有店铺、状态、类型三个筛选）；每行带状态、沃尔玛状态、错误码、`warnings` 的说明文字、文件数、来源（定时 / 手动）和发起人 |

权限键：`page:finance:wfs-fees:view`、`action:finance:wfs-fees:import`、`action:finance:wfs-fees:adjust`、`action:finance:wfs-fees:sync`（WF-2 起给「立即拉取」用）。错误码前缀 `WFS_FEE_`、`WFS_REPORT_`。

## 配置

- `FINANCE_WFS_PARTNER_STORE_MAP`：结算报表 Partner ID → 店铺 id 的 JSON，真实值只在线上 app.env。没配的店铺上传结算报表时要选店铺。
- `media_storage_root`：原件存档（同资金流水）。

## 历史数据

`backend/scripts/load_wfs_fee_history.py`（上线后按票据在服务器执行，数据不进仓库）：旧系统 `fact_wfs_storage_fee` / `fact_inbound_freight_alloc` 只读导出 → 合成报表导入；已拉的结算报表原始 CSV 直接导入。

## 自动拉取（WF-1，2026-12-12，迁移 0119）

**只走店铺子服务器线路**（刘云龙终审 #427；和 PMC 建货件共用 `integrations/walmart/store_server/`），没有云函数直连。
能跑的店 = 财务白名单 `FINANCE_WFS_REPORT_STORES` ∩ 子服务器别名表 ∩ 店铺映射，白名单没设一家都不跑；每一步调沃尔玛之前重读开关和白名单（暂停即停）。
运行手册：`docs/runbooks/finance-wfs-fee-report-sync.md`。

- **任务中心**：`walmart` / `walmartWfsFeeReports`，每 5 分钟一次；只排期、挑步骤投 Celery，不调沃尔玛。
  开关 = 任务中心这条的「启用 / 定时」，登记后全关。手动运行 = 任务中心「立即同步」（页面按钮在 WF-2）；
  手动运行不等上海 01:00，任务行 `origin = manual`、`requested_by` = 发起人；只接手动 / 定时 / 重试，补数据 409 `WFS_REPORT_BACKFILL_NOT_SUPPORTED`。
- **排期**（上海 01:00 以后，幂等）：结算报表每店每天一单，日期「今天往前 45 天～昨天」；仓储费每月 3 日起要上个自然月，
  导入成功（含空报告）就不再下单，失败的第二天再排一次，个人信息拦下或天数不符的要人看、不自动重排；
  评价加速器每周一次，单独开关 `…_WFS_REVIEW_ACCELERATOR_ENABLED`（全名见 `PRPs/finance-wfs-fees-v1.md` §17），默认关。
- **一步一个 Celery 任务** `wfs_fees.report_step`：
  - 下单前先列沃尔玛上 30 天内同类同范围的请求，有就复用请求号、不下新单；同店同类一小时一单，下单前先记 `last_post_at`。
  - 查状态：提交后前 30 分钟每 5 分钟、之后每 15 分钟；6 小时没生成记失败；沃尔玛 ERROR 直接失败。
  - 下载后：个人信息检查（只记列名，`pii_blocked`）→ 仓储费核「Days in report period」= 账期天数（不等不导入，`WFS_STORAGE_DAYS_MISMATCH`）
    → 调现有导入 `upload(origin="sync", store_id, period, sync_run_id=任务 id)`。导入规则、顶掉汇总行、核对都不变。
  - 429 只顺延；远端没跑成 / 超时连续 12 次失败；导入出错连续 12 次失败。
- **防重复投递**：投一步写新 `dispatch_token` 并把 `next_action_at` 推到「时间上限 + 120 秒」；任务锁行核对 token，用掉再干活，对不上不调沃尔玛。
- **原件存档**：结算报表一律存（配送费行不入表，算新卖家补贴基数要从原件读）；仓储费 / 空报表导完没有新行就不另存，
  文件行记 `archive_skipped = true`、`storage_path` 为空。手动上传不变。
- **解析警告**：三种已知说明（配送费不入表、仓储费汇总行没日期、店铺周汇总记公司）记在任务 `warnings`、`known = true`，不当失败。

## 同步（已移除，2026-11-24）

> 2026-12-12 起由上面的「自动拉取」取代；下面是 PR 2 旧通道的记录。

PR 2（#346）的沃尔玛接口拉取走的是「生产 → 店铺服务器 SSH」通道，该通道已废弃（Mac 密钥删除、唯一通道改为云函数 GET JSON，不能下载报表文件），线上从未跑通。随结算利润 v3 PR-0 移除：`/sync/status`、`/sync` 接口与页面「同步」按钮、任务中心登记 `walmart` / `walmartWfsFeeReports` 与其 handler、远端执行器 / 运行器、登记脚本。
保留：0091 的表（`ops_walmart_wfs_report_jobs`、`fact_walmart_wfs_inbound_items`，不删不改）、ZIP 解析与导入服务层（页面导入继续用）；入库货件明细与按货件分摊代码标「不启用」。权限键 `action:finance:wfs-fees:sync` 保留登记、无接口使用。
三类报表（结算、仓储费、入库运输）都从卖家后台下载后页面导入，每月一次。

### 结算报表里的店铺周汇总行（PR-0，2026-11-24）

- 结算报表只有配送费（`FulfillmentFee`）行不入表（配送费从领星账单订单行取）；仓储费（`StorageFee`）、入库运费（`InboundTransportationFee`）的店铺周汇总行（无 GTIN）入表，归属 `company`，只用于和领星账单的现金核对，不进结算利润。
- 真实结算报表里的仓储费汇总行**没有交易日期**（一份跨多期的文件只有一行）：无法归到账单期，跳过不入表，导入提示写「仓储费汇总行没有交易日期 N 行，未入表」，不再拒收整份文件；入库运费按货件的行带日期，照常入表。其他类型缺日期仍拒收。
- 同店同账单期导入了按商品的仓储费报表（`fee_source = storage`）/ 入库运输报告（`inbound`）后，对应的汇总行被顶掉：`extra.superseded_by_file` 记顶掉它的文件 id，列表（默认）、合计、核对都不再算它；报表行被标 missing 后汇总行自动回来。接口 `superseded_by_file_id` 字段给页面。
- 核对（`mart_walmart_wfs_fee_checks`）两边都不含配送费；重传空报表（按商品行全部标 missing）后，该期核对也重算，回到汇总行口径。
- 账单期（`report_key`）只在导入时按当时已同步的领星账单归期，之后不自动补：**先同步沃尔玛账单，再导 WFS 报表**。账单晚到的，重导同一份文件即可重新归期并重算顶掉标记。
- 上线步骤：线上任务中心若已登记 `walmart` / `walmartWfsFeeReports` 接口，停用（`is_enabled=false`）或归档；按票据重导 16 个历史结算 CSV（同一份文件重传只补行、不重复入账）。
