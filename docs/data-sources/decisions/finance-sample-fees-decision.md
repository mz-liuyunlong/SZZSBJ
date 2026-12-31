# 样品费数据源决策


Codex 核对主线后，样品费来源为财务手工录入，销售收入和汇率复用原结算流程。来源状态 READY_FOR_PRP，无 NEED_OWNER_DECISION 数据集。登记 docs/data-sources/decisions/finance-sample-fees-decision.md。

|调查项|结论与证据|
|---|---|
|旧页面、旧 API、旧接口文件|原业务在财务表格填数，无旧接口依赖。当前 PlatformFees.tsx 仅占位，PRPs/finance-profit-platform-1228.md 仅授权展示。|
|读取表及写入方|结算订单计算写 fact_settlement_order_lines，汇总使用 store_month/calc.py 的当前有效订单；原有月结和汇率读取器沿用。|
|cron、脚本、外部接口|无新增同步。平台无法重新获取财务自行记账的费用。|
|人工写入、少量配置可行性|财务按月录入，金额需审计及版本控制，不能放入常量配置。|
|短期及长期|新系统维护当月起录入记录，保存时切换该店月有效版本，历史不自动导入。|

|字段组及分类|数据来源和转换|生效、更新与风险|
|---|---|---|
|手工费用 NEW_SYSTEM_OWNED|拟增 manual_settlement_sample_fees，store_id、bill_month、amount、currency_code、备注、版本、生效区间、操作人和原因|财务写入，原币 numeric(18,4)，同店月唯一生效版本，修改和撤销保留记录。|
|权重 NEW_SYSTEM_OWNED|现有订单 sales_usd 依账单月按商品汇总，排除非正销售额，不减退款|整月重算刷新，使用既有账单归期，不受筛选分页影响。|
|换汇及利润 NEW_SYSTEM_OWNED|复用现有汇率读取和店月利润计算，保存 fx_rate、fx_date、fx_source，费用独立分项|USD/CNY，建议按账单月汇率，缺汇率待核。操作时间 UTC、展示台北时间。|


接口和批准范围见 [PRP](../../../PRPs/finance-sample-fees.md)。
