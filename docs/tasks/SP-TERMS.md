# 领星 SP 搜索词工作台

开发验收稿，基于 312af2a。

## 数据来源与操作

广告 → 搜索词支持按美国业务日、自动或手动、出单状态查看明细和汇总，从搜索词打开跨店来源及日趋势。页面刷新重读已同步数据。手动词采用标准化文本等值比较。店铺、广告主和业务日缺少关键词证据时保留待同步状态。加词或否词只登记处理任务，运营在领星完成后再人工确认。

来源沿用 #329 的三个领星只读端点。复用现有广告主和店铺维表、任务中心与 RAW 保存。独立任务 walmartSpSearchTermList 调用 queryCampaignSpList、reportSearchImpressionSpList、reportKeywordSpList，保留零订单行和 14 天归因。三个目录项默认关闭，活动与关键词是依赖项。上线前在隔离 PostgreSQL 验证迁移 0158、按现有流程登记接口并核验三项读取授权，核对单店、跨店、分页完整性和重复执行。同一账号同一天的写入在事务内完成。失败回滚，不触发商品广告费用发布、每日销售或利润重算。

## API 和验收

GET /api/ads/search-terms 提供明细，子路径 /summary、/aggregates、/trends、/actions 分别为统计、汇总、趋势和人工任务。时间范围参数为 start_date 与 end_date。读取要求 page:ads:search-terms:view。POST /actions 和 PATCH /actions/{action_id}/complete 另需 action:ads:search-terms:manage-actions。账号和店铺均受限，未授权返回 403，重复确认返回 409。操作事件保存在 ops_ads_search_term_action_events。无广告写入。

复用 PageShell、Ant Design 表格和抽屉。新事实表为 fact_walmart_ad_search_term_daily、fact_walmart_keyword_sp_daily。回退先停独立任务，再回退应用，保留表和人工处理历史。禁止未经备份降级删表。
