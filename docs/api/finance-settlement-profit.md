# 接口：结算利润（店铺 × 月）

前缀 `/api/finance/settlement-profit`。信封、错误格式同其他财务接口；金额一律字符串（4 位小数），前端不做加减。
SP-1 只读 + 手动重算；审核、调整、结账在 SP-2 / SP-4。运行手册：`docs/runbooks/finance-settlement-profit-store-month.md`。

| 接口 | 权限 | 说明 |
|---|---|---|
| `GET /summary?bill_month=YYYY-MM-01&store_id&q&page&page_size` | `page:finance:settlement-profit:view` | 店铺 × ItemID × 账单月（没有 ItemID 的订单行按 MSKU 一行，flags 带 `unmatched_item`）。`store_id` 逗号分隔多选；`q` 精确匹配 ItemID / MSKU / SKU；`page_size ≤ 500`。返回 `items`、`total`、`store_columns`（WFS 费用返还、其他 WFS 服务费（未分到商品）、待指定）、`totals`（当前筛选范围合计，后端算）、`months`（有结果的账单月）。每行带 `cost_incomplete_lines`、`data_gaps`（`ad_sp` / `ad_sv` 待数据、`ad_sb_no_source`、`disposal_value`、`packing_fee`、`pending_layer2`、`sem_outside_periods`）、`fx_status`（final / missing / mixed）、`profit_margin` |
| `GET /reconcile?bill_month=YYYY-MM-01&store_id` | 同上 | 每店每期对平：账单明细总额 = 订单行 + 按 ItemID 分摊的店铺级费用 + 店铺合计单列（返还、WFS 服务费（结算单口径））+ 待指定（来自账单）；`diff_usd`、`status`（ok / reconcile_failed / unassigned_pending）；另列 `wfs_detail_vs_bill_usd`、`inbound_vs_bill_usd`、`ad_vs_bill_usd`、`company_income_usd`，以及 `walmart_payable_usd`（沃尔玛实际打款额，只并排显示、不进对平） |
| `POST /recalc` `{store_id, bill_month}`，头 `Idempotency-Key` | `action:finance:settlement-profit:recalc` | 手动重算一个店铺 × 月（同步）。409 `STORE_MONTH_RECALC_BUSY`（正在算 / 被修改）、503 `STORE_MONTH_RECALC_TIMEOUT`（单条查询超过 60 秒）、422（账单月不是 1 号等）。返回写了几行、对平摘要、警告、耗时 |

口径（方案 v0.8）：
- 账单月包含的期 = 有明细的账单期，账单日按分界日（设置项，默认 5 号）归月。
- 结算利润（美元）= 订单行各列 + 分摊到商品的店铺级费用 + 其他 WFS 服务费 + 弃置操作费 − 广告 − SEM − 货本美元；
  人民币按各期账单日所在月的汇率折后相加，缺汇率为空。
- 店铺级账单行的去向见 `backend/app/modules/settlement_profit/store_month/bill_types.py`；没见过的类型进待指定并告警。
- 评价加速器：本月新增评论数 = 快照日落在本月各账单期内的每周快照（近 7 天新增）相加，同店同周只认最新一份；× 售价系数作权重；
  缺售价整笔待指定；全 0 按报名商品当月销售额分。
