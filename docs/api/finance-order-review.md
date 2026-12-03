# 财务 · 订单审核（结算利润 V3 PR-OR）

按期（= 回款对账的期，一期一个账单日）× 店铺 × 订单行审产品成本三项（采购价、头程、尾程）。
PRP：`PRPs/finance-settlement-profit-v3.md` §7、§7A、§8.1～§8.4；表结构：`docs/api/finance-settlement-profit-tables.md`；录成本 SOP：`docs/runbooks/finance-order-review.md`。

## 1. 接口

统一 envelope（`success / data / error / meta / request_id`）；金额一律 `{ "amount": "123.4500", "currency_code": "USD" }`；外部 ID 一律字符串。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/finance/order-review/periods` | `page:finance:order-review:view` | 期列表（店铺 × 期）：账单日、账期、账单月、各审核状态行数、计算版本；只含 2026-10-01 起、有明细的期。参数 `store_ids[]`。`store_name` 只从店铺维表 `dim_lingxing_stores` 取（`data_pages/store_names.py`），维表没有这家店时为空、页面显示店铺 ID |
| GET | `/api/finance/order-review/lines` | 同上 | 订单行分页（仅兼容保留：`period_keys[]` 不限店铺，页面已改用 POST `/lines/query`）；参数 `period_keys[]`、`store_ids[]`、`status[]`、`reason[]`、`item_ids[]`、`skus[]`、`mskus[]`（精确多选）、`transaction_types[]`（代码，见下）、`line_kinds[]`（sale / refund / mcf）、`owner_ids[]`、`keyword`（订单号 / ItemID / MSKU / SKU / GTIN 模糊）、`fulfillment_types[]`（wfs / seller，按账单的履约方式）、`source_kinds[]`（成本来源类型：shipment / entry / fixed_value / last_received / missing，任一段命中即算；段 kind 不会是 outbound，自发货的出库单在段的 `outbound_order_nos` 上）、`has_source`（yes = 每段都来自发货单 / 录入；no = 有一段是固定值 / 最近签收 / 无来源）、`search_field`（order_no / item_id / msku / sku / document_no；document_no = 录入范围里的发货单号 / 出库单号 / 平台订单号，只比单号本身）+ `search[]`（个数同 POST 上限，但受查询串长度限制，批量搜索请用 POST /lines/query）+ `search_exact`（页面：一个值模糊、多个值精确；模糊时 `%`、`_` 按字面匹配）、`sort_by`（白名单：posted_date、platform_order_no、item_id、msku、sku、sales_usd、settlement_amount_usd、cost_total_cny、quantity、review_status、updated_at、store_id、store_name（按店铺维表的店铺名，维表没有的按店铺 ID）、period_key、fulfillment_type、line_kind）、`sort_order`、`page`、`page_size`（≤ 200）；`meta.total` |
| POST | `/api/finance/order-review/lines/query` | 同上（只读，不要 Idempotency-Key） | 订单行查询，条件放 JSON 请求体，页面用这个（PR #387 终审 P2）：`periods[]`（`{store_id, period_key}` 成对，期编号只在店铺内唯一；≤ 500）、`store_ids[]`、`statuses[]`、`reasons[]`、`transaction_types[]`、`line_kinds[]`、`fulfillment_types[]`、`source_kinds[]`、`has_source`、`search_field` + `search_values[]`（≤ 1000 个、每个 ≤ 128 字符）+ `search_exact`、`sort_by`、`sort_order`、`page`、`page_size`（≤ 200）。未知字段 422。单据号搜索只比成本来源各段录入范围 `scope_ref` 里的单号（`split_part(scope_ref, ':', 2)`），不碰 MSKU 等其他字段。本地生产隧道只读模式下它在 `app/core/local_scoped_writes.py` 的只读 POST 白名单里，照样放行 |
| GET | `/api/finance/order-review/lookup` | 同上 | 精确搜索弹层候选：`kind`（item_id / sku / msku / order_no）、`q`、`limit`（≤ 1000），返回 `items`、`truncated` |
| GET | `/api/finance/order-review/transaction-types` | 同上 | 当前订单行里实际出现的交易类型：`code`（`交易类型|描述|金额类型`）、`name_zh`、`name_en`、`category`、`translated`（没翻译的为 false，页面顶部黄条提醒） |
| GET | `/api/finance/order-review/cost-entries/{id}` | 同上 | 一条录入记录（撤销前取 `version`） |
| POST | `/api/finance/order-review/cost-entries` | `action:finance:order-review:cost-entry` | 录成本 / 确认；头 `Idempotency-Key`；body：`store_id`、`scope{msku, shipping_list_code \| outbound_order_no \| platform_order_no}`（三选一）、`entry_kind`（confirm / override）、`purchase_cny`、`head_cny`、`last_leg_cny`（自发货才用）、`reason`（override 必填）。同一范围同时只能有一条未撤销的录入；录入后重算受影响的期（含跨期）。返回录入、影响行数、重算期数、`replayed` |
| POST | `/api/finance/order-review/cost-entries/{id}/revoke` | 同上 | 撤销：头 `Idempotency-Key`（同 key 重放返回首次结果）；body `reason`、`expected_version`；受影响的行退回待审（清掉初审 / 终审人）并重算 |
| POST | `/api/finance/order-review/review` | 初审 `action:finance:order-review:review1`；终审 `action:finance:order-review:review2` | 头 `Idempotency-Key`：同一操作人同一个 key 只处理一次，第一次的完整结果（每行成功 / 失败、成功数、失败数）存进 `manual_settlement_review_requests`，重试原样返回、不再改状态；同一个 key 换了一批行、换了动作或意见 → 409 `IDEMPOTENCY_KEY_REUSED`；同一个 key 的两个请求同时到 → 后到的 409，刷新后看结果；前端一次批量审核在成功前一直复用同一个 key（超时 / 失败后再点不换 key），成功后、或选中行 / 动作 / 意见变了才换；body：`review_ids[]`（≤ 500，审核行 id = 订单行的 `review_id`）、`stage`（first / final）、`decision`（pass / reject / revert）、`comment`（reject 必填）、`confirm_token`（≥ 20 行必填，固定值 `CONFIRM_BATCH_REVIEW`，前端二次确认后带上；缺少 → 409 `CONFIRM_REQUIRED`）。逐行返回 `ok` / `review_status` / `version` / `error_code`；审核结论同步到该行用到的录入记录（first_passed / final_passed / rejected / 撤销回 pending_first）。一条录入覆盖多行时，**录入状态 = 最近一次对它覆盖的任一行的审核动作**，不是各行的汇总；要看每行的结论以订单行的 `review_status` 为准（汇总口径留给结算利润 PR） |
| POST | `/api/finance/order-review/recalc` | `action:finance:order-review:recalc` | 重算：body `store_ids[]`、`period_keys[]`、`report_date_from`；已结账的月返回 `skipped_closed`。每期**算成功**（`calculated`）后把重算队列里这一期 `failed` 的行标成 `done`（已补算；queued / running 不动）；已结账跳过 / 没有这一期不算成功，`failed` 和 `last_error` 原样保留。队列任务同理：以前算失败过的期再投递后碰上已结账跳过，仍是 `failed` |

订单行字段：订单号 / 行号 / GTIN / ItemID / SKU / MSKU / 负责人（账单的 Partner Item Id 是店铺 SKU，不是沃尔玛 ItemID：按同店铺 Listing 的 MSKU 匹配，忽略大小写；ItemID、本地 SKU（`sku`）取自 Listing；Listing 没有时 `msku` = 账单店铺 SKU，ItemID / 本地 SKU 为空。负责人 = 领星产品资料的产品负责人（按账号 + Listing 本地 SKU，和 Listing 管理页同一来源），没有再看 Listing 业务填写的负责人，再看标签规则；都没有 → `owner_missing`）、`line_kind`（sale / refund / mcf）、`fulfillment_type`（wfs / seller）、`quantity`、`transaction_types[]`、收入与费用列（USD：`sales`、`refund`、`promotion`、`commission`、`return_fee`、`tax_withheld`、`wfs_fulfillment_fee`、`mcf_fee`、`settlement_amount`）、货本三项（CNY：`purchase`、`head`、`last_leg`）、`cost_total`（CNY）、`cost_total_usd`、`profit_usd`、`fx_rate` / `fx_status`（missing 时 USD 货本与利润为空）、`cost_sources[]`（每段：`kind`、`quantity`、`msku`、`scope_ref`、三项单价、`reasons`、`entry_id`、发货单 / 出库单号、物流商、预填值）、`cost_entry_ids[]`、`reasons[]`、`auto_passed`、`review_status`（pending / auto / first_passed / final_passed / rejected）、`review_reasons[]`（审核行差异提示，目前只有 `changed_after_review`；`reason[]` 筛选传这个值时查审核行）、初审 / 终审人与时间、`version`（审核行乐观锁）、`calc_version`。

## 2. 规则要点

- 订单行 = 账单明细按 订单号 × 订单行号 × GTIN 归组；只收订单级金额（WFS 退货处理费 / 弃置费、仓储费、广告、SEM 等店铺级不进订单行）。退款冲回类（Customer Return Reversal 等，钱回到卖家）归退款列（正数抵减），不是费用；非 WFS 的退货运费 / 退货配送失败处理费归退货处理费列。MCF 行账单里没有履约类型，按 WFS 同一规则（经 costSource 定位发货单），不当自发货。交易类型翻译表在 `backend/app/modules/settlement_profit/transaction_types.py`，测试断言本地归档出现过的每一种都有中文名；新类型出现时页面提醒、接口 `translated=false`。
- 货本：按订单号 + GTIN 查成本计价流水（is_current，只取出库方向 `quantity < 0`：流水表全类型入库，退货入库行带同一订单号，不能当成发货段；订单发货的 businessType 编码待首次探测后再收紧），每段 `costSource`：`shipment:SP…` → 发货单明细四项；`无源单配置-固定值` / `无源单配置-最近签收成本` / 空 → 待审（预填流水里的金额）；流水没覆盖全部件数 → `cost_missing`。
- 自动通过（§8.3 第 4 条）：全部段是发货单来源、物流商不在设置项 `wfs_carrier_provider_ids` 里且 `logisticsWay` 不以 WFS 开头（清单没配置算不满足）、四项齐全（采购价、头程运费 > 0，头程单价 ≥ 0——非 WFS 物流商的货件领星把头程全记在头程运费里、头程单价为 0，Rocky 2026-12-02；税 ≥ 0）且之和 = 单位成本、币种 CNY、商品有负责人、没有任何其他原因。
- 自发货：`self_fulfilled` 待审。尾程预填 = 该订单下**全部**销售出库单 items（出库单按客户订单号和采购单号（PO）两个号都查、按出库单号去重：领星销售出库单的平台单号常是沃尔玛采购单号，客户订单号在领星是参考号，Rocky 2026-12-03） 里本 MSKU（`seller_sku`）的 `apportion_freight` 跨张累加（运费币种取 `logistics_freight_currency_code`，USD 按账单月汇率折 ¥），按本 MSKU 出库件数折成单价，再乘订单行件数；不用整单 `logistics_fee`（一单多商品会把同一笔运费扣多次）。只看含本 MSKU 的出库单，按状态（`order_status`）处理：已出库 / 已发货 → 计入；已截单 / 已作废 / 已取消 → 跳过，不计运费也不计件数；其余（空、编码、没见过的名称）→ 整体留空、`last_leg_note=outbound_status_unverified`（页面显示「出库单状态待核实」），不自动算。状态枚举按领星页面状态名先列，首次探测后在决策文件确认。本 MSKU 任何一行缺分摊运费或件数 → 整体留空（`apportion_freight_missing` / `outbound_count_missing`），不按剩余件数半算，单价和合计都不给。含本 MSKU 的出库单都被跳过或根本没有 → `msku_not_in_outbound`；币种折算不了 → `freight_currency_unconverted`。留空时仍 `self_fulfilled` 待审，不退回整单运费，页面在待审原因旁加黄色标签。段上另给 `outbound_order_nos[]`（`{no, status, counted}`）、`last_leg_prefill_cny`（单价）、`last_leg_msku_total_cny`（本 MSKU 合计）。录入范围 = MSKU × 平台订单号（一单拆多张出库单也只有一个范围）。
- 退款行：退货入库（Return Refund / Seller Initiated Returns）才按退回件数 × 原行货本单价冲回；免退货退款不冲；沿用原行结论；原订单行成本不全（采购价、头程任一项为空，自发货再加尾程）→ 三项和货本合计都留空，`original_cost_incomplete` 待审，不只冲有值的部分；退货入库却找不到原订单行（如 10 月前卖出 10 月退货）→ `cost_missing` 待审。同期卖出又取消、净件数 0、未发货的自发货订单 → `cancelled_refund` 待审。
- 录入范围 `scope_ref` 三种前缀（数据库约束 `scope_ref_matches`、`one_scope` 三选一，迁移 0101）：`shipping:<发货单号>`（WFS 发货单来源段，录入体 `scope.shipping_list_code`）；`outbound:<成本计价流水业务单号>`（WFS 订单的固定值 / 最近签收 / 空来源段，`scope.outbound_order_no`）；`order:<平台订单号>`（自发货订单的全部段、以及流水没覆盖的差额段，段上标 `scope_kind=platform_order`，`scope.platform_order_no`）。`scope` 三个字段必须恰好给一个，否则 422。
- 已录入 / 确认的范围：计算用录入值覆盖、清掉该段原因，但**不自动通过**（套用了人工录入的段要走初审 / 终审；审核结论同步到录入记录）；撤销录入后退回待审。
- 订单行这次重算不在账单里了（账单重新同步后暂时消失）：订单行 FACT 退役；审核行如果**审核过**（初审 / 终审 / 退回，或有审核人），**不删**，加标记 `line_not_in_bill` 保留审核人、时间、结论，列表和期计数不显示、不能再审（`LINE_NOT_IN_BILL`）；完整的审核历史另在 `manual_settlement_review_actions`（只增不改）。没人审过的待审 / 自动通过行直接删。行回到账单时沿用同一条审核行，标记自动清掉、原结论保留（内容变了照常加 `changed_after_review`）。重算结果里 `lines_kept_for_audit` 是这次保留下来的行数。
- 写表：内容 hash 不变不写新版本；变了同一事务把旧版本 `is_current=false` 再插新版本；已初审 / 终审的行不自动改状态，计算值变了版本号 +1 并在审核行 `reasons` 加差异提示 `changed_after_review`（页面红字「审核后数据有变，请撤销后重审」；任何一次审核动作或撤销录入后清掉）。
- 自动重算一律经重算队列 `settlement_recalc_queue`（迁移 0105）：投递 = 按 (店铺, 账期) upsert，已在队列里只把 `generation` + 1，不新增；任务把队列扫空为止，一次取一期（`FOR UPDATE SKIP LOCKED`）置 running，并写一个新的 `claim_token`；算完先按 `claim_token` 认领权：running 超过 30 分钟会被别的 worker 重取（视为原 worker 中途退出，重取换新 token），原 worker 算完 token 对不上，不改这一行（日志 `recalc_claim_lost`）；认领权还在再比 `generation`，算的时候又有投递就回到 queued 再算一次，否则置 done；出错置 failed，下次投递回到 queued。重算前仍锁该期账单行，页面重算和任务重算不会同时写同一期。
- 恢复路径：任务扫完队列里仍有可取的行（一次最多 5000 期到上限，或算的时候又进来）就再踢自己一次；踢 Celery 任务失败时队列行已提交，记同步运行事件 `ORDER_REVIEW_RECALC_KICK_FAILED`（只带 reason），Celery Beat 每 10 分钟的 `settlement_profit.order_review_recalc_sweep` 有可取的行才扫，最迟 10 分钟内补上；空队列只一条 SELECT。
- 沃尔玛账单同步后：只对本次同步成功的店铺有明细的期入队（部分店失败时成功的店照样重算；一个店都没成功不投递）。
- 成本数据同步后（成本计价流水、发货单、发货单明细、出库单）：只重算**内容真的变了的行**所在的期。处理器按行 hash 和库里原来的行比，新增、内容变了、被删掉的行换算成键：(店铺, MSKU)（明细、流水、出库单明细；发货单抬头按它当前的明细取 MSKU）和 (店铺, 平台订单号)（流水订单号、出库单平台订单号）；成本计价流水没认出店铺的行 = 任何店铺。再用当前版本订单行 `lower(btrim(msku))` / 平台订单号对上 (店铺, 账期) 入队；订单号键还会按账单行把采购单号（PO）换成同店的客户订单号一起对（出库单平台单号是 PO 时也能触发重算）。成本计价流水只在批次成功时算；发货单三接口部分店失败时，成功店已提交的页照样算。内容没变（键为空）不投递。
- 拿不到 MSKU 也拿不到订单号的行：不投递那部分、**不退回全量**，记日志和同步运行事件 `ORDER_REVIEW_RECALC_MANUAL_NEEDED`（只带条数），财务在页面「重算」补。
- 同步路径不允许投空范围：空店铺清单 = 不投递（不再表示全部店）。全量重算只能由页面「重算」/ `POST /recalc` 显式发起。
- 计算时每个店铺的 Listing 一次装好（按 `lower(btrim(msku))`，同一 MSKU 多条按 item_id 取第一条），这些 Listing 本地 SKU 的产品负责人用一条 `IN` 查询装好；同一次重算（一次接口调用 / 一次队列任务）里每店只查一次。匹配规则和负责人优先级不变。
- 审核：终审前须初审；同一人不能既初审又终审（`SAME_REVIEWER`）；退回要原因；自动通过的行不接受审核（`ALREADY_PASSED`）；已结账的月拒绝一切写（`MONTH_CLOSED`）。

三个写接口（录成本、撤销录入、审核）的 `Idempotency-Key` 请求头**必填**，缺失返回 422（PRP §5）。重算接口 `POST /recalc` 例外：它天然幂等（同一输入重算结果相同，内容没变不写新版本），重复请求不会产生不同结果，所以不要求这个头。

错误码：`VALIDATION_ERROR`（422）、`NOT_FOUND`（404）、`MONTH_CLOSED`、`STALE_VERSION`、`STAGE_ORDER`、`SAME_REVIEWER`、`COST_MISSING`（待审行没录成本不能初审）、`IDEMPOTENCY_KEY_REUSED`、`LINE_NOT_IN_BILL`、`COST_ENTRY_EXISTS`（含并发录入撞唯一索引）、`ALREADY_REVOKED`、`ALREADY_PASSED`、`CONFIRM_REQUIRED`（均 409）。

头程列口径：头程 = 发货单明细的 出库头程 + 头程费用 + 税（采购价 + 头程 = 单位成本 `wfsStockPrice`）。

## 3. 本 PR 不做

广告按日期分摊到订单行展示（放结算利润 PR）、店铺级项目审核、结账 / 解锁、评价加速器、SB / SV 广告。
