# 独立站商品手工改价权限

既有 `PUT /api/woocommerce/products/{store_id}/{product_id}/price`：
- 动作权限 `action:products:product-management:edit-woo-price`（角色管理 → 产品 → 产品管理 → 功能权限 → 修改独立站商品价格），风险 high。
- 非超级管理员须同时拥有目标独立站 UUID 对应的 IAM store 数据范围；用户级同类型范围覆盖角色范围。无范围、仅有 Walmart ID、错误 UUID 或无动作权限均不得写入。store=* 表示显式全部店铺范围；仅超级管理员能授予通配符。
- 未登录 401；缺动作权限 403 FORBIDDEN；店铺范围不足 403 DATA_SCOPE_DENIED。在获取远端密钥及修改前校验。
- 原请求 price / expected_price / currency、旧价并发校验、USD 限制、远端回读、审计及不自动重试行为保持不变。
- 既有 GET /api/woocommerce/products 每行新增 canEditPrice（布尔，仅表示当前动作及店铺范围授权）。目录读取仍保持登录可读，不改变既有过滤/分页/Listing 映射。客户端缺失或 false 时不显示编辑按钮，PUT 仍独立鉴权。
- 刊登规则写入、刊登记录、店铺凭证配置均不改变。无新业务 API、表或外部接口。
