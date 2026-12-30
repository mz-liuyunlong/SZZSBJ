# SP 广告组商品查询数据源决策
2026-12-30 Codex 调查。GET /api/ads/ad-groups/items 用于投放管理按组查商品。READY_FOR_PRP，无 NEED_OWNER_DECISION。复用现有来源无需单独批准，开发待 PRP 确认。
文件 docs/data-sources/decisions/ads-group-items-decision.md。后续 [PRP](../../../PRPs/ads-group-items.md)。

|前置调查项|证据与结论|
|---|---|
|旧页面|新系统 DeliveryManagementTab.tsx 使用 adsCampaignMockData，旧系统不涉及|
|旧 API|现有模拟列表无真实查询接口|
|旧接口文件位置|不适用，前端位于 frontend/src/pages/ads/campaigns/tabs|
|读取表|下表两项，排除空的 biz_walmart_ad_item_current|
|表写入方|backend/app/modules/new_products/sku_ad_foundation_projection.py 及 integration_sync/data_pages_real_sync.py|
|cron / 脚本 / 外部 API|docs/runbooks/walmart-ads-daily-sync.md 的领星 SP 同步|
|人工写库入口|不依赖人工数据|
|外部平台重新获取可能性|已有同步可刷新，页面不请求领星|
|少量配置数据可行性|多对多动态关系，不手填|
|短期策略|读取现有投影，按组汇总|
|长期策略|沿用同步，若切换来源需重新核对覆盖|

|数据集|用途|权威来源|分类|短期|长期|切换点|需确认|
|---|---|---|---|---|---|---|---|
|组、活动、商品|最近同步到的 SP 关联|dwd_walmart_ad_item_config_ext|REBUILD_SYNC|sponsoredProducts|沿用|来源变更重审|无|
|店铺|数据范围|fact_walmart_ad_item_sp_daily|REBUILD_SYNC|按同源账号、广告主、活动、组、广告商品和商品精确匹配最新 SP 日报|沿用|冲突归属按未知处理|无|

12 月 29 日生产只读汇总显示 7697 条关联、7331 组，106 条缺店铺。以配置为主，禁止用广告活动级汇总推断组归属。先按账号和店铺授权，再聚合。归属未知仅允许全部数据权限查看，标记未匹配。不得通过名称猜测、跨账号拼接、读取 RAW 或旧库。配置是最近观察记录，不能保证平台实时状态。遵循 database-layering-standard 和 field-standardization-standard，item_id 全程字符串。
