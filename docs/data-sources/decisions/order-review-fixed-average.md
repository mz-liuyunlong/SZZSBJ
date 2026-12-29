# 订单审核固定值均值数据源决策
状态 READY_FOR_PRP（负责人已确认）。已用隔离 PostgreSQL 合成数据验证，并核对 models.py、order_review/rules.py 与 docs/api/finance-order-review.md，未核实真实覆盖率。
## 数据集与血缘
- L8 fact_settlement_order_lines 按 store_id、period_key、line_key 取唯一 is_current 版本。L9 mart_settlement_order_review 按同键匹配当前审核状态，核对 content_hash 一致后使用（同一期有其他行变化时，审核版本号可能高于未变行）。只用已返回行的账号、店铺、MSKU、履约方式作为查询键，沿用订单审核查看权限。样本跨账期，不限当前页。
- 同店精确 MSKU、同履约方式，按目标行 posted_date 所在月向前取三个完整自然月。只取 auto 或 final_passed 的正常销售正件数行，剔除取消、退款、MCF 和含固定值的样本。缺日期、MSKU 或无有效样本时不推算。
- commission_usd、wfs_fulfillment_fee_usd 保留账单符号，purchase_cny、head_cny、last_leg_cny 是行合计。各列有效行金额之和除以对应件数之和。排除缺失值及无效零采购价、零头程。账单缺项可能为零，须核对费用明细区分真实零和缺项。WFS 配送费仅 WFS，人民币尾程仅自发货。禁止混币。
## 最终建议
仅查询时聚合，按权限过滤后批量关联，禁止逐行查询。无旧库、外部同步、迁移或历史回写。长期仅在实测性能需要时另议预聚合。主要风险为把建议当实额、重复计费、样本不足及以历史建议循环估算。已确认时间、样本与生效边界。按 transaction_types 三段码复用 categorize 区分零费用和缺项；同时剔除 source_kind 为固定值的人工录入。