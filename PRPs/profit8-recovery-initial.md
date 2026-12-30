# 八店结算利润补数需求

## FEATURE
修复运输原件导入，接入已归档的官方对账、广告及 WFS 数据，重算八店 2026 年 10–12 月结算利润并列明缺口。
## BUSINESS RULES
沿用结算利润 v3。入库运输仅核对，仓储费不重复扣减。未出账与缺失数据单列。
## NAVIGATION
财务现有 WFS 费用和结算利润页面。
## PERMISSION
沿用导入、查看、重算和店铺数据范围，跳过月结与冻结记录。
## DATA SOURCE
见 [数据源决策](../docs/data-sources/decisions/profit8-recovery.md)。
## UI REQUIREMENTS
无新增页面。使用原有核对和待核展示。
## API REQUIREMENTS
复用现有接口，无新增字段。
## DOCUMENTATION
更新适用 API、SOP、数据登记和交接。
## TESTS
隔离 PostgreSQL 测试，多店权限、重放、守恒、回滚及财务交叉核对。
## FORBIDDEN
排除 CN2502，不改变历史应付、审批、规则及未授权店铺。
## ACCEPTANCE
原件可追溯，八店按店按期核实差异和缺报原因。
