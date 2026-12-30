# 自发货采购价和头程数据源决策
状态 READY_FOR_PRP。2026-12-30 负责人确认按本方案开发，海外仓采购价与头程按人民币计。

## 数据集和血缘
- REUSE_EXISTING。领星销售出库单 LX-FD9302CF208A，由 lingxing_fin_wms_outbound_sync 写入 ods_lingxing_fin_wms_outbound_orders。按账号、店铺、订单号或 PO 找出库单，按单号去重。以 seller_sku 匹配订单 MSKU，再从同一明细取 sku，仓库取 wid。尾程沿用 apportion_freight 和原币种、汇率。
- REBUILD_SYNC。领星库存流水（新）LX-F0CE5B7F589B 为 L0。现有 local_warehouse_ids 只选本地仓。复用只读客户端、分页和解析，按有效销售出库单的海外仓与实际出库日单独取流水。与本地仓批次、游标、发布及看板隔离。L2 保留批次及原始证据，L3 标准化，L4 按账号、仓库、order_sn、sku 关联。仅成功完整批次可用，按账号、仓库、statement_id 去重，后续成功版本替代旧版本，不把重叠窗口累加。
- REUSE_EXISTING。OrderReviewCalculator 批量读取本地明细，生成 L8 fact_settlement_order_lines 和 L9 mart_settlement_order_review。权限沿用订单审核。仅有效变更通知相关未锁账期，不在列表发起外部请求。

## 字段和质量
保留来源字段、批次、时间、原值及映射版本。标识符按字符串去首尾空白，禁止推导 SKU。只映射 FBM出库-销售出库单且 product_total 为负的实出记录，取绝对件数。单价 single_cg_price、head_stock_price 用 Decimal，按件加权，沿用四位金额精度。空串、缺失、无效值不补零。接口无币种字段，负责人确认本账号成本本位币 CNY，不沿用美元运费币种。时间窗口按领星上海时区左闭右开，入库 UTC。独立费用不并入头程，stock_cost 只核对。缺件、重复冲突、跨仓错配或无有效成本时记录异常，缺项待审。继承当前保留、脱敏与审计策略，不删除历史。

## 证据和风险
只读抽查同仓同 SKU 六单，均有实出及配货锁库存两种记录。单件成本 83.28，两件 166.56。样本不能证明其他仓币种或覆盖率。禁止从库存合计倒推。生产补采、写库和重算另行授权。
