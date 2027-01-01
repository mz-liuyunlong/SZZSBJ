# 投放管理数据来源

列表和详情要求 page:ads:campaigns:view 和对应数据范围。按来源账号、广告主和店铺隔离。普通用户仅查询已确认映射。业务超管可查看符合条件的歧义账号，未确认归属不写回店铺。负责人按商品关联去重，存在有效负责人时去除多余的未匹配标记。

- SP 配置由服务器独立分页查询 queryCampaignSpList，查询日为洛杉矶前两天。按广告主检查分页和身份，空响应不删除已有配置。复用商品 SP 留存参数建立独立策略，原始数据保存在 ods_api_raw_blobs，配置和覆盖记录分别使用 biz_ads_campaign_config、gov_ads_delivery_coverage。当前预算、日期和竞价策略不随历史日期回溯。缺少结束时间、总预算时保持为空。配置不回写旧目录。
- 依据 gov_walmart_ad_daily_coverage 已发布的 USD 商品日报，从 fact_walmart_ad_item_sp_daily 按业务日、来源、广告主、类型和活动汇总到 mart_ads_campaign_daily。商品配置来自 dwd_walmart_ad_item_config_ext。商品日报可提供基础活动信息，不能推算每日预算。不同层级的花费不相加，比率按合计计算。
- 列表优先读取对应发布批次的活动汇总。没有匹配批次时回查商品日报。当天尚未发布时仅展示可用活动信息，保留空指标。尚未部署 0158 时走旧表查询。详情继续使用商品级来源，包括 fact_walmart_ad_item_sp_daily_ext 和 dim_walmart_listings。
- 不发起广告平台写入，不安装调度，不额外采集关键词、否定词、广告位或搜索词。执行顺序见 PRPs/ads-campaigns-read.md。
