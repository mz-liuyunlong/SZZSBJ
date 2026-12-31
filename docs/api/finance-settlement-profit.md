# 接口：结算利润（店铺 × 月）

计算版本 2026-12-22.ads.3。GET /reconcile 的 detail 增加三项可选字段。offsite_matched_cycles 按扣款列出 posted（入账日）、start / end（实际匹配的首末消耗日）和 usd（正金额字符串）。offsite_pending_debits 为待核站外扣款笔数。offsite_unmatched_usd 按 sp、sv、sb 列示当期未匹配的已知消耗，含仅归店金额。缺日报须结合 ad_period_coverage_gaps 判断，不得解读为零。已计日报减实扣只对比成功归期的日报和实际扣款，未匹配消耗另列。旧快照无这些字段，需在有权限且未冻结时重算。

商品广告费用为站内 SEM 加站外 SP、SV、SB。店铺采用账单实扣。GET /reconcile 的 detail 增加 sem_corrected_dates（经核验的倒置发票截止日数组）及 offsite_ad_bill_usd（站外账单有符号金额，兼容旧字段 onsite_ad_bill_usd，不可相加）。旧快照缺少新字段时沿用原值。ad_period_coverage_gaps 指渠道未收齐或待核，ad_ambiguous_usd 单列未能唯一归期的正金额，已发布零花费不会因跨期被误标为缺失。sem_pending_charges 保留不能匹配的扣款。入仓费用只核差，仓储缺权重则待分摊。

## 单期与全部账期重算

- `GET /stores?bill_month=YYYY-MM-01` 为各店返回领星店铺全名和 `periods`。账期选项含展示日期 `label`、列表筛选值 `value` 和重算键 `period_key`。无账期返回空数组。
- `POST /recalc` 省略 `period_key` 或传 null 重算全部账期。单期必须提交对应店铺与账单月下的实际 `period_key`。保留同店同月互斥锁，幂等校验和日志包含账期，返回相应的账期键。单期仍读取整月以确定归属和分摊，仅写目标期对平、店铺费用和重新汇总的商品月报。已结账时跳过。
- 409 `STORE_MONTH_PERIOD_INVALID` 表示账期无效，请刷新。409 `STORE_MONTH_BASE_REQUIRED` 表示其他期缺少有效快照或跨期归属已变，请明确选择全部账期重算。均不自动扩大范围。

## 商品账期筛选与费用去重

- `GET /summary` 省略 `period` 时保持账单月口径。可选账期取自返回的 `periods`，每项含 `value`、`label`。使用原值作为查询参数，如 `period=2026-10-06%2F2026-10-19`。缺起止日期时按账单日标识。店铺与账单月限定候选范围。
- 单期按实际账单键读取上次保存的该期商品结果，按商品筛选后汇总和分页。店铺实扣按该期独立核对。`store_columns` 在单期返回空数组。没有匹配账期时返回空列表。缺分期快照、行数或应付有变化、同店期范围不唯一时返回 `period_pending` 店铺列表，商品与合计留空。禁止代入整月金额。
- 店铺实扣 v2 以有符号净额剔除退货中心弃置费及冲回，`excluded_rc_disposal_usd` 保留核对依据。WFS 入库运输费仍只核差。商品不再分摊退货中心弃置费。对平接口仍含原始金额，不返回内部商品快照。旧版月报保留原值。

前缀 `/api/finance/settlement-profit`。信封、错误格式同其他财务接口；金额一律字符串（4 位小数），前端不做加减。
SP-1 汇总、对平、手动重算；SP-2 店铺级审核、指定商品 / 改按销售额分 / 备注调整；结账在 SP-4。运行手册：`docs/runbooks/finance-settlement-profit-store-month.md`。

| 接口 | 权限 | 说明 |
|---|---|---|
| `GET /summary?bill_month=YYYY-MM-01&period&store_id&q&page&page_size` | `page:finance:settlement-profit:view` | 店铺 × ItemID × 账单月（没有 ItemID 的订单行按 MSKU 一行，flags 带 `unmatched_item`）。`store_id` 逗号分隔多选；`q` 精确匹配 ItemID / MSKU / SKU；`page_size ≤ 2000，默认 100。列表在服务端全局排序，只读取当前页。支持 gzip 的客户端接收压缩后的大响应，禁止缓存财务响应`。返回 `items`、`total`、`store_columns`（WFS 费用返还、`mcf` 多渠道配送费（无订单号）、其他 WFS 服务费（未分到商品）、待指定。客户订单号和采购订单号均为空时，多渠道配送费按店铺和账期单列一次，带任一单号的费用只计入订单行）、`totals`（当前筛选范围合计，后端算）、`months`（有商品行或有效店铺单列项的账单月，去重后按月倒序。仅供留痕的 `not_in_bill` 项不计入单列和月份）。每行带 `cost_incomplete_lines`、`data_gaps`（`ad_sp` / `ad_sv` 待数据、`ad_sb_no_source`、`disposal_value`、`packing_fee`、`pending_layer2`、`sem_outside_periods`、`non_usd_bill_rows`）、`fx_status`（final / missing / mixed）、`profit_margin` |
| `GET /reconcile?bill_month=YYYY-MM-01&store_id` | 同上 | 每店每期对平：账单明细总额 = 订单行 + 按 ItemID 分摊的店铺级费用 + 店铺合计单列（返还、WFS 服务费（结算单口径）、没有订单号的多渠道配送费）+ 待指定（来自账单）；`diff_usd`、`status`（ok / reconcile_failed / unassigned_pending）；有非美元账单行的期一律 `reconcile_failed`，`detail.non_usd_rows` 写行数（保留在对平接口）；另列 `wfs_detail_vs_bill_usd`、`inbound_vs_bill_usd`、`ad_vs_bill_usd`、`company_income_usd`，以及 `walmart_payable_usd`（沃尔玛实际打款额，只并排显示、不进对平） |
| `GET /stores?bill_month=YYYY-MM-01` | 同上 | 重算弹窗的店铺选项：店铺维表里全部有效的沃尔玛店（加上这个月有账单期、维表里没有的店，名字为空），和这个月算没算过无关。每家 `store_id`、`store_name`、`has_periods`（这个账单月在回款账期表里有没有期；没有也能选，重算返回 `no_period`） |
| `POST /recalc` `{store_id, bill_month}`，头 `Idempotency-Key` | `action:finance:settlement-profit:recalc` | 手动重算单店单期或全部账期（同步）。409 `STORE_MONTH_RECALC_BUSY`（正在算 / 被修改）、503 `STORE_MONTH_RECALC_TIMEOUT`（单条查询超过 60 秒）、422（账单月不是 1 号等）。返回 `status`（calculated / unchanged / no_period / skipped_closed）、写了几行、对平摘要、警告、耗时、`replayed`。**同一个 `Idempotency-Key` = 同一次重算**：同一人、同一店铺、同一月、同一账期范围再来，按第一次的结果原样返回（`replayed: true`，不重算、不再记日志）；同一个键用于别的店 / 月或别人 → 409 `IDEMPOTENCY_KEY_CONFLICT`。要再算一次请换新键（页面每次点「确认重算」都生成新键） |

广告归店 v1（ADS-STORE-1222）：GET /reconcile 的 detail.ad_store_only_usd 为可选渠道至 USD 金额字符串的映射，仅当有唯一账期的店铺级费用时出现。这部分已计入 detail.ad_spend_by_type 与 ad_vs_bill_usd 一次，不进入商品或增加账单扣款。跨期候选仍列入 detail.ad_ambiguous_usd。旧快照可无此字段。[核查指引](../runbooks/ads-store-1222.md)。

口径（方案 v0.8）：
- 账单月包含的期 = 有明细的账单期，账单日按分界日（设置项，默认 5 号）归月。
- 结算利润（美元）= 订单行各列 + 分摊到商品的店铺级费用 + 其他 WFS 服务费 + 弃置操作费 + 站外推广费（有符号） − 广告 − SEM − 货本美元 − 样品费美元；
  人民币按各期账单日所在月的汇率折后相加，缺汇率为空。
- 店铺级账单行的去向见 `backend/app/modules/settlement_profit/store_month/bill_types.py`；没见过的类型进待指定并告警。
- 评价加速器：取快照日落在本月各账单期内的每周快照（近 7 天新增），同一商品同一周只认最新一份；
  权重 = Σ（每份快照的新增评论数 × 这份快照日售价的系数），售价 = 快照日当天（UTC）结束前最近一次监控的 sale_price，空则 strike_price；
  某份有新增的快照取不到售价 → 整笔待指定；全 0 按报名商品当月销售额分。
- 非美元账单行：不换算、拦下——不进商品行、店铺级、对平合计；这个月每行记 `data_gaps` `non_usd_bill_rows`（挡结账），这期对平不能算平。

## SP-2：店铺级审核与调整

| 接口 | 权限 | 说明 |
|---|---|---|
| `GET /store-items?bill_month&store_id&kind&review_status&assign_status&page&page_size` | `page:finance:settlement-profit:view` | 店铺级项目（9 种）：金额、分摊方式与结果、指定状态（assigned / pending / not_applicable）、审核状态（pending / auto / first_passed / final_passed / rejected）、`needs_review`、原因、版本、最近一次审核动作、生效中的调整编号。`page_size ≤ 200` |
| `POST /store-items/review` `{items: [{id, expected_version}], stage, decision, comment, confirm_token}`，头 `Idempotency-Key` | 初审 `review1`、终审 `review2` | 批量初审 / 终审 / 退回 / 撤销，每行单独成败。`items` 1～500 行、每行带列表里看到的 `version`（≥ 1），同一行出现两次 422 `VALIDATION_ERROR`；拿到行锁后先比版本，不一致这一行失败 `STALE_VERSION`（「数据已变化，请刷新后再审」，返回当前状态和版本，其他行照常；重算改了金额、别人审过都会让版本 +1）。只有要审的种类能审（评价加速器、WFS 费用返还、ITS调拨费、没有订单号的多渠道配送费），别的 409 `NOT_REVIEWABLE`；终审前须初审（`STAGE_ORDER`）；系统超管可依次初审、终审，其他用户实行双人审核。同一行的终审道动作（终审通过、终审退回）不能由这一行当前的初审人做（`SAME_REVIEWER`），撤销不受限、退回必填原因（422）、撤销先撤终审再撤初审；≥ 20 行要 `confirm_token`（`CONFIRM_REQUIRED`）；已结账月 `MONTH_CLOSED`。同一人同一个键同一批同一动作 → 原样返回第一次的结果；同一个键换内容（包括换了某行的版本）→ 409 `IDEMPOTENCY_KEY_REUSED`（请求摘要含板块标记、涉及的店铺月和每行的版本，订单审核用过的键会被拒） |
| `GET /adjustments?bill_month&store_id` | 页面权限 | 调整记录（含已撤销 / 已驳回）：指定商品、改按销售额分（`action = sales_weight`）、备注；状态、审核状态、版本、撤销人和原因 |
| `POST /adjustments` `{store_item_id, kind, target_item_id, action, note, reason, expected_version}`，头 `Idempotency-Key` | `action:finance:settlement-profit:adjust` | `kind = assign_item`：只能对分不出、待指定的仓储费 / ITS调拨费 / 评价加速器指定 ItemID（别的 422 `NOT_ASSIGNABLE`；没见过的账单类型先补对照表），目标必须是本店本月已有的商品（422 `TARGET_ITEM_UNKNOWN`）。`kind = note` + `action = sales_weight`：只能用于缺售价的评价加速器待指定，计算只认这个字段、不看备注正文；普通备注 `kind = note` 不带 action，只记录。同一笔只能有一条生效中的指定 / 改按销售额分（409 `ADJUSTMENT_EXISTS`；数据库部分唯一索引兜底，并发撞索引同样返回这个码）；版本不对 409 `STALE_VERSION`。写完在同一事务里重算这家店这个月（拿同一把锁，拿不到 409 `STORE_MONTH_RECALC_BUSY`，超时 503），返回调整、店铺级项目新版本、重算状态。同一人同一个键同内容 → 回放 |
| `POST /adjustments/{id}/revoke` `{reason, expected_version}`，头 `Idempotency-Key` | `adjust` | 撤销调整（原因必填、乐观锁），同步重算，这笔回到待指定 / 原分法。**这个接口的 `Idempotency-Key` 只做必填校验、不入库**：同一人同一原因再撤一次按回放；换原因或别人再撤 → 409 `ALREADY_REVOKED` |
| `POST /adjustments/review` | 初审 `review1`、终审 `review2` | 调整记录批量审核，规则同店铺级项目；另：**驳回 = 立即失效**（status = revoked、review_status = rejected、记驳回人和意见），同一事务里重算；初审时、终审后都能驳回，除系统超管外，终审道驳回同样不能由初审人做（`SAME_REVIEWER`，不拿锁、不重算）；已撤销 / 已驳回的再审 409 `ALREADY_REVOKED`。调整的版本在它对应那一笔的金额被重算改变时也 +1。失效后可以对同一笔再建新调整 |

口径（SP-2，CALC_VERSION 2026-12-15.1）：
- 要人审：评价加速器、WFS 费用返还、ITS调拨费、没有订单号落到店铺级的多渠道配送费；不审（auto）：仓储费、其他 WFS 服务费、两种待指定。
- 没有订单号的多渠道配送费单独一项店铺级项目（店铺合计单列、计入对平），带订单号的跟订单行走。
- 调整立刻进计算（只认生效中的），调整记录本身走初审 / 终审；结账（SP-4）要求生效中的调整都终审通过。
- **什么时候已审项目会回到待审**：只看「审核依据」——`amount_usd`、`transaction_type`、`allocation_method`、`allocation`（分到哪些商品、各多少，数字按值比较）、`assign_status`、是否要审。这些都没变就保留原审核结果；变了才回到 `pending` 并标 `changed_after_review`。老行没存指纹时，用库里这一行原有的值现算旧指纹再比（金额变了照样回到待审）；每次审核动作也把当时的指纹记下。计算版本（CALC_VERSION）变、备注 / 原因、汇率与人民币金额、期 不算审核依据。依据存在 `review_hash`（老行为空：下次重算补上，不改审核状态）。
- `version` 只在页面上看得到的值变了时 +1；仅计算版本变、值都一样 → 不加（开着的页面不会无故提示「数据已变化」）。
- 审核和重算互斥：审核先拿这家店这个月的重算锁（不等待），拿不到的那些行失败 `STORE_MONTH_RECALC_BUSY`「这家店这个月正在重算，稍后再试」，其他月的行照常；重算读店铺级项目和生效中调整都带行锁、按 id 排序，审核也按 id 排序锁行。
- 「改按销售额分」确认后，这一笔仍是同一行（`unassigned_bill`，同一个 line_key）：分出来了 `assign_status = assigned`、`allocation_method = review_sales_confirmed`；按销售额也分不出（报名商品当月都没销售额）仍待指定、调整照样生效，notes 带 `sales_weight_no_sales`。
- **财务指定过的以人工为准（FU-13）**：指定商品或「改按销售额分」生效后，后来数据到齐（仓储费报表到了、调拨明细 / 销售件数有了、评价加速器售价补上了）、系统自己能分了，仍按财务的指定算，行身份（line_key）不变、调整不失效，只在 reasons 加 `auto_available`（页面「说明」显示「数据已到齐，可改为自动分摊」）。`auto_available` 不是审核依据，不会把已审项目打回。财务要改自动分摊就撤销这条调整：当场重算，改按系统规则分，撤销原因是财务写的，不是 `source_removed`。
- **调整只在它挂的那一行的账单来源真的没了时才自动作废**；行还在、只是分摊方式变了，不作废。
- 项目不在账单里了（源数据整笔没了，或整月没有账期）：审过的行保留，原因加 `not_in_bill`、`version` +1，不再算进店铺合计单列、不能再调整；没审过的直接删。两种情况挂在上面的生效中调整都失效（`revoked`，`revoke_reason = source_removed`，`revoked_by = system:recalc`，`version` +1）。

## 店铺实扣汇总 walmart_paid_v1

GET /api/finance/settlement-profit/summary 沿用原查看权限和店铺筛选。新增可空对象 `store_profit`，金额字段为四位小数字符串，范围是所选店铺整月，商品搜索及分页不影响。原 `totals` 仍为商品筛选小计。

| 字段 | 含义 |
| --- | --- |
| profit_usd / profit_cny | 经营净额加上已入账的有符号站外推广费，再扣除订单成本和样品费。付款摘要、预留金扣留和返还、公司专属收支、头程已含入仓费及退货中心弃置费不计利润。人民币先按每期汇率换算净收支，再减人民币成本和人民币样品费，全月汇总后取舍 |
| ads_charged_usd | 账单广告净扣款，扣款为正，含 SEM |
| ads_difference_usd | 已计日报减实扣，仅核差，日报缺失时只代表已计部分 |
| pending_bill_usd | 已含在店铺利润内的待分配账单净额，沿用账单正负号 |
| period_count | 汇总期数，整数 |

应付校验只在同一店铺和账期使用完整账户明细中的预留金变动。原账单金额（不含资金流水）加预留金返还、减扣留，与沃尔玛应付精确对比。有凭证时内部快照记录有符号 reserve_delta_usd。凭证冲突、预留金明细不全或差额未解释时仍返回 payable。

任何一期不满足条件，整组返回 null。根字段 `store_profit_pending` 成功时为 null，否则为 no_periods（无期）、periods（期集合、行数或应付变化）、snapshot（旧快照）、bill_lines（明细不齐）、payable（应付缺失或不等）、reconcile（对平、币种或未知类型）、orders（订单组数不符）、cost（缺成本）、fx（缺汇率）。原有对平结果 detail.store_profit 保存版本和分期计算依据。错误码、权限、重算及冻结规则不变。

## WFS 审批与有效金额

店月汇总和重算沿用原权限与店铺范围。仅在账单日命中已批准的 WFS 规则且 profit_enabled 为真时检查开放账期。已覆盖且无费用的账期免审，有费用时须有当前版本的有效初审或终审。重算使用有效金额，将 wfs_snapshot 记入账期详情。无配置、范围外或已锁定月份沿用原口径。

重算或联动重算不满足准入时返回 HTTP 409，错误码 WFS_APPROVAL_REQUIRED。查询时若审批失效或已存快照过期，返回 store_profit_pending=wfs_review_pending，period_pending 列出待处理账期，明细和合计留空。处理后重新计算。只读查询不会发起审批。正式月结写入方后续需在事务内调用 approved_periods(closing=True) 并核对发布快照。

## 结算利润只读展示

前端复用 stores、summary 和 reconcile。订单进度取 GET /api/finance/order-review/periods，WFS 取 GET /api/finance/wfs-fees/periods/reconciliation，后者 month 用 YYYY-MM。订单、WFS 分别需要对应页面查看权限。广告核对按 ADS、SEM 账单查看权限分开展示，取现有 reconcile.detail，沿用原接口权限边界。核对栏无写操作。展示小计、差额和占比不回写，不参与结算或审核。

## 结算利润字段展示（只读）

GET summary 的 split_fees、income_view、platform_view、hide_zero 均为可选布尔值，默认关闭。platform_view 启用收入和分类展示，income_view 启用分类展示。沿用原权限与店铺范围。列表请求不写快照、不重算、不改月结锁、审批或审计。原核算模块与重算入口保持不变。

- 月视图读取原商品月表，单期读取 period_items_v1。settlement_profit_usd、settlement_profit_cny、cost_total_usd、cost_total_cny、fx_rate、fx_status 原样保留。美元利润合计保持原查询的空值语义。store_profit、store_columns 及未分配金额原样返回。无原商品行的参考费用不新增商品，unlisted 提示待核实。
- 在当前请求内核对订单、账单及 WFS 明细，先按订单、再按账期商品对平原金额。冻结、资料不全或对不上时保留原列，新增明细返回 null，标为待核实。fee_parts 按列给出带符号的四位小数金额。tax_withheld_usd 分买家支付税费和平台扣税。佣金退款归退款。移除和退货处理费从其他 WFS 中拆出。隐藏全零行在分页之前处理，实际相抵的不同分项仍可查看。
- sales_revenue_usd 仅展示销售额、促销折扣、买家运费、补贴及其他收入的已核实合计。运费补贴缺来源。公司分摊暂为零，net_profit_usd 和 net_profit_cny 分别取原利润。profit_margin 和 net_profit_margin 用原美元利润除以销售收益，零分母或无明细时为空。display_fx_rate 只换算展示项。原核算汇率与账单月汇率可能不同。
- other_platform_fees_usd 和对应 fee_parts 包含领星 customPromotionFee 和独立打包费。仅前者按原始正负号计入利润。缺资料返回 null 或通过 platform_fee_issues 提示，弃置货本待核实。打包费、弃置货本展示项不进入利润。销售奖励及无订单推广费用按整店当月商品销售额分配，打包费按发货数量分配，末款承接尾差。选择单期不改变整月权重。
- fee_parts.settlement_profit_usd 和 fee_parts.settlement_profit_cny 仅在原收支、站外推广费、样品费、广告和货本的分项合计能对平该币种原利润时提供，使用各自币种，无需二次换算。样品费、广告与货本按影响利润的符号展示。占比以分项绝对值之和为分母。

## 结算利润展示分页

GET /api/finance/settlement-profit/summary 保留查看权限和原筛选。省略 currency 时沿用原行为。新版查询携带 platform_view=true 和 currency=USD 或 CNY，沿用 page、page_size。sort_key 与 sort_order 必须同时提供或都省略，方向 ascend 或 descend。支持 store、item、sku、quantity、sales、revenue、income、refund、promotion、subsidy、commission、wfs_fee、return_fee、tax、mcf、storage、transfer、review、other_wfs、disposal、offsite、sem、platform、cost_usd、company、net、net_margin、profit_usd、margin。数字按所选展示币种比较，空值最后，同值保留原序。文本按大小写折叠和数字分段比较。

- stats.item_count / sku_count 为筛选范围内非空唯一数。missing 记录各列缺失情况，offsite 非零表示合计不可用。stats.values 为折算合计，行 display.values 为折算展示值，键沿用源字段名，币种由请求指定。原金额和 totals 含义不变。
- display.components 返回展示分项的 amount 与 percent，缺失或不适用时为 null。display.fields 列出可展开字段。列表省略 fee_parts 内容。点击后用相同查询加 detail=该行 display.version 取单行明细。版本包括店铺、商品、账单月、重算信息及实际分项，仅读取本次授权结果内唯一匹配的商品。detail 不是授权凭证。
- 非法展示参数返回 422 INVALID_PROFIT_VIEW 或参数校验错误。版本失效、目标消失或不唯一返回 409 PROFIT_ROW_CHANGED。无新写入，不改变审核或月结状态。旧客户端仍可读取原始明细。

### 历史账期证据

重算只读回查旧账期完整且同店同币的官方归档，不覆盖账单应付。历史未分类广告仅在账户唯一、三类回执完整、原件与非零事实逐笔一致且无正式覆盖时按店计入。沿用原权限和审批。

## 样品费（迁移 0168）

个人列模板和导出均接受 sample。按所选币种输出已分摊金额，待分摊时 Excel 单元格留空。

沿用 /api/finance/settlement-profit 和标准响应。查询需要 page:finance:settlement-profit:view、primary 来源和 finance_store 店铺范围。写入还需要 action:finance:settlement-profit:adjust 与 action:finance:settlement-profit:recalc。使用现有登录身份，不能指定操作人。

|方法和相对路径|参数|用途|
|---|---|---|
|GET /sample-fees|查询 store_id、bill_month（当月第一日）|最新状态、分摊总额、锁定标志、按版本倒序的操作记录|
|POST /sample-fees|同上两项放 JSON，另有 version、amount、currency_code、可选 reason|录入或替换整月金额，版本从 0 开始，币种 CNY 或 USD，非负且最多四位小数|
|POST /sample-fees/{entry_id}/revoke|JSON 传 store_id、bill_month、version、非空 reason|仅撤销当前有效 UUID，新增撤销版本|

写入传 Idempotency-Key。相同操作者和参数重复请求返回当前账本，replayed 为真。新请求必须传最新版本号（包括撤销版本）。无权 403，版本过期、重算中、锁账、WFS 门禁或幂等冲突 409，无账期或参数不合法 422，重算超时 503。失败不提交费用。返回 history、locked、allocated_usd、allocated_cny、status（empty、allocated、pending_sales、pending_fx、pending_recalc、revoked）。金额按原精度返回，页面显示两位。

有生效记录的店铺需整月重算。汇总行和合计 sample_fee_usd、sample_fee_cny 为带符号金额。按整月商品正销售额分摊后按商品各期正销售额拆分，最大余数法处理尾差。使用账单月 USD 资金汇率，原币与换算币分别分配。期间快照 sample_fee_v1 保存版本、月汇率及分摊小计。缺汇率或无正销售额时保留录入，商品标记 sample_fee_pending，店铺利润不可定稿。已分摊费用在各自利润视图扣减一次，账单核对不变。未录入或已撤销不扣费。


## 商品列表导出和个人模板

以下路径相对于 /api/finance/settlement-profit，均要求 page:finance:settlement-profit:view。

- POST /export 另需 action:finance:settlement-profit:export、primary 来源与财务店铺范围。未选店时限授权店铺，显式越权返回 403。成功返回私有、禁止缓存的 XLSX 附件。JSON 请求示例如下。

```json
{"bill_month":"2026-11-01","currency":"USD","columns":["store","item","sku","sales","profit_usd","margin"],"hide_zero":true,"sort_key":"sales","sort_order":"descend"}
```

可选 store_id（多个数字用逗号分隔）、period（列表原值）、q（精确匹配）、hide_zero（默认 true）、成对的 sort_key 和 sort_order。币种 USD 或 CNY。列键沿用列表排序键，前三列固定，其余不可重复。禁止 page 和 page_size。读取正式商品列表所有页，保留现有财务口径。错误使用统一响应，409 PROFIT_EXPORT_PENDING 表示明细待核，422 PROFIT_EXPORT_EMPTY 或 PROFIT_EXPORT_LIMIT 表示无结果或超过 50000 行。

- GET /table-views 返回 data.applied 和 data.templates。PUT 请求 {"keys":["store","item","sku","sales"]} 应用列，附加 name 则另存个人模板，同名返回 409。DELETE 请求 {"name":"我的模板"} 只删除本人模板。写入后返回最新配置。权限主体和页面由服务端决定。

## 站外推广费 offsite_v1

- 复用结算利润查询、明细和导出权限。无论是否显示列，推广费在重算阶段已计入商品利润、店铺利润和单期快照，不改变沃尔玛应付对账。明细请求返回 offsite_details，含 order、msku、day、usd、captured。无订单分摊行仅给出本商品的分摊结果。列表分页不展开来源。缺快照返回 legacy，明细缺失返回 promotion。
- POST /api/integrations/sync-configs/{config_id}/backfill 对 wfsProfitOrder V2 要求 offsite_store（单个店铺代码或 ID），revisit 默认 false。window_start、window_end 按 UTC 日期含首尾，选取完整连续已出账期间，最长 62 天。沿用既有 reason、idempotency_key、执行权限、账号和财务店铺范围。返回原 202 队列结构。其他接口不得使用上述定向参数。
- 入队、执行、完成时复核范围。403 DATA_SCOPE_DENIED，422 OFFSITE_SCOPE_REQUIRED、OFFSITE_WINDOW_INVALID 或 OFFSITE_FULL_PERIOD_REQUIRED，409 OFFSITE_MONTH_LOCKED 或 OFFSITE_SCOPE_CHANGED。重算来源残缺可能返回 409 OFFSITE_SOURCE_INCOMPLETE，保留上次入账。
- 原任务配置已有定时时，每次调度至多增加一个到期回查。回查以同配置、店铺和日期段最近一次成功选择为准，最少间隔 24 小时。重查仍需原操作人授权有效。已关账不执行，任务不产生 WFS 配送事实或异常案件。
