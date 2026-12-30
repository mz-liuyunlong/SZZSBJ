# Listing 跨店跟卖 · READY_FOR_PRP
v1，依据负责人确认的原型和单商品两阶段验证。页面 ID 是 mart_listing_management_current.id。按账号、店铺、item_id 关联 dim_walmart_listings，取 GTIN、主图、品牌、标题，按同账号 SKU 关联 dwd_lingxing_sku_product_info_current 取毛重 g、长宽高 cm。售价沿用页面有效 USD 在售价，用户确认后独立。dim_lingxing_stores 仅取授权同步店铺并交叉核对网关映射。沃尔玛 V3 回读决定远端状态。缺失、冲突或多义不猜测。ops_listing_matches 仅存操作状态，不生成 Listing。无 RAW、旧库或财务写入。

尺寸按整套选择。优先用产品管理的包装长宽高，缺项或非正值时改用完整产品长宽高，不拼接或用外箱尺寸。两套都不全时在跟卖记录提示补充。每条边用厘米除以 2.54，统一截断至小数点后 1 位，不四舍五入。换算为 0 时停止并提示核实。毛重换算不变。
