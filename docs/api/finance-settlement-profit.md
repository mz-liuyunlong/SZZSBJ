# 接口：结算利润（店铺 × 月）

前缀 `/api/finance/settlement-profit`。信封、错误格式同其他财务接口；金额一律字符串（4 位小数），前端不做加减。
SP-1 只读 + 手动重算；审核、调整、结账在 SP-2 / SP-4。运行手册：`docs/runbooks/finance-settlement-profit-store-month.md`。

| 接口 | 权限 | 说明 |
|---|---|---|
| `GET /summary?bill_month=YYYY-MM-01&store_id&q&page&page_size` | `page:finance:settlement-profit:view` | 店铺 × ItemID × 账单月（没有 ItemID 的订单行按 MSKU 一行，flags 带 `unmatched_item`）。`store_id` 逗号分隔多选；`q` 精确匹配 ItemID / MSKU / SKU；`page_size ≤ 500`。返回 `items`、`total`、`store_columns`（WFS 费用返还、其他 WFS 服务费（未分到商品）、待指定）、`totals`（当前筛选范围合计，后端算）、`months`（有结果的账单月）。每行带 `cost_incomplete_lines`、`data_gaps`（`ad_sp` / `ad_sv` 待数据、`ad_sb_no_source`、`disposal_value`、`packing_fee`、`pending_layer2`、`sem_outside_periods`、`non_usd_bill_rows`）、`fx_status`（final / missing / mixed）、`profit_margin` |
| `GET /reconcile?bill_month=YYYY-MM-01&store_id` | 同上 | 每店每期对平：账单明细总额 = 订单行 + 按 ItemID 分摊的店铺级费用 + 店铺合计单列（返还、WFS 服务费（结算单口径））+ 待指定（来自账单）；`diff_usd`、`status`（ok / reconcile_failed / unassigned_pending）；有非美元账单行的期一律 `reconcile_failed`，`detail.non_usd_rows` 写行数（页面显示「有非美元账单行，不能对平」）；另列 `wfs_detail_vs_bill_usd`、`inbound_vs_bill_usd`、`ad_vs_bill_usd`、`company_income_usd`，以及 `walmart_payable_usd`（沃尔玛实际打款额，只并排显示、不进对平） |
| `GET /stores?bill_month=YYYY-MM-01` | 同上 | 重算弹窗的店铺选项：店铺维表里全部有效的沃尔玛店（加上这个月有账单期、维表里没有的店，名字为空），和这个月算没算过无关。每家 `store_id`、`store_name`、`has_periods`（这个账单月在回款账期表里有没有期；没有也能选，重算返回 `no_period`） |
| `POST /recalc` `{store_id, bill_month}`，头 `Idempotency-Key` | `action:finance:settlement-profit:recalc` | 手动重算一个店铺 × 月（同步）。409 `STORE_MONTH_RECALC_BUSY`（正在算 / 被修改）、503 `STORE_MONTH_RECALC_TIMEOUT`（单条查询超过 60 秒）、422（账单月不是 1 号等）。返回 `status`（calculated / unchanged / no_period / skipped_closed）、写了几行、对平摘要、警告、耗时、`replayed`。**同一个 `Idempotency-Key` = 同一次重算**：同一人、同一店铺、同一月再来，按第一次的结果原样返回（`replayed: true`，不重算、不再记日志）；同一个键用于别的店 / 月或别人 → 409 `IDEMPOTENCY_KEY_CONFLICT`。要再算一次请换新键（页面每次点「开始重算」都生成新键） |

口径（方案 v0.8）：
- 账单月包含的期 = 有明细的账单期，账单日按分界日（设置项，默认 5 号）归月。
- 结算利润（美元）= 订单行各列 + 分摊到商品的店铺级费用 + 其他 WFS 服务费 + 弃置操作费 − 广告 − SEM − 货本美元；
  人民币按各期账单日所在月的汇率折后相加，缺汇率为空。
- 店铺级账单行的去向见 `backend/app/modules/settlement_profit/store_month/bill_types.py`；没见过的类型进待指定并告警。
- 评价加速器：取快照日落在本月各账单期内的每周快照（近 7 天新增），同一商品同一周只认最新一份；
  权重 = Σ（每份快照的新增评论数 × 这份快照日售价的系数），售价 = 快照日当天（UTC）结束前最近一次监控的 sale_price，空则 strike_price；
  某份有新增的快照取不到售价 → 整笔待指定；全 0 按报名商品当月销售额分。
- 非美元账单行：不换算、拦下——不进商品行、店铺级、对平合计；这个月每行记 `data_gaps` `non_usd_bill_rows`（挡结账），这期对平不能算平。
