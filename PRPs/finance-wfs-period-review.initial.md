# INITIAL_FEATURE · WFS 账期对账与审批

## FEATURE
财务从账期列表进入全宽明细，定位差异，在原费用行编辑平账，按期初审和终审。

## BUSINESS RULES
同店同账期同币种汇总，差额为结算账单对应金额减明细生效合计。绝对差额小于 0.015 USD 自动初审，分类差异提示。超差不得审批。无法分摊可确认公司承担。初审可算利润，终审是正式月结的必要条件。

## NAVIGATION
财务 → WFS 费用明细，沿用 /finance/wfs-fees，默认账期列表，保留跨期明细。

## PERMISSION
沿用页面权限和店铺范围。编辑金额、初审、终审分权，敏感金额按字段授权，高危操作确认、留痕、可撤销。

## DATA SOURCE
使用现有 PostgreSQL 账单期、账单行、WFS 报表行及核对结果。新增本系统持有的编辑版本和审批事实。无旧库、无新外部接口。

## UI REQUIREMENTS
复用订单审核账期筛选、批量审批。警告单行展示，分类对账与明细切换，返回保留位置。

## API REQUIREMENTS
支持按期查询、编辑预览与撤销、重新核对、批量审批、历史查询。服务端验证版本、权限、金额和锁定状态。

## DOCUMENTATION
先完成[数据源决策](../docs/data-sources/decisions/finance-wfs-period-review.md)，再评审[PRP](finance-wfs-period-review.md)。实施时更新接口登记、API、SOP 和交接。

## TESTS
覆盖容差边界、缺数、重复导入、分摊守恒、并发审批、权限、利润与月结、窄屏及长列表。

## FORBIDDEN
不新增平账费用行，不覆盖原始金额，不从差异核实绕过审批，不自动终审，不改历史月结。

## ACCEPTANCE
财务能从账期发现差异、定位来源、修改原行并追溯，正常账期可批量终审。仅提出方案，未批准开发。
