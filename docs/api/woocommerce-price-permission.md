# 独立站商品手工改价权限

既有 `PUT /api/woocommerce/products/{store_id}/{product_id}/price`：

- 复用产品管理「重算定价」现有动作权限 `action:products:product-management:recalculate-pricing`，超级管理员通配符仍有效。不新增权限键、权限记录、迁移或角色授权。
- 已有该动作权限的账号可以修改独立站目录内满足原改价条件的商品，不另设独立站 UUID 数据范围；仅登录、页面查看或其他动作权限不允许写入。此动作同时保留原有产品定价重算能力，并非独立站专属权限。
- 未登录 401；缺动作权限 403 FORBIDDEN。在获取远端密钥及修改前校验。
- 原请求 price / expected_price / currency、旧价并发校验、USD 限制、远端回读、审计及不自动重试行为保持不变。
- 既有 GET /api/woocommerce/products 每行新增 canEditPrice（布尔，表示当前登录用户的动作权限）。目录读取仍保持登录可读，不改变既有过滤、分页和 Listing 映射。客户端缺失或 false 时不显示编辑按钮，PUT 始终独立鉴权。
- 刊登规则写入、刊登记录、店铺凭证配置均不改变。无新业务 API、表或外部接口。
