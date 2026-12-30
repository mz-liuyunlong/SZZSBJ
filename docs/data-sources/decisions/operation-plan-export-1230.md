# 商品计划导出数据源决策

2026-12-30 · 基线 13abba7b · READY_FOR_PRP（复用既有列表，待负责人批准实施）

|数据集|分类|字段与血缘|
|---|---|---|
|商品计划、目标及状态|NEW_SYSTEM_OWNED|原计划导入及编辑维护，复用 operation_plans 的 products 查询和服务层，不另建写入入口|
|商品、店铺、负责人、库存|NEW_SYSTEM_OWNED|既有商品列表关联 mart_listing_management_current、fact_walmart_listing_inventory_daily，沿用列表的归属和去重方式|
|本期销量、销售额及毛利润|NEW_SYSTEM_OWNED|已同步的 mart_daily_sales_item_day → repository.py → service.py → 商品计划行。按所选业务周期和可见范围聚合 sales_qty 为 sales_actual_qty，禁止前端重新汇总|

仅复用 PostgreSQL 已有读模型。旧系统页面、旧库、旧任务及迁移不适用，无新采集、无实时外部调用。刷新频率、缺失值和币种沿用列表，数据时效受原同步限制。未连接数据库验证。导出按列表字段白名单、动作及数据权限约束，记录审计，回滚移除导出入口与路由，原数据不变。
