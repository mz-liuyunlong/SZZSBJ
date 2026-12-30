# Listing 跨店跟卖 · READY_FOR_PRP
v1，依据负责人确认的原型和单商品两阶段验证。页面 ID 是 mart_listing_management_current.id。按账号、店铺、item_id 关联 dim_walmart_listings，取 GTIN、主图、品牌、标题，按同账号 SKU 关联 dwd_lingxing_sku_product_info_current 取毛重 g、长宽高 cm。售价沿用页面有效 USD 在售价，用户确认后独立。dim_lingxing_stores 仅取授权同步店铺并交叉核对网关映射。沃尔玛 V3 回读决定远端状态。缺失、冲突或多义不猜测。ops_listing_matches 仅存操作状态，不生成 Listing。无 RAW、旧库或财务写入。
