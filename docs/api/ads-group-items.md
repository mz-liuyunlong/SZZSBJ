# 广告组商品 ID
GET /api/ads/ad-groups/items，登录后需 page:ads:campaigns:view。账号与店铺须由同一页面角色授权，并受个人限制。无法匹配店铺时仅全来源全店可见。系统认定的超级管理员按全范围读取。
可选 group（名称或组号包含，最长256）、item_id（精确字符串，最长128）、store_id（最长128，未匹配为 __unknown__）、page（默认1）、page_size（默认20，1至100）。
统一响应 success/data/error/meta/request_id。data.stores 为授权店铺选项 id/name，total 为筛选后组数，rows 按最近观测倒序及复合组键稳定分页。每行含 source_account_ref、advertiser_id、campaign_id、ad_group_id、campaign_name、ad_group_name、stores、item_ids、observed_at。item_ids 为去重字符串数组，元素数即商品数。按商品搜索保留当前范围同组全部商品。未认证401、无权限403 FORBIDDEN、参数不合法422，服务故障按统一异常处理。
[数据来源及归属](../data-sources/decisions/ads-group-items-decision.md)。同步配置不等于当前仍在投放。不调用外部平台，不写业务数据。记录标准请求日志。回滚撤销本 PR。
