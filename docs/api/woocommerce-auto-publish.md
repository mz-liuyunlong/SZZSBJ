# WooCommerce 自动上架
现有 GET/PUT /api/woocommerce/products/rules；规则写入仅超级管理员。price_mode=fixed, price_markup=2, auto_publish_enabled=true；保留原始与百分比模式。GET /api/woocommerce/products/publish-records? page=1&page_size=50（查询参数无空格），超级管理员，返回 total/items，字段 item_id、state、retail_price（USD）、error_code、woo_product_id、updated_at、store_url。只读本地状态。
任务中心使用 woocommerce/woocommerceAutoPublish，系统账户 system:woo-auto-publish；全局管理员权限和既有执行权限，禁止回填，手动及定时共享执行器。未知状态只读取，不重复创建。
