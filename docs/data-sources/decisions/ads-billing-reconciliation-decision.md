# ADS 对账读取接口数据源决策

接口总体状态为 READY_FOR_PRP，负责人已确认实现范围。沿用已批准的 ads-billing-decision 和 fin-wpa-1222 来源，不增加采集。以 e26b7bbb 为基准。旧系统页面、API、文件、库及人工写库均不适用，无旧系统依赖。现有新系统入口为 ADS 账单与结算利润。后端入口分别位于 ads_billing/router.py 和 settlement_profit/store_month/router.py。

|数据集与分类|权威字段及写入方|读取和限制|
|---|---|---|
|ADS 已同步 REBUILD_SYNC|受控 store_import 发布的 L8 fact_ads_billing_invoices 和 fact_ads_billing_invoice_items|按当前版本 ID 取账头和明细。历史版本、试点和跨店数据排除。|
|正式身份 NEW_SYSTEM_OWNED|L7 dim_lingxing_stores 由领星维表同步维护，广告主绑定沿用 ADVERTISERS|必须同时匹配 primary、Walmart、正式店铺 ID、店铺编码、广告主和 ads 来源。八店广告币种固定 USD，不换汇。|
|结算扣款 REBUILD_SYNC|既有领星同步 ods_lingxing_walmart_bill_lines 的有效 USD 流水，复用结算模块清洗规则。L9 mart_walmart_bill_periods 的 walmart_account_rows 提供平台扣款周期与完整性|扣款取 Walmart Product Advertising，返还取 Walmart Product Advertising Credits。按同店、report_key、入账日及有符号金额核验来源一致性。两份证据只计一笔。原始分页不全时仅能证明已见行。|
|消耗 REBUILD_SYNC|现有广告同步 L8 fact_walmart_ad_item_sp_daily、gov_walmart_ad_daily_coverage|沿用 read_ads 发布、覆盖、归店核验，按洛杉矶业务日取 SP/SB/SV。SEM 独立。广告主合计不能直接记到店。|
|对账结果 NEW_SYSTEM_OWNED|L9 请求时计算，含规则版本和证据时间|只读，暂不落库。L12 复用请求审计。无银行流水，信用卡实际付款未知。|

短期和长期均读新系统已同步数据。页面不启动外调、补拉、定时任务或修改采集配置。配置只复用已确认绑定。禁止从金额猜测交易关联或用旧库兜底。保留来源键、业务日期、原始符号、USD、覆盖状态，金额 numeric(18,4) 用 Decimal，接口十进制字符串。缺数、无归属、重叠及来源冲突分别标记，不能当作零。原始 JSON、支付工具和无权店铺信息不返回。

## 2026-12-24 已确认的抵扣金组合核对

沿用以上真源与权限。只在同店 USD、同报表、同入账日、平台原始起止日相同，正向返还与负向扣款在两端都唯一且平台报表完整时组合。账单抵扣金额必须等于返还，含税原额、净额均须一致。保留有符号原值与候选关系，不影响结算利润、财务审核、核销或同步。查询只对已选来源页按日期及 blob 缩小观察记录读取范围。
