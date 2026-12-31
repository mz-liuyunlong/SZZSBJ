# ADS 账单绑定来源补充

已确认 · READY_FOR_PRP。沿用 [账单来源](ads-billing-decision.md)。仅新系统。店铺身份使用 primary 的 dim_lingxing_stores.store_id，广告主按 biz_walmart_ad_account_store_mapping 的 confirmed 记录及 dim_walmart_advertisers 交叉校验。配置为允许范围，不能授权。字符串标识不转换，冲突拒绝，历史账单沿用原始归属。无新表、字段、外部调用和历史回填。
