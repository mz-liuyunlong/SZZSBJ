# 八店补数数据源决策（已确认）

状态 REUSE_EXISTING。负责人于 2026-12-30 确认八店范围、数据源及用途。参照 finance-settlement-profit-v3-decision.md、数据库分层和字段标准化规范。无新增 API、表、指标、权限或外部来源。

|数据与用途|来源及关联|约束|
|---|---|---|
|运输原件归店|WFS 原始 CSV 的 Shipment ID 对应 ods_lingxing_wfs_shipments.shipment_id，同 source_account_ref，store_mapping_status 为 mapped，missing_since 为空。与 fact_walmart_wfs_fee_lines 有效结算运输行的店、货件、扣款日、USD 汇总交叉核对|旧 fact_walmart_wfs_inbound_items 无写入方。旧证据冲突、跨店重号、未映射、缺货件、文件明细混店均拒绝。禁止靠文件名或手选店铺放行。保留原始字节、哈希、来源和行号。|
|仓储和结算归期|官方仓储原件及结算原行，按原平台窗口、费用种类、扣款日和唯一账单键匹配 mart_walmart_bill_periods|仓储走现有同步校验，确认在途回执、原件归店、天数、金额和重复情况。禁止伪造任务完成或将费用重新入账。|
|10 月核对证据|raw_walmart_recon_report_pages 每店账单日按偏移量逐页验证，复用官方解析器，关联现有领星账单|只给利润提供核对与广告周期，禁止改已人工核对的应付、收款匹配及审核状态。|
|历史 SP、SB、SV|gov_integration_sync_run_events 的 ADS_RAW_ARCHIVED 引用 ods_api_raw_blobs，按洛杉矶日、广告主、类型、商品及源行去重，校验原始金额、类型和原归店信息|沿用生产广告日明细，缺类型时仅以可唯一匹配的新证据补充利润输入，不作全账户整日替换。无投放需有完整零行回执，无法归属保持待核。|
|结算利润|既有订单、SEM、广告、汇率、成本和 WFS 事实，按原账单月分界、规则版本和权限读取，落既有月度利润及核对结果|只算可确认输入，缺失不推断为零。父子行和重复归档不重复计费。|

L2 原件经现有解析和映射校验到 L8 事实、L9 利润。原件不直接作为业务结果。店铺与货件号保持字符串，原币 USD 和原始精度保留，按既有 FX 规则换算，UTC 审计，台北展示。失败留原因，原件不写日志。与多店权限、人工调整或已关账冲突时跳过并报告。
