# 运行手册：结算利润（店铺 × 月）SP-1 —— 汇总与对平（只算不审）

迁移 `20261214_0121_settlement_profit_store_month`。页面：财务 → 结算利润（只读）。接口见 `docs/api/finance-settlement-profit.md`。

## 0. 这一版做什么、不做什么

- 做：把订单审核算好的订单行按「店铺 × ItemID × 账单月」加起来，加上店铺级费用（仓储费、调拨费、评价加速器按商品分摊；
  返还、WFS 服务费（结算单口径）单列）、WFS 费用明细（其他 WFS 服务费、弃置操作费）、SEM，得出结算利润（美元 / 人民币）；
  每店每期和账单明细对平。
- 不做：审核、待指定处理、调整（SP-2）；公司级费用和纯利（SP-3，这一版两列为空，标「待第二层」）；结账（SP-4）。
- 待数据（列显示「待数据」，不是 0）：广告 SP / SV（旧系统同步表由导师做）、SB（旧系统无数据）、弃置货值、包装费。
- 自动重算：这一版没有后台任务消费队列（导师加订单审核钩子时一起接）。重算只有两种：页面手动（一次一个店铺 × 月）、
  本手册第 3 节的全量脚本。

## 1. 上线前

1. 订单审核 PR-B 已上线并跑完首轮全量重算（否则订单行还是旧口径）。
2. main 的迁移 head 核对：本迁移的 down_revision 是 0120（main 的 20261214_0120_listing_rerun）；有人先占了 0121 就顺延（导师回复 39）。

## 2. 发布

1. 迁移和代码发布由刘云龙做。迁移会：结果表改列、建重算队列、暂停开关加一行 `store_month_recalc`（未暂停）、登记两个权限键。
2. 发布后给财务角色分配 `page:finance:settlement-profit:view`；手动重算权限 `action:finance:settlement-profit:recalc` 按需分配。

## 3. 首次全量重算（部署AI 按票执行，刘云龙确认后真写）

1. 先暂停结算利润自动重算：`ops_settlement_recalc_control` 里 `store_month_recalc` 置 `paused = true`（这一版没有页面开关，按票执行 SQL）。
2. 演练（默认，不写）：`uv run python scripts/store_month_full_recalc.py`，看 `store_months`、`status_*`、`failed`。
3. 真写：`STORE_MONTH_FULL_RECALC_AUTHORIZED=true uv run python scripts/store_month_full_recalc.py --commit`。
   逐个「店铺 × 月」算、每个单独提交；中途断了重跑同一条命令即可（内容没变不写新版本）。有失败的退出码 1，失败的店铺 × 月列在输出里。
   可用 `--store`、`--month YYYY-MM` 缩小范围。
4. 恢复：`store_month_recalc` 置回 `paused = false`。
5. 只读核对（票据只出计数和状态，不出金额）：商品行数、对平状态分布（ok / reconcile_failed / unassigned_pending）、待指定笔数、货本不全行数。

## 4. 页面手动重算

- 店铺选项来自店铺维表（全部有效店铺），和这个月算没算过无关；新账单月、新店也能从页面发起第一次重算。
  这个月这家店没有账单期时返回 `no_period`，页面提示「不用算」。
- 同一个请求编号（Idempotency-Key）= 同一次重算：重复提交按第一次的结果返回、不重算；页面每次点「开始重算」生成新编号。
- 一次一个店铺 × 月，同步算完；拿不到锁（别人正在算这家店这个月）返回 409 `STORE_MONTH_RECALC_BUSY`，
  单条查询超过 60 秒返回 503 `STORE_MONTH_RECALC_TIMEOUT`（整次回滚，页面不卡住）。
- 暂停开关不挡手动重算；每次手动重算在 `ops_settlement_recalc_control_log` 记一笔（`details.board = store_month`）。
- 耗时：2 倍合成数据量（一店一月 1 万订单行）的实测见 PR 说明。

## 5. 怎么看结果

- 对平「不平」（`reconcile_failed`）：看对平区该期各组成部分；`detail.unknown_types` 列出没见过的账单类型（已进待指定并告警，
  补进 `store_month/bill_types.py` 对照表后重算）。
- 「待指定未清」（`unassigned_pending`）：仓储费没有报表、调拨 / 评价加速器分不出、或没见过的账单类型——SP-2 上线后在审核区指定商品。
- 「货本不全」：订单行货本为空的行没加进来，行数在「货本不全行数」列；去订单审核补录后重算。
- 「有非美元账单行，不能对平」：账单里出现非美元的行，没有换算、没有计入金额，这个月 `data_gaps` 带 `non_usd_bill_rows`、不能结账；
  核对账单币种后找导师定处理办法（2026-12-14 生产查过全部是美元，这条是防以后出现）。
  订单行来自订单审核，订单审核目前不按币种拦：生产 2026-12-14 查过全部 USD；以后出现非美元，由订单审核补拦截（导师负责）。
- 汇率 `mixed`：这个月几期汇率不同，人民币按各期汇率折后相加，汇率一栏留空。

## 5A. 审核与指定商品（SP-2）

- 上线步骤（SP-2 改了计算口径，CALC_VERSION 2026-12-15.1）：发布 → 迁移 `20261215_0123_settlement_profit_review_permissions`（登记 4 个动作权限；调整表加部分唯一索引，已有重复会拒绝升级；店铺级项目表加可空列 review_hash）→
  暂停 `store_month_recalc` → 跑第 3 节的全量重算脚本（演练时同时数「已审 → 待审」的行数，期望 0，不为 0 就停）（先演练，合并发布负责人确认后 `--commit`，部署AI 按票执行）→ 恢复 → 只读核对。
  全量重算后：没有订单号的多渠道配送费单列为一项（店铺合计单列、对平总额不变）；仓储费、其他 WFS 服务费全部「不审」；已审的要审项目金额没变的不会被重置。
- 权限（**建议值，发布前业务负责人确认**）：

  | 动作 | 权限键 | 建议给 |
  |---|---|---|
  | 看页面 | `page:finance:settlement-profit:view` | 财务专员、财务主管、管理层 |
  | 手动重算 | `action:finance:settlement-profit:recalc` | 财务专员、财务主管 |
  | 指定商品、改按销售额分、备注、撤销调整 | `action:finance:settlement-profit:adjust` | 财务专员、财务主管 |
  | 初审 | `action:finance:settlement-profit:review1` | 财务专员 |
  | 终审 | `action:finance:settlement-profit:review2` | 财务主管 |
  | 导出（SP-5） | `action:finance:settlement-profit:export` | 财务主管 |

- 审核：评价加速器、WFS 费用返还、调拨费、没有订单号的多渠道配送费要初审、终审；同一行的终审通过 / 终审退回 / 终审驳回不能由这一行的初审人做；页面审核带每行版本，提示「N 行数据已变化」就刷新后再审；退回要写原因；已审的项目只在审核依据（金额、交易类型、分摊方式和结果、指定状态、是否要审）变了时，标「审核后数据有变」、回到待审；只换计算版本、汇率或备注不会打回（接口文档「什么时候已审项目会回到待审」）。已审项目不在账单里了：保留并标「不在账单里」，不算进店铺合计单列。
- 待指定：分不出的仓储费（没有仓储费报表）、调拨费、评价加速器（快照取不到售价或新增全 0）——有调整权限的人「指定商品」（本店本月已有的 ItemID），
  缺售价的评价加速器也可以「改按销售额分」。确定后立刻重算这家店这个月。没见过的账单类型不能指定：先补 `store_month/bill_types.py` 对照表再重算。
- 调整记录也要初审、终审；被驳回立即失效、当场重算，这笔回到待指定，可以重新指定；撤销同样回到待指定，之前的审核记录保留留痕。
- 同一笔只能有一条生效中的指定 / 改按销售额分：这家店这个月的锁 + 同一事务里查询，数据库部分唯一索引
  `uq_manual_settlement_adjustments_one_active` 兜底（撞上也返回 409 `ADJUSTMENT_EXISTS`）；以后任何写调整的入口仍应走同一个服务函数。
- 迁移升级报「more than one active assignment for the same line」：调整表里同一笔有两条以上生效中的指定，先人工撤销多余的再升级。

## 6. 回退

计算结果不可逆。出问题先暂停 `store_month_recalc`、不降级迁移，修规则后重新全量重算。
迁移降级只在结果表为空、队列没有排队 / 在算 / 失败的行、`store_month_recalc` 未暂停、两个权限键没分给角色时才放行。
