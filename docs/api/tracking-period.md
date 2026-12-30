# 打品详情周期

GET `/api/new-products/tracking/listings` · page:products:launch-tracking:view，沿用利润字段权限，按账号范围授权。

period 仅允许 30、60、180，默认 30，非法值返回 422。响应 data.items[].tracking_period 含 days、elapsed、sales_qty、gross_margin_pct，百分数 5 表示 5%。未取得数据时允许 null。沿用打品详情导出权限和脱敏，新增实际天数。日期筛选仍按入池日期筛选商品。

在打品跟踪中打开打品详情。选择 30、60 或 180 天，销量和利润率都从追踪起点当天开始累计。比如 1 月 1 日起算的前 30 天截至 1 月 30 日。未满期显示已统计天数。原有导出使用同一周期。

以洛杉矶业务日为准，最多统计至昨日和店铺最近有销售日表数据的日期中较早的一天。利润率为同期毛利润合计除以销售额合计。无追踪起点、无数据、成本不全、销售额为零或无利润权限时，对应指标显示 —。真实零销量保留 0。切换周期不会修改打品判定、ACOS 或当前库存。

数据来自 mart_daily_sales_item_day，规则见[数据源决策](../data-sources/decisions/tracking-period-1230.md)。无新增表或迁移。
