# WooCommerce 自动上架（八站全覆盖）

既有 GET/PUT /api/woocommerce/products/rules；规则写入仅超级管理员。price_mode=fixed, price_markup=2, auto_publish_enabled=true 为首次注册默认值；保留原始与百分比模式及既有配置。

GET /api/woocommerce/products/publish-records?page=1&page_size=50：超级管理员，只读本地刊登声明，返回 total/items；claim_id（UUID，声明唯一键）、item_id、state、retail_price（USD）、error_code、woo_product_id、updated_at（时区时间）、store_url（旧未指定站点 REVIEW 可为空）、attempt_count、recovery_count。按更新时间和 claim_id 稳定分页。每个 Item ID + 站点单独记录，旧未指定站点 REVIEW 历史仍可读取。PREPARED 为尚未发送，SUBMITTING 为可能已发送，UNKNOWN 不允许自动重新 POST；远端已确认而入库未完成仅恢复入库。

任务中心使用 woocommerce/woocommerceAutoPublish，系统账户 system:woo-auto-publish；全局管理员权限和既有执行权限，禁止回填，手动及每日 UTC 06:00 调度共享执行器。工作项 scope_key 为 host:item_id，WOO_PUBLISH_SITE_PLAN 事件 safe_details.site_pair_counts 为完整计划按状态统计，不是最终远端覆盖率。4 小时工作预算耗尽时标记 WOO_PUBLISH_BACKLOG_REMAINING。既有 woocommerceProducts 仍为站点只读同步；不修改其接口和权限。
