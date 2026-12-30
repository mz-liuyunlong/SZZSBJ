# 打品详情周期 · 数据源决策

2026-12-30 · 基线 13abba7b · READY_FOR_PRP · 2026-12-30 负责人已确认 A

## 已核实的故障
- new_products/router.py 将 period 用于校验与响应元信息，未传至 tracking_read.detail_list。
- NewProductTrackingReport.tsx 对真实数据仅在 30 天展示销量，利润率始终使用 row.margin。
- product_report_exports/export_service.py 排除 period，export_rows.py 仅导出 30 天销量，利润率固定取 gross_margin_pct。

## 数据集与血缘
|数据集|分类|来源与边界|
|---|---|---|
|跟踪对象、起点、判定|NEW_SYSTEM_OWNED|沿用 tracking_read 的账号范围、店铺、商品及起点，保留归档、复核和历史结果|
|周期销量和利润率|NEW_SYSTEM_OWNED|建议复用 mart_daily_sales_item_day，按 source_account_ref、store_id、item_id、business_date_la 批量读取。mart_only_v4.py 已用此键读取 sales_qty。金额是否与原打品毛利口径一致需验证|

旧系统和旧库调查不适用，已有新系统日表，无新增采集或迁移。只读代码核对，未验证线上覆盖率。不能将当前累计值直接当作不同周期的实绩。

## 负责人选择 A（前 N 天）
建议按追踪起点当天起算前 N 个洛杉矶业务日，含起点，截止到已完成同步日，未满期标明实际天数。不采用滚动窗口。销量合计 sales_qty，建议利润率按同期 gross_profit_amount 合计除以 sales_amount 合计，显示两位百分比。销售额为零、数据缺失或权限不足时利润率显示 —，真实零销量保留 0。无起点不得自行补日期。

## 验收与风险
列表与导出使用同一周期，复用原字段权限和数据范围，跨店不串数。构造前 30 天、31 至 60 天及 61 至 180 天不同的样本，核对边界、负利润、缺数、未满期及导出。不得改变打品判定或持久化历史。回滚仅撤回周期读取及显示。确认口径后再编写接口 PRP。
