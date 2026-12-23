# ADS 账单采集和查询数据源决策草案

2026-12-23 · 架构师 · docs/data-sources/decisions/ads-billing-decision.md
目标能力为采集结果入库、账单列表、明细和店铺列表。method/path 待独立接口 PRP。
接口总体状态：BLOCKED_BY_OWNER_DECISION。包含 NEED_OWNER_DECISION，部分已确认。关联 [产品 PRP](../../../PRPs/ads-billing.md)。

## 前置调查

|项目|证据与结论|
|---|---|
|旧页面|新入口，用户指定 Walmart Payment Activity，现有 SemBillingPage.tsx 使用 SEM 扣费和返还，不能混入|
|旧 API|不适用，未要求迁移旧系统，现有 SEM billing-history 与本次发票粒度不同|
|旧接口文件位置|不适用，不依赖或读取 old-system。新系统参考 backend/app/modules/sem_ads/models.py|
|读取表|新系统候选 dim_walmart_advertisers，backend/app/modules/data_pages/models.py 约束 source_account_ref + advertiser_id，store_id 可空。未查库|
|表写入方|维表由现有系统维护，本功能只读。新增账单事实只由服务端发布事务写入|
|cron / 脚本 / 外部 API|Windows 的 run_billing_full_flow.py 第 563–795 行读取 transactions、逐单 details，首期跳过 exportpdf，当前调度未知。浏览器会话接口稳定性和使用授权需核实|
|人工写库入口|无需求，禁止 Windows 直接写库|
|外部重新获取|本地存在导出样本，需有效会话，未在线验证分页、历史跨度和可重取性|
|少量配置|允许设备绑定及经审核的站点币种映射，不手填交易金额|
|短期|单个获准广告账号，先离线演练，再用专用执行端采集|
|长期|逐账户推广。如有授权且字段等价的官方途径，双源只读核对后单独审批切换|

## 数据集归属

|数据集|当前权威与用途|分类|短期 → 长期及切换条件|确认|
|---|---|---|---|---|
|账单与活动|Walmart Billing 列表和详情，供展示|REBUILD_SYNC|紫鸟采集 → 同口径授权来源验证通过才切换|确认采集范围|
|店铺、站点、币种|业务映射与币种已确认，系统 ID 和站点待核实|NEED_OWNER_DECISION|先核实系统账号唯一绑定及站点 → 映射获批后改为既有主数据引用|是|
|店铺列表和中文名|dim_lingxing_stores 经 store_names 读取，复用已有领星同步|REBUILD_SYNC|权限范围内按 store_id 查询，名称缺失显示 ID 和「店铺维表无此店」，仅有编码时保留编码并提示中文名待完善。禁止用紫鸟备注回填|核实维表读值|
|任务、绑定、回执|本系统任务中心与集成配置|NEW_SYSTEM_OWNED|受权配置和审计 → 撤销绑定终止领任务，保留历史|专机已确认|
|脱敏快照|采集白名单字段，供复核|ARCHIVE_ONLY|按批准期限保留后清除，在线页面不用 RAW|确认保留期限|

## 血缘与核对

以下交易字段按每次成功发布更新，来源采集时间与系统发布时间独立记录，写入方均为服务端 integration_sync 发布器。币种统一取已验证账户站点，禁止猜测。金额均为原币，无换汇。日期保留平台日期，查询窗口用 Walmart 洛杉矶业务日，时间戳存 UTC，台北展示。

|展示字段|源字段 → 标准字段|转换及风险|
|---|---|---|
|店铺|dim_walmart_advertisers.store_id → dim_lingxing_stores.store_name|系统统一入口 backend/app/modules/data_pages/store_names.py。中文名与编码共同展示，编码来自已验证的绑定，避免重复拼接。按 ID 过滤，不以名称关联；随维表刷新|
|账号、账单号|items[].advertiserId / invoiceId → advertiser_id / invoice_id|标识转文本，详情 id 须相同，禁止按账期合并|
|交易日、账期|transactionDate / billingPeriod → transaction_date / period_start / period_end|严格解析两个日期，含首尾日，不能用交易日代替投放日|
|支付信息|paymentStatus / paymentMethod / creditsApplied / billType / disputed / postingType → 对应 snake_case|保留原码，未知显示待识别。卡尾仅本地脱敏后传，禁止上传 paymentInstrument|
|账单金额|transactionAmount → amount|直接取源值，筛选合计按币种分别 SUM，不从活动行求账单金额|
|金额分解|详情 totalDeliveryAmount / creditAmount / netBillableAmount / taxAmount → 对应 snake_case|本批核对投放减抵扣等于净额，净额加税等于账单额。不同票种须另验|
|活动|campaignInfo[].campaignId / campaignName / sourceSystem / sourceSystemId → 对应 snake_case|保留同活动多行，禁止按位置拼 invoiceDetailsList|
|收费、花费|campaignAdSpendWithFees → charge，campaignAdSpend → ad_spend|按单 SUM(charge) 对 total_delivery_amount，禁止二者相加|

## 结论和批准

只读复核 D:/ziniao_downloads 下 payment_activity_raw.json、invoice_details_json 的活动数组。56 张、2,664 行、收费 78,829.06、抵扣 5.89、账单 78,823.17，逐单三项等式通过。负责人确认广告主 497124 对应 CN2501、币种 USD，设备专用于采集。total 为 0 但 items 有 56 条，不能证明历史完整。未接触生产库或调用平台。无双写，无旧库过渡。源文件中的敏感字段禁止入库。

2026-12-23 负责人已确认账号映射、币种与专用采集机。仍需核实系统店铺 ID、站点及账号授权范围，落实中文名来源与脱敏快照留存。审批人、日期、范围及证据待填。完成后更新分类，复核无阻塞再转 READY_FOR_PRP，随后单独提交接口 PRP。禁止据此开发。
## CN2501 本机试点决策（优先于上方通用调查）

2026-12-23 负责人已确认 CN2501、497124、USD、单台专用 Windows、一次登录态只读采集、本机隔离 PostgreSQL 和队列。紫鸟列表中该环境平台为沃尔玛全球，中文展示名掌上便捷。正式库未授权，隔离库两张维表为空。仅本机用带 pilot 前缀的店铺 ID 和合成维表行验证 store_names，不能从该 ID 反推正式 ID。只保留核对必须的白名单字段，不留原始会话和原报文。无 PDF，无其他账号，无生产。
本机接口总体状态：READY_FOR_PRP。账号和币种绑定归 NEW_SYSTEM_OWNED，获批试点配置为唯一来源，测试名称经维表读取；交易和活动沿用 REBUILD_SYNC；无未决的本机数据集。正式环境仍 BLOCKED_BY_OWNER_DECISION，需另行核定真实维表 ID 与留存。接口见 PRPs/ads-billing-cn2501.md。

## 12 月 23 日增补 · 八店两日观察数据源决策

本机临时试点采用 Windows 已验证的 batch_download_all_stores.py 的单店启动、导航、登录与账单读函数。仅以 by_store 已完成导出中 8 个店铺编码和广告主白名单为来源，用已保存浏览器标识本地比对，禁止上传浏览器凭据。按列表原值保留 transactionAmount、paymentStatus，独立保留明细 netBillableAmount、totalDeliveryAmount、creditAmount、taxAmount。空 creditAmount 仅在明细总额等于净额时按零核算，原始文件保留。允许列表金额等于含税净额或含税抵扣前金额，禁止将其汇总为实付。平台状态原值保留，非 PAID 不计入实付。其他差异整店拒绝。仅复用本机试点表，不新增业务 API、生产映射及权限。结论 READY_FOR_PRP，仅限此次两日观察。

## 正式八店来源决策（2026-12-23 负责人已确认，取代前述单店限制中的查询及导入部分）

正式店铺主键只使用生产 dim_lingxing_stores 的 primary 来源、Walmart 平台、店铺编码前缀唯一匹配的 store_id。禁止按文件夹名或 pilot 主键写生产。每店单独 ads:店铺编码 来源范围，读取需 page:ads:billing:view 和相应来源权限。仅保存允许字段与历史版本，不存支付工具、登录凭据、PDF 和原始响应。未知店铺、广告主错配、维表不唯一、币种及金额不符拒绝入库。沿用现有账单表。通过 SSH 上受控一次性导入进程处理核验后的批次，不开放生产设备接口。状态 READY_FOR_PRP。正式写入仍以负责人完成合并和部署、核对版本与逐店映射为前提。

## 2026-12-23 八店广告币种校正

负责人确认现有八个 Walmart 广告账户的账单均为 USD。按店铺编码与广告主 ID 绑定校验美元批次及明细。领星店铺币种仅为主数据属性，不作为广告账单币种或换汇依据。保留正式店铺唯一匹配、金额核对和来源权限。
