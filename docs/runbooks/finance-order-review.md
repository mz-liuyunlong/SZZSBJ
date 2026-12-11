# 订单审核 · 上线与录成本 SOP（结算利润 V3 PR-OR）

接口与规则：`docs/api/finance-order-review.md`。

## 1. 上线步骤（负责人授权后由部署 AI 按票据执行）

1. 迁移：`uv run alembic upgrade head`（到 `20261128_0105_settlement_recalc_queue`。0105 只新建重算队列表 `settlement_recalc_queue`。回滚前检查：还有 queued / running / failed 的期就拒绝回滚，先等 sweep 扫空队列、在页面「重算」这些期（页面重算真的算成功才会把这一期 failed 的行标成 done）；只剩 done 才删表。已结账的期有 failed 时，要先解锁、重算、再结账，回滚保护才会放行。0101 `20261127_0101_finance_order_review_permissions`：登记订单审核权限；加 3 列：审核动作表 `idempotency_key`，录入表 `revoke_idempotency_key`、`platform_order_no`（并改范围约束）；新建 `manual_settlement_review_requests` 表存批量审核的请求编号和结果。回滚前先检查，权限已分配、新列有值、或请求表有数据，就拒绝回滚）。
2. 分配权限：`page:finance:order-review:view`（看）、`action:finance:order-review:cost-entry`（录成本）、`action:finance:order-review:review1`（初审）、`action:finance:order-review:review2`（终审）、`action:finance:order-review:recalc`（重算）。初审与终审分给不同的人。
3. 设置项（生产库写入，仓库里不出现数字）：`bill_month_cutoff_day` 不配默认 5 号。PR-B 起不再读 `wfs_carrier_provider_ids`（设置行留在库里，不用再配）。
4. 负责人标签规则：`cfg_finance_owner_tag_rules`（标签名 → 负责人），只在生产库。
5. 首次重算：有重算权限的人在页面点「重算」（或 `POST /api/finance/order-review/recalc`），从 2026-10-01 起的期；看期列表的待审 / 自动通过数量是否合理。
6. 前置数据：沃尔玛账单（已上线）、成本计价流水（#369）、发货单 / 明细 / 出库单（#370）三个同步都要先打开并回填，否则订单行全部 `cost_missing`。
7. 日常自动重算只算受影响的期（见接口文档「自动重算」）。同步运行事件里出现 `ORDER_REVIEW_RECALC_MANUAL_NEEDED`（有行拿不到 MSKU 和订单号），或队列里有 `failed` 的期：在页面「重算」按店铺 / 账期补算。查队列：`settlement_recalc_queue` 按 `status` 看（queued / running / done / failed）。queued 的行正常最迟 10 分钟内被 Beat 的 sweep 扫掉；长时间 queued 不动，先查 Celery Beat 和 worker 是否在跑。

## 1A. PR-B 上线清单（迁移 0118；按顺序勾，部署 AI 按票据执行）

- [ ] 1. 发布前：页面「自动重算」开关点「暂停」（生产平时是运行中），确认队列没有 running 的期。
- [ ] 2. 发布前只读统计：订单审核行按审核状态 / 待审原因的行数、已初审 / 终审行数、套用旧发货单 / 出库单范围录入的行数。
- [ ] 3. 发布代码，`alembic upgrade head` 到 `20261211_0118_order_review_cost_cell_entry`。
- [ ] 4. 用服务正在运行的 Python 解释器跑 `scripts/enqueue_order_review_full_recalc.py`（不带参数 = 演练回滚），看 `review_hash_filled`、`periods_queued`。
- [ ] 5. 负责人确认后带 `ORDER_REVIEW_FULL_RECALC_AUTHORIZED=true` 和 `--commit` 再跑一次（只补空的、重复入队只更新队列行，幂等）。
- [ ] 6. 页面开关点「恢复」，等队列清空（每期几十秒，按期数估时）。**首轮全量重算完成前不要审核**（审核行 calculated_at 为空时，内容没变的行可能被「录过成本还没重算」挡住）。
- [ ] 7. 跑完再做一次第 2 步的统计，单列「因规则升级被标『审核后数据有变』的已审行数」（应为 0 或只含采购价 / 头程真变了的行）和「套用旧范围录入的行」（交财务决定要不要在成本格里改）。
- [ ] 8. 通知财务：固定值、最近签收这类订单会大批变成待审，原因改名（「固定值，需人工录成本」「采购价 / 头程为 0」等）；旧的发货单 / 出库单范围录入继续生效，成本格可以直接覆盖；暂停期间录的成本要等恢复后才算；列设置里「成本录入人 / 时间」默认不勾，需要的自己勾上。
- [ ] 9. 回退：计算结果不可逆。首轮结果异常 → 暂停自动重算，保留 0118 不降级（有 review_hash 时降级会被拒绝），修规则后再全量重算。

## 2. 录成本 SOP（财务，PR-B 起）

1. 期列表选期，筛「待审」，看「待审原因」列。
2. 成本格直接录：鼠标移到采购价 / 头程 / 尾程格上点铅笔，填数字点「确定」；一次改一项，其余照用原来的值。按订单录，同一订单同一 MSKU 的行（含跨期）一起生效。不填原因，改了又改直接改；保存后格子显示新值和「录」标记（悬停看谁、什么时候、原来是多少），点「录」看这一行完整的修改历史。系统不回写领星。
3. 待审、自动通过、退回的行都能直接改；这一单任一行（含其他期的退款行）已初审 / 终审要先退回，任一行所在月已结账要先解锁；尾程只有自发货行能录。
3a. 退款：商品退回入库的退款行按退回件数冲回原销售行成本；只退款没退货的不冲；同期卖出又取消、实际未发货的成本为 0，确认即可。这三种都不能录成本，要改就改原订单的销售行。退货找不到原销售行（`refund_original_missing`，如 10 月前卖出 10 月退货）不按 0 处理，留在待审、不能审核通过，等补齐原订单数据。
4. 采购价 / 头程为 0（`cost_zero`）、固定值需人工录（`fixed_value_manual`，固定值的流水成本不采用）、没有成本来源（`cost_missing`）：录完成本才能审核通过（`COST_ZERO`）。
5. 最近签收（`last_received`）：成本已按流水带出，核对后直接审，可批量审核。
6. 自发货（`self_fulfilled`）：尾程预填 = 该订单已出库 / 已发货的出库单里本 MSKU 的分摊运费合计（按件折单价），尾程格悬停看出库单号和状态；状态确认不了、缺件数、缺分摊运费时尾程留空，核实后在尾程格里录。
7. 批量 / 导入：勾选行点「批量录成本」（每一单各录一条），或下载新模板导入：店铺（必填）、MSKU（必填）、订单号（必填，客户订单号或采购订单号）、采购价 / 头程 / 尾程至少填一项，空着 = 不改（不是 0）。订单号列请设成文本，Excel 把长数字改成科学计数的行会报错。这一单录过的再录会替换（只替换这次填了的项）。
8. 商品无负责人：负责人取领星「产品管理 → 产品负责人」（按 Listing 的本地 SKU）。先在领星补、等产品资料同步，再点「重算」。
9. 同期卖出又取消（`cancelled_refund`）：确认无成本，直接初审通过。
10. 录入后这一行变待审，标「录入待重算」，后台重算完（通常几十秒）才能审核通过（`RECALC_PENDING`）；初审通过 → 终审（另一人）。退回写原因。
11. **PR-B 上线当天**：迁移 0118 后、首轮全量重算（`scripts/enqueue_order_review_full_recalc.py`）跑完前不要审核。

## 3. 回滚

迁移 0100 的 downgrade 在权限已分给角色时拒绝；页面入口由导航的权限点控制，去掉权限即不可见。
