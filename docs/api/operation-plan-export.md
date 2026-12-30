# 商品计划销量与导出

GET `/api/operations/plans/products/export` · page:operations:plan:view 和 action:operations:plan:export，按账号范围授权。

period_type 取 month 或 quarter，period_key 例如 2026-12 或 2026-Q4。沿用 products 的店铺、负责人、状态、关键字、batch_values 和排序。owner_refs、plan_statuses、stock_statuses 可重复传入，多选取并集，兼容原单值参数。忽略分页。返回 XLSX 文件，商品 ID 为文本，销售件数来自 sales_actual_qty。403 无权，409 数据变化，422 空集、行数越界或参数无效，500 生成异常。记录筛选字段名、批量数、周期、行数及结果，不记录原始商品。

在运营计划中切换到商品计划，选择月度或季度。销售计划旁的本期销量是该周期实际售出件数，可在列配置中显示或隐藏。筛选后点击导出计划，Excel 包含所有符合条件的商品，保留排序，不受当前页、勾选行和列配置限制。

导出需要管理员授予导出运营计划权限。未授权的毛利润、毛利率列不会写入文件。没有匹配记录时请调整筛选。

数据来自 mart_daily_sales_item_day，规则见[数据源决策](../data-sources/decisions/operation-plan-export-1230.md)。无新增表或迁移。已有环境在授权发布时从 backend 运行 `python -m app.modules.operation_plans.register_export` 登记权限。重复执行不会修改现有授权或重新启用停用项。管理员再按需分配导出动作。
