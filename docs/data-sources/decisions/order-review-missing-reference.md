# 订单审核无来源参考数据源决策
接口总体状态 READY_FOR_PRP。负责人已选定来源和顺序。依据本仓库订单审核 rules、calc、WfsCostValuationFlowOds、领星接口登记 LX-C4DB859443E2 及只读样本。无旧库依赖，无迁移或新同步表。
- NEW_SYSTEM_OWNED。L8 fact_settlement_order_lines 与 L9 mart_settlement_order_review 按当前账号、店铺、账期、行键和版本校验。仅原始来源全为 missing 且仍有未录项的、待审或退回、未锁定 WFS 正常销售。复用数据权限，不接受任意外部订单参数。只读建议独立于正式成本。
- REBUILD_SYNC。已有 WFS 成本计价同步落地的历史结构化流水 ods_lingxing_wfs_cost_valuation_flow。限同账号、同店、同 PO（无 PO 才用客户号）、同 MSKU、商品条码一致、出库、已替换。按最近完整有效单次同步批次取值，发货单或最近签收，数量完整才取，禁止跨批累加。复用每件采购及头程含其他费口径。历史记录可能过期或被修正，绝不写回。
- NEW_SYSTEM_OWNED。按需生成临时参考，外部证据为 L0 领星平台订单列表的单 PO 只读查询，现有同步数据没有完整 WFS 商品成本字段。仅用户点铅笔后经现有 integration 调用一次，不做列表批量拉取、存储或后台同步。按店铺、PO、客户号、MSKU、数量唯一匹配，itemList.transaction 的 cgCost、headCost 只取人民币费用绝对值。source 为原始证据，1 按预估提示，其他不宣称实额。多件金额单位不明确时拒绝推算。只返回参考金额、依据和单据标识，不返回原始响应。接口异常或证据不充分时保留手录。后续若有完整同步明细可替代在线单查。
