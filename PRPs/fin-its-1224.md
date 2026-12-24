# 财务资金流水与 ITS 展示核验（已确认预留金校验与 ITS 同一 PR）

基线 origin/main aa83a4af。沿用现有财务数据源和接口，不新增取数、字段、权限、任务或表。

## 目标和边界
1. 仅检查 Deposited in PAYONEER account、Deposited in PINGPONG account、Debited from Credit Card account、Reserve credited back、Funds withheld to cover future refunds。对比沃尔玛账户行、领星账单行、已存汇总，确认是否影响利润、待指定或阻断对平。按追加确认修复应付校验，不改利润公式、不移除对账记录、不回填。
2. 仅将沃尔玛 InventoryTransferFee、WFS InventoryTransferFee 以及已明确对应 ITS 的 transfer_fee 中文名统一为「ITS调拨费」。保留英文、源值、列名、金额、分摊和历史记录。不按“调拨”模糊匹配，不影响入库运输费。

## 范围和实施
- 复用现有 WFS 费用类型字典、账单翻译和财务展示常量，复用现有表格、筛选、审核、提示和导出。核查回款对账、费用明细、结算利润、审核、统计汇总及 Excel，原始英文专列保留。未显示费用的页面不新增栏目。
- 允许范围为后端 wfs_fees、settlement_profit、walmart_bills 的名称及展示辅助，前端 finance 对应页面、公共费用名称、相关测试和现行帮助文档，任务登记和交接。保留权限和审计路径。
- 五类资金流水的生产核查限已授权八店 2026 年 11 月和 12 月已有账期，仅查询汇总，不下载原始记录，不调用外部平台。若无授权仅合成测试。缺少明细或账户行分页不全不视为已排除。

## 验收及回退
- 合成用例核实五类资金流水的去向，检查商品行、店铺实扣和对平状态。两种 ITS 英文形式、审核键、筛选值、导出中英文分列及其他费用不变。运行相关 pytest、Vitest、类型检查、页面测试和差异检查。
- 本地测试后提交一个 PR，不部署、不动历史和已结账数据。回退应用版本，已算结果不自动重写。生产只读检查独立于开发。

## 负责人追加确认（2026-12-24）

按[财务数据源决策](../docs/data-sources/decisions/finance-settlement-profit-v3-decision.md)修正 store_month 的来源、应付核验和测试。只在核对回款时把本期预留金返还加回、扣留减去，账单经营金额、商品、费用及分摊不含预留金。无凭证不得用差额反推。测试正反方向、重复、不完整、跨期、差一分、利润不变。历史须另行授权重算。与 ITS 名称同一 PR。
