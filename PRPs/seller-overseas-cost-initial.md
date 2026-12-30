# 自发货成本需求
## FEATURE
自发货销售行从领星海外仓实际出库流水取采购价和头程。
## BUSINESS RULES
只替换两项来源。订单人工录入优先，尾程沿用销售出库单物流费。
## NAVIGATION
财务 → 订单审核。
## PERMISSION
原动作、店铺范围、字段权限和审核分离不变。
## DATA SOURCE
销售出库单匹配库存流水（新）。锁库存不计。
## UI REQUIREMENTS
沿用现有列及两位小数展示。
## API REQUIREMENTS
沿用现有订单行契约，后台同步，页面不直连领星。
## DOCUMENTATION
同步更新数据登记、订单审核 API 说明及操作手册。
## TESTS
覆盖单件、多件、拆单、重复、缺失、人工录入及 WFS 回归。
## FORBIDDEN
不更改 WFS、尾程、月结、退款和审批规则。
## ACCEPTANCE
单件采购 56.00、头程 27.28，合计 83.28。两件合计 166.56，另计原尾程。
