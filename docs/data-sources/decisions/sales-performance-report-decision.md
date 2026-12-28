# ALERT-03A 运营业绩报表数据源决策

2026-12-25 后端工程师复核。GET /api/sales/performance-report。接口总体状态：READY_FOR_PRP。是否包含 NEED_OWNER_DECISION：否。按本次派单传达的负责人及架构师结论，只复用订单利润现有 USD 数据。原跨币折算调查已移出范围，无需决定外币汇率方向或重算源利润。关联 PRPs/alert-03a.md。

## 美元读取边界

integration_sync/data_pages_business_rules_v2.py 写入日行，销售、订单利润、广告与 SEM 分别使用 sales_currency_code、gross_profit_currency_code、ad_spend_currency_code。利润和广告写入标记 USD，按负责人确认直接读取；不依据销售币种推算费用币种。data_pages/order_profit_range_aggregation.py 的范围读取和汇总为金额依据。无外币换算，无汇率依赖，不修改源页面。

仅已授权且符合筛选的可见指标参与质量判断。逐项保留 USD，其他币种及未知单位不贡献金额，异常仅提示。利润金额与单位同时缺失时沿用 ALERT-02 销售币种缺项规则。两期均无适用美元行时仅返回空列表和适用提示。数据集、权威写入及留存如下。

|前置调查项|证据与结论|
|---|---|
|旧页面|不适用，新增报表，仅对齐新系统订单利润|
|旧 API|不适用，参照 GET /api/sales/order-profit|
|旧接口文件位置|不适用，无旧系统依赖。新系统 data_pages/order_profit_range_aggregation.py|
|读取表|下表所列，沿用 data-pages-daily-sales-listing-order-profit-decision.md 及实际范围服务|
|表写入方|integration_sync/data_pages_business_rules_v2.py、商品同步、operation_logs/router.py、IAM|
|cron / 脚本 / 外部 API|仅消费已落库结果，不触发刷新|
|人工写库入口|现有角色和负责人映射管理有审计，报表无写入|
|外部平台重新获取可能性|平台无本系统利润与人员授权，不适用|
|少量配置数据可行性|仅复用现有映射，配置不能替代交易|
|短期策略|按授权读取相邻两期日行|
|长期策略|继续沿用订单利润，若换源须重新决策及逐币对账|

|数据集及用途|权威来源|分类|短期及长期策略|切换点|需确认|
|---|---|---|---|---|---|
|金额、维度、趋势|L9 mart_daily_sales_item_day|NEW_SYSTEM_OWNED|复用日粒度聚合|范围服务更换时复核|否|
|SKU 负责人识别|L6 dwd_lingxing_sku_identity_index、products、dwd_lingxing_sku_product_info_current|NEW_SYSTEM_OWNED|复用 product_management/daily_sales_costs.py 别名及 owner_ref 生成规则|身份模型变更重审|否|
|访问控制|L6 ops_lingxing_owner_user_mappings、IAM RBAC、账号注册表|NEW_SYSTEM_OWNED|只读已绑定 UID 与有效授权|权限变更按请求生效|否|

|字段|源字段与转换|时间、单位、新鲜度、风险|
|---|---|---|
|sales / order_profit / ads / sem / ads_including_sem / margin_pct|上表日行 sales_amount、gross_profit_amount、ad_spend_amount、sem_ad_spend_amount，广告合计为两项之和，百分比取页面 gross_margin|LA business_date_la，按各自 currency_code 仅取 USD，无换汇。随既有日表计算更新，延迟不补造，缺项见契约|
|排名及选项|store_id、owner_ref 当日标签，使用 local_sku 校验账号下当前唯一 UID 和 app_user_id|随日行及当前绑定变化，历史标签冲突拒绝普通用户访问，全部权限按标签分组|
|环比及提示|美元两期差额、cost_status、空值计数|无跨币相加，计数按行，非实时|

仅请求内聚合。既有写入审计、保留及回滚规则不变，撤销读路由即可回退。无 RAW、旧库、双写、外部重抓或新持久化。
