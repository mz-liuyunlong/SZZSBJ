# 产品管理销售规格
## FEATURE
首批补录 904 个候选，后续仅同步缺失 SKU，默认关闭自动任务。
## BUSINESS RULES
仅采用数据源决策允许的值，已有跳过，疑项留在本地。
## NAVIGATION
产品管理现有 SKU 列表与详情。
## PERMISSION
沿用 products:read 和数据范围，沿用同步任务控制权限，保护人工修改和人工清空。
## DATA SOURCE
[已确认决策](../../docs/data-sources/decisions/product-management-sales-spec-decision.md)
## UI REQUIREMENTS
列表默认可见，详情基本信息可见，与物流尺寸分开。同步日志显示同步与更新的去重 SKU 数量。
## API REQUIREMENTS
现有两个读取接口共用可空 sales_spec。
## DOCUMENTATION
更新 API、SOP、批次操作及交接说明。
## TESTS
检查过滤、权限、幂等、撤回和两处显示一致性。
## FORBIDDEN
不推断缺失值，不写同步表。
## ACCEPTANCE
逐项复核批次，未确认值不展示。