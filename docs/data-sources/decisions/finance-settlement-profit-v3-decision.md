# 数据源决策：财务 · 结算利润 V3

## 2026-12-24 预留金只用于回款核验

负责人确认。继续使用 primary 同店、同一 report_key 的 mart_walmart_bill_periods.walmart_account_rows、walmart_account_rows_complete、currency_code 与 walmart_total_payable。只认 Reserve 扣留及 Release Reserve 返还的指定描述和方向。领星有效经营明细加平台有符号预留金净变动核对应付。重复或不完整凭证不得抵平差额。付款摘要不算收入。仅在重算时使用，不写回来源，不改已结账期。

## 2026-12-23 结算利润口径更新

本节替代下文有关退货中心弃置费计入利润的旧口径。按负责人要求，账单层 WFS RC_InventoryDisposalFee、WFS Returned Item Disposal Fee（别名见 wfs_fees.service.LX_FEE_NAMES）及 WFS 服务费明细对应父子行只核账，排除正负金额。普通 InventoryDisposalOrder 继续计入。入库运输费不重复计入。

复用整月计算的每店每期商品累加结果，写入对平记录内部 detail.period_items_v1。账期取回款账期表的起止日及账单日，列表服务核对店铺、账单键、日期、行数与应付后再读取。无外部拉取，无新表，沿用既有月结锁和重算权限。单期重算从同店同月账期表校验目标键，其他账期取已保存的 period_items_v1 和 period_rollup_v1（汇率、商品属性计数、广告覆盖及归期日期），只更新目标期和月报。中文店铺全名来自领星店铺维表。


- 对应 PRP：`PRPs/finance-settlement-profit-v3.md`（Rev 8；审核 AI 2026-11-24 复核通过的是 Rev 7，Rev 8 只同步授权口径，以 #365 复审为准）
- 决策状态：READY_FOR_PRP（业务负责人 2026-11-09 ~ 11-24 拍板，无未决项）
- 内容：PRP §0（业务口径）、§8（计算规则）、§15（已拍板事项）原文；以 PRP 为准，两处如有出入先改 PRP 再同步本文
- 取代：`finance-settlement-profit-v2-decision.md`（v2 不入库）
- 敏感领域：财务 / 利润 / 成本 / 结算 / 库存 / 广告；默认值、人名、标签名只在生产库配置，本文不出现

## 0. 业务口径（业务负责人 2026-11-09 ~ 11-24 拍板）

### 0.1 两块看板、两种周期
| 看板 | 周期 | 粒度 | 审核什么 |
|---|---|---|---|
| 订单审核 | 期（= 回款对账的期，一期一个账单日） | 订单行（订单号 × 订单行 × GTIN） | 产品成本三项：采购价、头程、尾程（§8.3、§8.4） |
| 结算利润 | 店铺 × 月（账单月，§8.2） | 店铺 × ItemID（三个视图：店铺汇总 / 店铺×ItemID / 负责人汇总） | 评价加速器、WFS 减免（费用返还）、调拨费、多渠道配送费（§8.6、§8.7） |

- 订单审核是核心，结算利润是汇总展示 + 店铺级项目审核。订单审核的成本结论自动带到结算利润的「货本」列。
- 结账在「店铺 × 月」上做（§8.11）。
- 只显示已出账单的期（未进沃尔玛账单的交易不出现）；从 2026-10-01 起显示。

### 0.2 收入
销售收入、退款（Product Price 部分）、促销折扣 / 冲回按结算单订单行落到订单 × 商品。退款行单独标「退款」；促销折扣 / 冲回从「收入抵减」里拆出来单列。广告补贴（赠送额度）、杂项发票（Misc Invoices）= 公司层收入（其他业务收入），不进结算利润。

### 0.3 费用分类：在哪审、从哪来（唯一来源表 + 取数条件）、怎么展示
| 费用 | 唯一来源表 / 取数条件 | 订单审核 | 结算利润 | 备注 |
|---|---|---|---|---|
| 佣金、退货处理费（**非 WFS** 的退货处理费）、税费代收代缴 | `ods_lingxing_walmart_bill_lines` 订单行，按 transaction_description 分类（不以 WFS 开头） | 展示 | 按订单行汇总 | 不审；WFS 的退货处理费只进「其他 WFS 服务费」 |
| WFS 配送费（WFS 订单尾程） | `ods_lingxing_walmart_bill_lines` 订单行 `WFS Fulfillment fee` | 「尾程」列**只展示**，**不计入货本合计** | 独立列「WFS 配送费」，只扣一次 | 费用本身在 WFS 板块审核 |
| 尾程（非 WFS 自发货订单） | `ods_lingxing_fin_wms_outbound_orders`（销售出库单）物流费用，按平台订单号 | **审**（§8.4） | 计入货本 | 领星没有 → 待审、财务录 |
| 采购价、头程 | `ods_lingxing_fin_shipping_detail_items`（SP 发货单明细），经 `ods_lingxing_wfs_cost_valuation_flow.costSource` 定位发货单 | **审**（§8.3、§8.4） | 计入货本 | WFS 承运货件头程口径见 §8.4 |
| WFS 仓储费 | 金额：`ods_lingxing_walmart_bill_lines` 店铺级行 `WFS StorageFee`；商品占比：`fact_walmart_wfs_fee_lines` fee_source = storage（仓储费报表 CSV 人工导入）同店同期 | 不出现 | 按报表商品占比分到 ItemID | 报表缺当期用最近一期并标注 |
| WFS 入库运输费 | `ods_lingxing_walmart_bill_lines` 行 `WFS InboundTransportationFee`；报告：`fact_walmart_wfs_fee_lines` fee_source = inbound | 不出现 | **不进产品成本、不出现在结算利润** | 只做 WFS 板块现金核对；WFS 承运货件的费用已由财务录在发货单头程里 |
| 调拨费 `WFS InventoryTransferFee` | `ods_lingxing_walmart_bill_lines` 店铺级行；件数来源：`fact_walmart_wfs_fee_lines` fee_source = settlement、fee_type = InventoryTransferFee 的 GTIN + quantity（同店同期）；报表缺则按该店当期各 ItemID 销售件数并标注 | 不出现 | **审**，按件数分到 ItemID | |
| 多渠道配送费 `WFS MultiChannelFulfillmentFee` | `ods_lingxing_walmart_bill_lines` 行（带订单号 / PO / GTIN） | MCF 行作为订单行进入订单审核，货本按 §8.3 同一规则（经 costSource 定位发货单），**审**成本 | 费用在结算利润**审**；费用与货本都记到发货的那家店 | 不跨店关联 |
| WFS 费用返还 `WFS DiscountAdjustment` | `ods_lingxing_walmart_bill_lines` 店铺级行 | 不出现 | **审**；店铺合计单独一行，**不分摊到产品、不预估** | 结算利润**不读** #342 WFS 板块对返还的分摊结果；WFS 板块现有「按配送费 / 仓储费占比分摊返还」只用于 WFS 板块自己的核对展示，保留不删，两边口径互不影响 |
| 评价加速器 | `ods_lingxing_walmart_bill_lines` 店铺级行（评价加速器费）+ `ods_walmart_review_accelerator_snapshots` 权重 | 不出现 | **审**；按 §8.6 权重分到 ItemID | |
| 其他 WFS 服务费（预处理、移除、WFS 退货处理等） | `fact_walmart_wfs_fee_lines` fee_source = settlement 原始行，**排除** DiscountAdjustment、StorageFee、InboundTransportationFee、InventoryTransferFee、MultiChannelFulfillmentFee 及弃置类（InventoryDisposalOrder、RC_InventoryDisposalFee）；有 GTIN 直接落 ItemID；无 GTIN 的行（不论 attribution 是 company / unallocated / unmatched）**不排除**：都进店铺合计单独一行「其他 WFS 服务费（未分到商品）」，财务都可在店铺级审核区把它转成待指定、指定 ItemID 后进商品 | 不出现 | 展示；未分到商品的单列 | WFS 板块审；PR-0 补入的结算单汇总行（仓储费 / 入库运输费周汇总，attribution = company）只用于 WFS 板块现金核对，不进结算利润（仓储费金额从结算单店铺级行取，入库运输费不计） |
| 弃置损耗 | 仓库板块「库存损耗与索赔」结果表（货值）+ `fact_walmart_wfs_fee_lines` 弃置类费用（操作费） | 不出现 | 列「弃置损耗」= 货值 + 操作费 | 弃置订单费、退货中心弃置费**只**进本列，不再进「其他 WFS 服务费」 |
| 包装费 | PMC 发货单金额 | 不出现 | 读发货单；没有则留空「等发货单」 | 不在这里分摊 |
| 广告 SP / SB / SV | `fact_walmart_ad_item_sp_daily`（来源领星广告接口；PR-2 补 SB / SV 同表或同构表），按 store_id + item_id + 日期 | 按日期分摊到订单行展示、**不审** | 按日报按 ItemID | 按实际日期归期 |
| SEM | 旧系统广告板块导出值（旧系统下线前，人工导入表 `manual_settlement_sem_month`） | 不出现 | 展示 | 广告审核板块等旧系统下线后再做 |
| 公司级费用（管理 + 财务 + 税费） | 日记账分类结果（`finance_cashflow` 模块），按日期 | 不出现 | 按日期分到期，再分到产品（§8.8） | 只在结算利润 |

通用规则（结算单明细 vs WFS 费用表）：`ods_lingxing_walmart_bill_lines` 里 transaction_description 以 `WFS` 开头的交易，**只有**上表明确写「从结算单取」的六类（配送费 `WFS Fulfillment fee`、仓储费 `WFS StorageFee`、调拨费 `WFS InventoryTransferFee`、MCF `WFS MultiChannelFulfillmentFee`、返还 `WFS DiscountAdjustment`、入库运输费 `WFS InboundTransportationFee`）从结算单明细计入；其余 WFS 服务费类交易一律**不从结算单明细计入**，只用 `fact_walmart_wfs_fee_lines`。同一笔 WFS 服务费在结算利润里有且只出现一列（§14 验收）。

### 0.4 库存损耗
归仓库板块「库存损耗与索赔」（原「库存异动」改名；仓库板块已预留「移除 / 弃置」「入库差异」）：产品负责人初审、财务核对。结算利润只读其结果，列「弃置损耗」。枚举字典见 §8.13。

### 0.5 纯利与设置项
纯利 = 结算利润 − 公司级费用分摊。以下 6 项做成财务设置（财务主管可改，改动留日志，生效月粒度）：
1. 评价加速器单价公式参数：现 `5 + 0.25 × 售价`，下限 10、上限 30（美元）。
2. 公司级费用分摊参数：每个负责人固定额、剔除名单（两者默认值只在生产库配置，仓库里不出现数字和人名）；口径固定为「负责人固定额 + 剩余按负责人销售额占比，再按负责商品销售额分到产品」（§8.8）。
3. 固定成本来源优先级：SP 发货单取不到时，先取定价表固定成本 / 先取最近签收成本 / 直接待审（默认：直接待审，§8.4）。
4. 评价加速器快照频率：默认每周一次。
5. 无订单提示月数：默认 1 个月（§8.9）。
6. 账单月归属分界日：默认 5 号（§8.2）。
另有（11-09 第 13 条）「按 Listing 标签指定负责人」规则表：标签名 → 负责人，只存数据库，仓库里不出现标签名和人名。

## 8. 计算规则
### 8.1 触发与幂等
沃尔玛账单同步、发货单 / 出库单同步、广告同步、快照、人工录入 → 重算受影响的 (store_id, period_key) 与其所属 (store_id, bill_month)；已结账月不重算，只写差异。同一输入重算结果逐字段相同（calc_version 递增，内容 hash 不变则不写新版本）。
内容 hash 口径：不计入 `source_flow_id`、`source_run_ids` 以及 id、calc_version、created_at 等每次重算或重新同步都会变的技术字段。来源为领星成本计价 flow 行的，用该 flow 行的 `row_hash` 加本表业务字段（店铺、期、line_key、SKU / MSKU、数量、金额、币种、fx_status、成本来源、分摊结果等）计算；其他来源只用业务字段。字段顺序固定，数值按列精度规范化后再算。

### 8.2 期、账单月、汇率
- 期 = 回款对账的期（账单日）。账单月 = 账单日归月，分界日为设置项（默认 5 号：账单日 ≤ 次月 5 号算上月）。一个账单月 = 该月包含的所有期，页面显示期范围（如 9.19–10.31）。
- 广告按实际日期落到期；弃置按发生日期落到期；公司级费用按日期落到期（§8.8）。
- 汇率只用 `fact_lingxing_fx_rate`，取账单日所在月；货本 ¥→$ 与结算利润 $→¥ 同汇率；没有则 `fx_status=missing`、CNY 留空、不可结账，不做兜底。
- 舍入：计算全程 `Decimal`，不经 float；分摊用最大余数法，保证分配后合计与被分配总额逐分相等；展示层两位小数，四舍五入（ROUND_HALF_UP）。

### 8.3 货本：成本来源规则
1. 订单行按订单号 + GTIN 查 `ods_lingxing_wfs_cost_valuation_flow`（is_current）取 `costSource`、MSKU、数量。一个订单行可能对应多段（例如 2 件来自两张发货单）：每段各自取数，货本按段数量加权合计。
2. 段 `costSource = shipment:SP…` → 查该发货单 `ods_lingxing_fin_shipping_detail_items` 的 MSKU 行：采购价 = `purchasePrice`、出库头程 = `headStockPrice`、头程费用 = `perFirstletCost`（= `perFirstletActual`，已含 `otherCost`，不再加）、税 = `perTax`；单位成本 = `wfsStockPrice`（¥）。
3. 尾程：WFS 订单的尾程 = 结算单 `WFS Fulfillment fee`，在订单审核「尾程」列只展示、**不计入货本合计**（它已在费用列扣过）；非 WFS 自发货订单的尾程 = 销售出库单物流费用，计入货本。
4. **自动通过**（三条同时满足，且每一段都满足，且该行没有任何其他 reason）：
   - 该段 `costSource` 是 shipment；
   - 该发货单明确是非 WFS 物流商：按 `logistics_provider_id` 对照「WFS 承运商清单」（设置项 `wfs_carrier_provider_ids`，初值由部署 AI 按生产库里 logisticsWay 以 `WFS-` 开头的物流商 id 配置；`logisticsWay` 同时存档作展示）。以下任一条成立即算**不满足**：
     - 物流商 id 为空；
     - id 在 WFS 承运商清单里，或 `logisticsWay` 以 `WFS` 开头；
     - 清单还没配置；
   - shippingDetail 里能找到该 MSKU 行，`purchasePrice`、`headStockPrice`、`perFirstletCost`、`perTax` 都存在且 ≥ 0，`purchasePrice`、`perFirstletCost` > 0（`headStockPrice` 可以为 0：领星对非 WFS 物流商的货件把头程全部记在 `perFirstletCost`，Rocky 2026-12-02），四项之和 = `wfsStockPrice`（按列精度比较），币种 CNY。
   任一不满足 → 待审（§8.4）。
5. 退款行的货本：同一订单行在后续期出现退款（Product Price 冲回且退货入库）时，按退回件数 × 该订单行原货本单价冲回货本（负数），记在退款所在期；只退款不退货（件数不回仓）不冲货本。退款行不重新走成本来源判定，沿用原行的来源与审核结论。

### 8.4 待审规则与成本录入
待审原因（reason，一行可多个）：
| reason | 情形 | 财务要做 |
|---|---|---|
| `wfs_carrier_shipment` | 发货单物流商 = WFS（WFS-FedEx 等） | 确认头程（见下「WFS 承运货件头程口径」） |
| `self_fulfilled` | 非 WFS 自发货订单 | 采购价、头程、尾程（尾程预填销售出库单物流费用） |
| `fixed_value` | `costSource` = 固定值 | 采购价、头程 |
| `last_received` | `costSource` = 最近签收成本 | 采购价、头程 |
| `cost_missing` | `costSource` 空 / 匹配不到 flow 行 | 采购价、头程 |
| `shipment_detail_invalid` | `costSource` 是 shipment 但 shippingDetail 找不到该 MSKU、四项有缺 / 为 0 / 之和 ≠ `wfsStockPrice`、币种非 CNY、`logisticsWay` 为空 | 采购价、头程（预填能取到的值） |
| `owner_missing` | 商品无负责人（先按标签规则补，仍无则待审） | 指定负责人 |
| `cancelled_refund` | 同期卖出又取消退款、净件数 0、未发货的自发货订单 | 确认无成本，通过 |
| `price_missing` | 评价加速器分摊时查不到售价（§8.6，店铺级项目的 reason，不在订单行） | 指定 ItemID 或确认按销售额分 |
共 9 个 reason（订单行 8 个 + 店铺级 1 个）。
- **WFS 承运货件头程口径（统一 §0.3、§15 第 8 条）**：以领星发货单上的头程为准（财务在领星维护）。系统把 shippingDetail 的四项预填到待审行，财务点「确认」即生成 `entry_kind = confirm` 的录入记录，订单通过；领星值不对时财务可「修正」（`entry_kind = override`，原因必填），系统提示同时去领星改；领星补完 / 改完后重新同步会自动带出新值，但已确认 / 修正的行不自动改（写差异提示，财务可撤销后重确认）。
- 录入范围 = MSKU × 发货单（WFS），或 MSKU × 成本计价流水业务单号（WFS 无源单段），或 MSKU × 平台订单号（自发货订单、流水没覆盖的差额段；#373 P1 定：自发货一单可能拆多张出库单，按订单号一个范围，前端一行只选一个范围），一次录入覆盖该范围内所有订单行（含跨期）；自发货尾程按出库单 items 本 MSKU 的 `apportion_freight` 跨张累加，不用整单运费；出库单状态（刘云龙 11-27 终审拍板）：已截单 / 已作废不计，状态确认不了显示「待核实」不自动算，任何一行缺件数整体留空不半算；状态枚举暂按领星页面状态名（计入：已出库、已发货；跳过：已截单、已作废、已取消），**待首次探测拿到真实取值后在此确认、补全**；录入写 `manual_settlement_cost_entries`（修正表），**不回写领星**。
- 录入后进初审 / 终审；撤销回到待审。同一人不可对同单既初审又终审。
- 同一期内卖出又被取消退款、净件数 0、未发货的自发货订单：**待审**（`cancelled_refund`），财务审核后通过，不自动通过（业务负责人 11-24）。

### 8.5 费用归集
按 §0.3 表：订单行费用直接落行；店铺级行（仓储费按报表占比、调拨费按件数、其他 WFS 服务费按 GTIN / 件数）分到 ItemID；对不上商品的金额进「待指定」待办（财务指定 ItemID），pending 期间该店该月不可结账。WFS 返还不分摊（§8.7）。MCF 行按 GTIN 直接记到发货店铺的 ItemID，同时该订单的货本也记到该店。

### 8.6 评价加速器
- 快照每周一次（设置项），通过 §6.4 通道 POST items（scrollId 翻页到空）拉报名清单；快照键 (store_id, snapshot_date, item_id)。接口只给每个 SKU 的状态和累计评论数 `reviewsCollected`，没有费用金额、扣费日期、费用与评论的对应关系——所以只能当分摊权重，不能把每笔费用精确挂到某条评论（2026-10-11 分析结论）。
- Δ(item) = 账单月最后一次快照 reviewsCollected − 上一账单月最后一次快照；负数记 0；无上期视为 0。
- 权重 = Δ × clamp(a + b × 售价, lo, hi)，a / b / lo / hi 为设置项（默认 5 / 0.25 / 10 / 30）；售价取 `std_walmart_monitor_listing_observations` 快照日前最近一次 `sale_price_amount`，空则 `strike_price_amount`。
- 本月结算单评价加速器费按权重分到 ItemID（最大余数法，总额逐分相等）；有 Δ 但查不到售价 → 该店铺级项目标 `price_missing`、整笔待指定，财务指定 ItemID 或确认改按销售额分（保留 v2 口径：不估价、不写兜底）；Δ 全 0 → 按报名商品当月销售额分；仍分不出 → 待指定。在结算利润里审核（店铺级项目）。

### 8.7 WFS 费用返还、调拨费、多渠道配送费
- 返还（`WFS DiscountAdjustment / Retroactive Discount`）：按实际入账记店铺级「WFS 费用返还」，归入账日所在期 / 账单月；不分摊到产品、不预估。探测结论（probe_nss_20261124）：每店每月最多 1 笔整笔入账（入账日在 25 号后 3～11 天，对应 26 日～25 日窗口），没有明细与原因；口头规则「尾程 + 仓储 9 折、有封顶额」只能解释部分店铺头两个月（≈9～10%），封顶后仍有零星返还、另有店铺比例逐月上升，无法作为计算规则。页面上可显示参考值「9 折 × 上一窗口配送费 + 仓储费」供财务对照（不入账）。
- 调拨费（`WFS InventoryTransferFee`）：店铺级行，按件数分到 ItemID，财务在结算利润里审核。
- MCF（`WFS MultiChannelFulfillmentFee`，带订单号 / PO / GTIN）：费用和货本都记到发货的那家店；在结算利润里审核。

### 8.8 公司级费用与纯利
- 公司级费用（管理 + 财务 + 税费，CNY，来自日记账）按日期落到期：某自然月费用 × 该期账期落在该自然月的天数 / 该自然月天数；只在结算利润出现。C（账单月）= 该账单月内各期分到的费用之和；销售额按账单月（该月各期结算销售额之和）计算。
- 分到产品（不分到店铺），口径（业务负责人 11-24 确认沿用 11-03）：C 如上；N = 剔除名单以外、当账单月有商品销售的负责人数；每人固定额 F（设置项，默认值只在生产库配置）；剩余 C − F × N 按各负责人当月销售额占比分（为负照分）；每人所得再按其负责商品当月销售额分到产品（全部店铺一起算）。剔除名单内的人不计 N、不拿固定额、负责商品分摊为 0。N 内负责人销售额为 0 → `OWNER_SALES_ZERO` 阻止结账。
- 标签为「无用链接」等的商品按标签规则记到指定负责人，不进「没有负责人」报警；该负责人在剔除名单内则不分摊公司级费用（规则值只在生产库）。
- 纯利 = 结算利润（CNY）− 公司级费用分摊；汇率缺失不算。

### 8.9 无订单提示
店铺 × ItemID 连续 N 个账单月（设置项，默认 1）无销售订单，且 WFS 有库存（取最近库存快照 > 0）→ 标记并在财务板块提示。这只是给财务做分析用的数据（财务带着 AI 分析），系统不做固定格式的报告：提供标记清单导出（店铺、ItemID、SKU、负责人、最后订单日、WFS 库存、累计仓储费、弃置损耗，同结算利润表的列配置，财务自选列）。

### 8.10 对平
每店每期：结算单总额 = Σ 订单行结算金额 + Σ 按 ItemID 分摊的店铺级费用 + Σ 店铺级审核项目 + Σ 店铺合计单列项（含「WFS 费用返还」「WFS 服务费（结算单口径）」）+ Σ pending 待指定。其他 WFS 服务费（未分到商品）来自 WFS 费用表，只在结算利润里展示和计入利润，不参与对平；与结算单的差异在「WFS 明细 vs 结算单」列体现。|差额| ≤ $0.01 为 ok；否则 RECONCILE_FAILED，可审核、不可结账、生成待办。
结算单每一行落在公式右边**有且只有一项**：
| 结算单行（`ods_lingxing_walmart_bill_lines`） | 落在 |
|---|---|
| 订单行：销售、退款、促销折扣 / 冲回、佣金、非 WFS 退货处理费、税费代收代缴、`WFS Fulfillment fee`、`WFS MultiChannelFulfillmentFee` | 订单行（MCF 记发货店） |
| 店铺级：`WFS StorageFee`、`WFS InventoryTransferFee`、评价加速器费 | 按 ItemID 分摊的店铺级费用（分不出的部分 → 待指定） |
| 店铺级：`WFS DiscountAdjustment` | 店铺合计单列「WFS 费用返还」 |
| 店铺级：其他以 WFS 开头的服务费交易 | 店铺合计单列项「WFS 服务费（结算单口径）」：不进商品、不进利润计算，只为对平按原金额计入；并与 `fact_walmart_wfs_fee_lines` 同店同期合计列差异（差异不算对平失败，列「WFS 明细 vs 结算单」） |
| `WFS InboundTransportationFee`、广告扣款行 | 只列差异（领星头程 vs 结算单；广告日报 vs 结算单），不计入总额 |
| 广告补贴、Misc Invoices | 公司收入，不计入总额，另列 |
| 对不上商品、无法归类的店铺级行 | 待指定（pending） |
广告日报、领星货本、弃置货值、公司级费用不来自结算单，不参与此对平，另有覆盖率检查（§14）。

### 8.11 结账、解锁、日志
- 结账条件（店铺 × 月，业务负责人 11-24 确认）：该月包含的每一期都满足 (a) 订单审核无待审；(b) 回款对账该期终审通过（钱没回来、没对账就不能结）；另：店铺级项目全部终审通过；无 pending 待指定；对平 ok；汇率齐。
- 结账后冻结 FACT / MART（frozen_at / by / calc_version）；源数据变化只写 `fact_settlement_post_close_diffs`，页面提示，**不允许改**。
- 解锁：财务主管 + confirm_token + 原因；解锁后直接改当月、重算、所有改动留日志（before / after）；改完再结账。
- 订单行 `line_key` = 店铺 + reportKey + 订单号 + 订单行号 + GTIN 的稳定业务键；店铺级项目 `line_key` = 店铺 + 账单月 + source_kind + source_ref；对平差额行 `line_key` = 店铺 + 期 + "reconcile_diff"；manual_ 表引用 `line_key`，不引用会重算变化的 UUID。
- 乐观锁：每行 version；请求带 expected_version，不一致返回 STALE_VERSION。撤销已终审的录入 / 调整回到待初审；终审后修改重走初审；同一人不可对同单既初审又终审；已结账月 adjust / review / revoke 返回 `MONTH_CLOSED`；退回回到上一步且原因必填。
- 调整 / 撤销 / 指定商品 → 同步重算该行所属 (store_id, period_key) 的订单 → 商品月 → 纯利（全店当月，因销售额占比变化）→ 对平；返回新 version。
- 解锁后按最新数据全量重算该店该月，审计记录 before / after 合计。

### 8.12 待指定
对不上商品的店铺级金额写待指定（status pending，store_id 必有；本 PRP 不再有「对不上店铺」的情形，库存异动归仓库板块）。每笔在结算利润店铺级审核区显示为待办；财务指定 ItemID（adjustment kind assign_item）后进入该商品。pending 期间该店该月对平状态 UNASSIGNED_PENDING：可审核、不可结账。
待指定分两种来源（`source_kind`）：来自结算单行的参与 §8.10 对平（计入 Σ pending 待指定）；来自 WFS 费用表的（财务把「其他 WFS 服务费（未分到商品）」转成的待指定）**不参与对平**，否则会与「WFS 服务费（结算单口径）」重复，但同样挡住结账（审核 AI 2026-11-24 P3，PR-3 实现并加测试）。

### 8.13 库存损耗枚举字典（仓库板块维护，本 PRP 只读结果）
| 枚举 | 类别 | 结算利润处理 |
|---|---|---|
| LIQ 弃置、ODB 过期弃置 | 真实损耗 | 扣：货值（采购 + 头程）+ 操作费（弃置订单费、退货中心弃置费），按弃置发生期，列「弃置损耗」 |
| RFS 退回卖家、MTR 调拨 | 非损耗 | 不扣 |
| ADJ、CCA 丢失 / 找回，D16 仓内损坏，ADX 收货差错，VTM 仓内找回 | 找沃尔玛索赔 | 不扣（赔付已在 WFS 服务费里） |
| VDG 供应商短少 / 损坏 | 未归类 | 不参与计算；出现即告警 |
| NEGATIVE_INVENTORY 领星负库存调整 | 领星调账 | 不扣，单列告警 |
| 未知枚举 | 未知异动 | 不参与计算，告警 |

## 15. 已拍板事项（业务负责人，日期）
1. 11-09：周期 = 回款对账的期；只放已出账单的期；2026-10-01 起显示；三个视图；订单审核是核心。**11-09 第 4 条（按期结账）、第 5 条（不要月度）自 11-24 起被取代**：结账改为店铺 × 账单月，账单月 = 该月包含的期（§8.2、§8.11）；决策文件 `settlement-profit-period-decisions-20261109.md` 同步加注。
2. 11-09：包装费写进发货单、随订单进成本，结算利润只读。
3. 11-09：公司级费用按账期天数分到期。
4. 11-09 / 11-10：归档无负责人 / 「无用链接」标签商品按标签规则归指定负责人，规则只在数据库。
5. 11-10：仓储费、入库运输费无 API，人工导入 CSV；表字段照旧系统；历史从 2026-05 迁；旧系统 2026-12 底下线。
6. 11-14：Walmart 唯一通道 = 云函数 GET JSON；SSH 通道废除；暂不改云函数。（「暂不改云函数」已被第 15 条取代：只加评价加速器一个 POST。）
7. 11-18：审核对象保持订单维度；退款、促销折扣拆开单列；广告分摊到订单但不在订单审核里审；结算利润按店铺 + ItemID 审核。
8. 11-19 ~ 11-21：成本只取 SP 发货单；自动通过仅限 shipment + 非 WFS 物流商（Rev 3 按审核意见细化为 §8.3 三条件）；WFS 物流商货件的头程以领星发货单为准、财务在领星维护、系统预填财务确认（§8.4 口径）；自发货、固定值、最近签收、空值一律财务录入；固定值也要重录；最近签收按待审；入库运输费不进成本、只现金核对；WFS 物流商零物流费的若干票由财务在领星手工补，系统不管。
9. 11-21：两块看板分工（§0.1、§0.3）；库存板块改名「库存损耗与索赔」归仓库；广告审核板块等旧系统下线；SEM 读旧系统值。
10. 11-22：MCF 费用和货本记到发货店，不跨店；返还需查清；11 月账单不管、只管 10 月（回填已完成，3 月起齐）。
11. 11-23：先做账单同步失败记录小 PR（#357）；PR 3 与回款对账修正另议；审批单自动匹配不做。
12. 11-24：返还无固定规律，按实际入账、店铺合计单独一行、不分摊、不预估；公司级费用分到产品、不分到店；结账后不允许改、解锁后直接改当月留日志；评价加速器快照每周一次可改；无订单提示前提 WFS 有库存、财务板块提示、出分析报告；设置项按 §0.5 六项做。
13. 11-24：成本字段映射确认（§8.3 第 2 条）。
14. 11-24 02:07：公司级费用沿用「负责人固定额 + 剩余按销售额」再分到产品；取消退款净 0 的自发货订单待审（财务审核）；无订单标记只是给财务分析用的数据，不做固定报告；结账必须回款对账该期终审通过；交易类型全部翻译成中文（显示中文 + 英文原名）。

15. 11-24 09:08 ~ 09:19：评价加速器清单接口是 POST，现通道拉不到；**业务负责人书面授权**改云函数放开该 POST（只读）。09:24：广告日报数据来源是领星广告接口（旧系统在拉）。**13:46 ~ 14:00 取代本条「只加一个 POST」口径**：业务负责人书面授权探测通过的沃尔玛接口全部开放（只读 GET / 只读 POST / 按需报表 ZIP / WFS 与 SEM 写），清单见 #358 PR 说明，实施为 #358；未探测通过的 90 个能力不开。第 6 条「暂不改云函数」同被取代。
