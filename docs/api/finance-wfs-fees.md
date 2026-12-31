# 财务 · WFS 费用明细（`/api/finance/wfs-fees`）

`InventoryTransferFee` 在明细、筛选、核对和 Excel 中文列统一显示为「ITS调拨费」。筛选参数及原文列保留英文，入库运输费单独列示。

Rocky 2026-11-12 口径：一个 tab、一张表、一列费用类型；展示已归属到商品的全部 WFS 费用；导入按钮所有店铺可用；
页面仅支持手工导入入库运输报告。结算与仓储费报表走「自动拉取」。PRP：`PRPs/finance-wfs-fees-v1.md`、`PRPs/finance-settlement-profit-v3.md` PR-0。

## 费用范围与来源

| 来源 `fee_source` | 报表 | 费用类型 `fee_type` | 到商品 |
|---|---|---|---|
| `settlement` | 沃尔玛结算报表（SETTLEMENT；接口下载或卖家后台「服务费 → 下载」） | Refund、PrepServiceFee、MultiChannelFulfillmentFee、LostInventory、InventoryTransferFee、InventoryRemovalOrder、InventoryDisposalOrder、FoundInventory、DiscountAdjustment、DamageInWarehouse、RC_InventoryDisposalFee、Charge、WFSWalmartFaultReturnRestockedFee、ReturnProcessingFee（以报表为准，新类型照原名收） | 报表自带 GTIN；无 GTIN 按规则分摊 |
| `storage` | 仓储费报表（WFS_STORAGE_FEE） | StorageFee | 报表自带 GTIN / Item ID |
| `inbound` | 入库运输报告（卖家后台） | InboundTransportationFee | 按货件 → 货件商品件数分（沃尔玛远程采集的入库货件明细 `fact_walmart_wfs_inbound_items`：itemQty，没有时 receivedQty）；报告里的货件号都属于同一家店时自动认店 |

结算报表里的 **FulfillmentFee（配送费）不入表**；有交易日期的仓储费和入库运费汇总行保留作核对依据，按下述规则替换。

金额 `amount_usd`：我方视角，正 = Walmart 付我们，负 = 扣费（结算报表 Net Payable 取反）。

## 表

- `raw_walmart_wfs_fee_files`：每个上传 / 同步 / 历史迁入的文件一条（原件按 sha256 存档在 `media_storage_root`）；`status` parsed / rejected / empty；仓储 / 入库记账期和头部总额。
- `fact_walmart_wfs_fee_lines`：一行 = 报表一笔；`(source_account_ref, store_id, line_key)` 唯一。`line_key`：结算中的入库运输扣费和退款按 WFS Reference ID、类型、交易日期和同日序号区分，重导按同日内容复用历史键，不批量改历史记录。同日同引用号有多条且无法唯一匹配更正，或其他费用命中历史运输扣费或退款的旧键时拒收（409 WFS_AMBIGUOUS_REFERENCE）。其他结算费用按 WFS Reference ID（没有就 日期+类型+Reason+金额+GTIN+PO 的哈希，重复行按序号区分）；仓储 = GTIN × 账期；入库 = 货件 × 账期。分摊子行 `parent_line_id` 指向原行，子行 `attribution=allocated`。`missing_since`：仓储 / 入库同账期重传时上次有、这次没有的行。
- `manual_walmart_wfs_fee_adjustments`：人工调整留痕（realloc / company / verified），不改原行的报表字段。
- `mart_walmart_wfs_fee_checks`：店铺 × 账单期 × 费用类型，领星 vs 本表（ok / diff / lx_only / report_only），可标已核实。

## 归期与归属

- 归期：结算报表按扣费周五（`date_charged`）找领星同店同类同日账单行 → 同店同日任一账单 → 账单期起止包含 → 多期重叠取较晚（`bill_match` 记依据）；RC_InventoryDisposalFee、ReturnProcessingFee 领星按天出账，按交易日。仓储按账期止日。入库运输专报保留原报告区间，按同店货件的结算交易归期。
- 归属 `attribution`：matched（GTIN 对上商品表）、unmatched、allocated、allocated_check（新卖家补贴基数 × 10% 与返还额差 > 1%）、unallocated、company。规则见 `app/modules/wfs_fees/attribution.py`，和 7~10 月手工表一致。
- 分摊：按比例最大余数法分到分，每行与原行同号，Σ = 原行；人工分摊过的行重导后原金额变了 → 标「已分摊，基数待核」，依据写「原金额已变，人工分摊需重做」。
- 同日同引用号的退款重拉时保留已有货件号，空值可补全。两个非空货件号冲突时拒收并提示复核。
- 跨日处置费复核：已有唯一有效记录，引用号、订单号、GTIN 和金额全部一致，且领星该订单商品金额仅有一笔、日期与原记录一致或文件同时列出已存日和账单日时，跳过重复出现的处置费，保留已入账日期。
- 仓储自动导入：若首日为周日或末日为周六，且唯一匹配到的账单有仓储扣费并全部记在周五，下载后还要按整期核对金额。超出原有对账容差时使用 WFS_STORAGE_DAYS_MISMATCH 转人工核对，警告说明需核实相邻周六。不平移回款日，不自动替换重叠原件。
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
| `POST /imports`（body = 文件；头 `X-File-Name`、`X-Store-Id`） | import | 仅接收入库运输报告。按内容识别 CSV；ZIP 逐个处理 CSV（最多 50 个，每个解压后 ≤16MB、合计 ≤64MB）。返回 `items`，其他类型逐文件标为 `rejected` 并给出原因。账期取自报告；认不出店铺时返回 `needs_store=true`，选店后带 `X-Store-Id` 重传。 |
| `POST /lines/{id}/adjust` `{kind: realloc|company, reason, payload:{shares:[{gtin,item_id,msku,amount}]}}` | adjust | 分摊合计必须等于原金额 |
| `POST /checks/verify` `{store_id, report_key, fee_type, reason}` | adjust | 标已核实；金额变了自动清掉 |
| `GET /report-sync` | view | 自动拉取状态（WF-2）：`enabled`（任务中心这条开没开）、`schedule_enabled`（定时开没开：没开时点一次只推进一步）、`unfinished`（能跑的店里未完成的任务数）、`stores`（能拉的店铺代码）、`planned`（现在拉会新排的，按类型计数，只算不写）、`skipped_today`（今天已排过、会跳过的）、`running`、`last_run`、`active_jobs`、`failed_7d`、`not_ready`（线路未就绪的店和起始时间） |
| `POST /report-sync`（无请求体） | sync | 立即拉取（WF-2，Rocky 定：不选店不选期，当天拉过的跳过）：在任务中心这条同步上建一次手动运行、交现有队列，返回同上 + `started`；已有在排队 / 在跑的不另开（`started=false`）。今天已排过、但能跑的店还有未完成任务（`unfinished > 0`）时照样建一次手动运行推进它们（终审 P1，当天不重复建报表）。409 `WFS_REPORT_TASK_DISABLED` / `WFS_REPORT_NO_STORES` / `WFS_REPORT_NOTHING_TO_PULL`（没有新排的、也没有未完成的，不建运行），503 `WFS_REPORT_DISPATCH_UNAVAILABLE` |
| `GET /report-sync/jobs?store_code&report_type&status&page&page_size` | view | 拉取记录：一店一类一段日期一行，新的在前（≤ 100 / 页）；三个筛选都可逗号分隔多选（页面抽屉有店铺、状态、类型三个筛选）；每行带状态、沃尔玛状态、错误码、`warnings` 的说明文字、文件数、来源（定时 / 手动）和发起人 |

权限键：`page:finance:wfs-fees:view`、`action:finance:wfs-fees:import`、`action:finance:wfs-fees:adjust`、`action:finance:wfs-fees:sync`（WF-2 起给「立即拉取」用）。错误码前缀 `WFS_FEE_`、`WFS_REPORT_`。

## 配置

- `FINANCE_WFS_PARTNER_STORE_MAP`：结算报表 Partner ID → 店铺 id 的 JSON，真实值只在线上 app.env。用于按 Partner ID 识别店铺。
- `media_storage_root`：原件存档（同资金流水）。

## 历史数据

`backend/scripts/load_wfs_fee_history.py`（上线后按票据在服务器执行，数据不进仓库）：旧系统 `fact_wfs_storage_fee` / `fact_inbound_freight_alloc` 只读导出 → 合成报表导入；已拉的结算报表原始 CSV 直接导入。

## 自动拉取（WF-1，2026-12-12，迁移 0119）

WFS 费用与评价报名使用 walmart-finance-wfs。已切店按审核映射、网关授权、任务开关和操作人数据权限筛选，无需 FINANCE_WFS_REPORT_STORES 或 SSH 主机别名。未切店仍需原财务白名单、别名和映射。评价报名保留独立开关。先应用 0131 迁移。已有 request_id 直接续查，新申请先保存 submission_ref，同店报表共用写入台账。429 等公共恢复流程核实，未决或查询不完整时禁止重发。

运行手册：`docs/runbooks/finance-wfs-fee-report-sync.md`。

- **任务中心**：`walmart` / `walmartWfsFeeReports`，每 5 分钟一次；只排期、挑步骤投 Celery，不调沃尔玛。
  启用与定时由配置控制。任务中心「立即同步」选择有权限的可运行店铺、类型和期间，预览后按精确范围排期和投步骤。财务页「立即拉取」仍按 WF-2 的当日范围运行。两种手动入口都无需等待上海 01:00。普通补数据接口缺少选择范围时拒绝执行。定向提交和重试见[任务中心接口](integration-sync-task-api.md)。
- **排期**（上海 01:00 以后，幂等）：结算报表每店每天一单，日期「今天往前 45 天～昨天」；仓储费按洛杉矶时间检查最近 45 天内结束的完整周（周六到周五），逐店从最早缺口开始，每次只排一段，跳过已覆盖、在途和待核日期，
  导入成功（含空报告）就不再下单，失败的第二天再排一次，个人信息拦下或天数不符的要人看、不自动重排；
  评价加速器每周一次，单独开关 `…_WFS_REVIEW_ACCELERATOR_ENABLED`（全名见 `PRPs/finance-wfs-fees-v1.md` §17），默认关。
- **一步一个 Celery 任务** `wfs_fees.report_step`：
  - 下单前先列沃尔玛上 30 天内同类同范围的请求，有就复用请求号、不下新单；同店同类一小时一单，下单前先记 `last_post_at`。
  - 查状态：提交后前 30 分钟每 5 分钟、之后每 15 分钟；仓储费满 1 小时仍在等待生成则记本次申请失败并重新申请，每任务最多提交 3 次，结算报表仍为 6 小时；沃尔玛 ERROR 直接失败。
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
当时三类报表（结算、仓储费、入库运输）都从卖家后台下载后页面导入，每月一次。

### 结算报表里的店铺周汇总行（PR-0，2026-11-24）

- 结算报表只有配送费（`FulfillmentFee`）行不入表（配送费从领星账单订单行取）；仓储费（`StorageFee`）、入库运费（`InboundTransportationFee`）的店铺周汇总行（无 GTIN）入表，归属 `company`，只用于和领星账单的现金核对，不进结算利润。
- 真实结算报表里的仓储费汇总行**没有交易日期**（一份跨多期的文件只有一行）：无法归到账单期，跳过不入表，导入提示写「仓储费汇总行没有交易日期 N 行，未入表」，不再拒收整份文件；入库运费按货件的行带日期，照常入表。其他类型缺日期仍拒收。
- 入库运输按同来源、同店和货件号匹配专报期间内的结算交易。原额合计须精确相等并唯一指向可确认的账期。仅匹配成功的结算行被替换，分摊子行跟随专报原行。缺失、跨期或金额不一致时专报保留未归期，剩余结算汇总不代表专报已齐。仓储仍按同店同账单期替换。`extra.superseded_by_file` 记顶掉它的文件 id，列表（默认）、合计、核对都不再算它；报表行被标 missing 后汇总行自动回来。接口 `superseded_by_file_id` 字段给页面。
- 核对（`mart_walmart_wfs_fee_checks`）两边都不含配送费；重传空报表（按商品行全部标 missing）后，该期核对也重算，回到汇总行口径。
- 账单期（`report_key`）只在导入时按当时已同步的领星账单归期，之后不自动补：**先同步沃尔玛账单，再导 WFS 报表**。账单晚到的，重导同一份文件即可重新归期并重算顶掉标记。
- 上线步骤：线上任务中心若已登记 `walmart` / `walmartWfsFeeReports` 接口，停用（`is_enabled=false`）或归档；按票据重导 16 个历史结算 CSV（同一份文件重传只补行、不重复入账）。

## 账期核对查询（切片一）

GET `/api/finance/wfs-fees/periods/reconciliation` 只读，operationId 为 reconcileFinanceWfsPeriods。保留原 /periods 作为筛选器。统一响应 data.items 含店铺、账期、起止、账单日、currency_code、bill_amount、report_amount、delta、双方笔数、分类差异数 differences、待归属笔数 unresolved、缺失来源 missing_sources 与 categories 分类明细。金额精确十进制字符串，缺侧和无法比较的差额为 null。meta 记录来源与表。

参数 store_id、report_key、period 可重复，period 取 店铺ID|账期键 以支持多店精确匹配，与 report_key 互斥。month 按订单审核生效分界日计算账单月 YYYY-MM，months 提供候选月份，status 按整期状态筛选，page 从 1 开始，page_size 默认 50、上限 100。total 为过滤后数量，counts 为选择状态前的分组数量。未归期明细通过 /lines、/summary 加 unassigned=true 查询。

matched 为总额绝对差小于 0.015 USD，diff 为超差。分类允许差异抵消。bill_only、report_only、unassigned、pending_period、currency_error、missing_report 分别为仅账单、仅报表、未归期、账期未就绪、币种异常、缺少对应报表。no_fees 只表示当前两侧无费用记录。金额核对不代表来源完整、初审或月结放行。专报缺失按来源类别提示，读取不写归期和审批状态。

401 未登录，403 无权限或无店铺范围，422 参数非法。0136 只注册 field:finance:wfs-fees:amount，不给角色自动授权。上线前管理员须为授权用户配置此字段与店铺范围，结合 page:finance:wfs-fees:view 使用。账期选项、明细、汇总、核对和文件同受保护，调整与核实继续要求动作权限。回退先撤销新增字段授权，再回退 0136。

## 平账接口（0137，默认不授予权限）

以 /api/finance/wfs-fees/lines/{line_id} 为前缀。GET /amount-edits 按版本倒序展示原行历史。POST /amount-preview 传 currency_code=USD、expected_version 和 amount（最多四位小数的目标金额，显式 null 表示撤销）。返回报表原额、当前和拟生效金额、分类与全期前后差额、分摊预览及 preview_token。POST /amount-edits 另传预览令牌、confirmed=true、非空 reason、evidence 与 Idempotency-Key 请求头。锁定账期并重新验证快照，一次提交原行、子行、版本证据与核对结果。返回版本与审核依据。撤销使用同一命令并追加记录。

要求页面、金额字段及店铺授权。预览及写入另需 action:finance:wfs-fees:amount-edit。409 包括月结、预览过期、幂等键冲突、来源未齐、分摊不守恒。确认填入最终带符号金额。amount_usd 的接口值为生效金额，report_amount_usd 为报表净额，original_amount 仍指折扣前金额。edit_conflict 表示来源变化需复核。账期增加 original_total、edited_rows。原始金额不写回，已有编辑历史禁止删表降级。

## WFS 账期审批（0138）

迁移只建规则、事件和动作目录，cfg_wfs_period_review 默认空表，不授予权限。无适用的有效签批规则时 review_status 为 disabled，不自动生成历史，写操作返回 REVIEW_DISABLED。规则按账单日匹配且不得重叠，profit_enabled 单独默认关闭。

GET /api/finance/wfs-fees/periods/reconciliation 支持 review_status 和 finalizable。返回 confirmation_status（incomplete 数据待齐、pending 待确认、auto_confirmed 自动确认、manual_confirmed 人工确认）、review_version、snapshot、review_status、first_actor、final_actor、review_comment、blocker、final_blocker、changed_after_review、can_finalize。GET /api/finance/wfs-fees/periods/history 按 store_id、report_key 查历史。POST /api/finance/wfs-fees/periods/review 传 Idempotency-Key、items（1 到 100 个 store_id、report_key、version、snapshot）、stage（confirm/first/final）、decision（pass/reject/revert）、comment（退回必填）、confirmed=true。逐期事务返回 status、error、replayed。初审和终审分别要求 action:finance:wfs-fees:review1、review2，均要求页面、金额字段、店铺授权。无审批或数据权限返回 403，参数非法 422。

账期超差返回 CONFIRMATION_REQUIRED。凭 action:finance:wfs-fees:period-confirm 和原金额、店铺、页面权限，逐期提交 confirm/pass 并填写原因。保留原差额，来源快照变更须重新判断。未配置规则只展示核对结论，不落审批事件。系统确认不改变审批阶段。仅人工初审后可按规则准入利润，历史系统初审不具备准入资格。整期总额在容差内、无待复核编辑、专报来源齐全且结算任务已覆盖账期时可自动确认。仅分类差异不拦截。状态失效、月结、来源缺失、未处理归属、初终审同人、编辑人终审、过期版本均由后端检查。账单同步在生效后复核受影响开放期。规则与审批事件只追加，降级前检查有无历史和授权。未获首期批准不得配置规则。

## 账期来源与定向补拉

GET /api/finance/wfs-fees/periods 另返回可空的 storage_start_date 和 storage_end_date，表示任务中心认可的已结束仓储区间，含首尾日。沿用 #513 的 PaymentSummary 和唯一 periodRange 回退规则。原 period_start_date 和 period_end_date 保留入账范围，不推断仓储账期。配送费两种拼写均排除，Walmart Fault Return Restocked 按 WFSWalmartFaultReturnRestockedFee 核对。分类、整期和审核签名使用相同范围。

指定补拉读取唯一启用配置，沿用任务中心 options、preview、backfill 接口及权限、店铺范围、幂等和自动跟进。财务页入口另检查 WFS 同步权限。自动确认随有效报表导入、金额编辑、归属变化、账单晚到及结算任务完成复核，结算任务结束时仅复核相交账期。页面查询不写审核结论。

## #511 权限变更（优先于历史示例）

账期、金额、历史、明细及任务须同时具备页面、金额字段、primary 和有效店铺。个人拒绝优先，个人指定替代角色范围。混合越界批次或归属不明的上传整批拒绝。全量拉取只允许有 sync 和全部店铺范围的有效账号，定向补拉继续受任务中心校验。任务执行和重试重新核权。

动作前缀 action:finance:wfs-fees:。adjust 仅调整旧明细，check-verify 标核实，period-confirm 确认差异，amount-edit 编辑金额，review1、review2 各自通过或驳回。普通用户不能自审或兼任两级审核。有效超级管理员可经办及完成两级审核，仍按账期、状态和版本校验并留痕。amount-revoke、review1-revert、review2-revert 独立登记，分别允许在金额弹窗预览并撤销编辑、在审核菜单撤销初审、撤销终审。先撤终审再撤初审，校验版本和账期。未启用审核规则时仍不能审核。

## 跨期核对证据

`GET /api/finance/wfs-fees/periods/reconciliation` 在每个返回账期增加 `cross_period` 数组，默认空。只在已授权店铺内按当前页账期查关联证据，不返回订单号、货件号或商品标识。原权限与金额可见范围不变。

| 字段 | 含义 |
|---|---|
| kind | disposal 表示处置费跨期，inbound 表示入库运输费跨期 |
| total | 带符号的处置费跨期合计或单票运输专报合计，USD 十进制字符串 |
| bill_date / settlement_date | 处置费的领星账单日和结算行所属账单日。运输费为空 |
| shares | 已计入各账期的结算明细汇总。report_date 为账单日，amount 为该期金额，rows 为笔数 |

处置费只关联同店相邻有效账期。按订单号、去前导零的 GTIN、金额及出现次数先核销同一期，再检查两期剩余项是否互相匹配。存在歧义或编辑的证据不采用。运输按同货件在专报期间内的有效结算行分期，专报无重叠、各行可唯一归期且原额合计完全一致时才展示。证据为只读解释，不能再次累加到费用合计，不改变 status、missing_sources、审核签名、月结或利润。

### 运输原件的店铺校验

同一文件的货件须属于同一授权店铺。有领星记录时，要求有效货件全部已映射，并与同一扣款窗口的 WFS 结算原行逐货件核对金额。跨店、调整冲突或缺少证据时不导入。没有领星记录的历史文件仍要求旧入库明细完整且唯一。请勿按交付日期推算扣款账期或改文件金额。运输费只参与现金核对。
