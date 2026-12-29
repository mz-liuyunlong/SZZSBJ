# 品牌双站配置与 Shopify 商品上架数据源决策

- 调查日期：2026-12-29，Codex，main 2e74a76。
- 接口总体状态：READY_FOR_PRP
- 是否包含 NEED_OWNER_DECISION：否
- 负责人批准状态：双站归属及正式售价已确认，实施方案已确认，仅开发、测试和提交 PR。
- 目标：系统配置的 Shopify 店铺读写、测试及异步商品同步和上架。见 [方案](../../../PRPs/shopify-brand-publish.md)。

## 前置调查

| 项目 | 证据和结论 |
|---|---|
| 旧页面 | 现有 SystemConfigPage.tsx 的 integrations 只挂载 WooCommerceIntegrationPanel；无 Shopify 页。旧系统不参与。 |
| 旧 API / 接口文件 | backend/app/modules/woocommerce_config/router.py 提供 /api/system-config/woocommerce/stores；无原生 Shopify 路由。 |
| 读取表 | sys_woocommerce_stores、mart_listing_management_current、gov_integration_sync_runs。见 woocommerce-auto-publish-decision.md 和 auto_publish_repository.py。 |
| 写入方 | Woo 配置服务及领星 Listing 同步链路各自维护。新任务不反写 Listing。 |
| cron / 脚本 / 外部 API | 原任务中心调度 Woo。历史 V1–V3 临时程序已结束，验收记录显示 Shopify 1852 个在线商品。运行时不依赖这些文件。 |
| 人工写库入口 | 无直接写库需求，配置由有权限的管理员经后端维护。 |
| 外部重新获取 | 两个平台分别分页回读，连接测试只做身份和权限探测。 |
| 少量配置数据 | 两条不同平台的连接关系，独立凭据和开关。 |
| 短期和长期 | 统一使用 PostgreSQL 配置、领星读模型、平台独立任务及映射。首次只读对账后显式开启。无旧库或临时双写。 |

## 数据集、血缘与责任

| 数据集 / 粒度 | 分类 | 权威字段与标准化 | 写入和使用 |
|---|---|---|---|
| 品牌与平台站点 L7 / L6 | NEW_SYSTEM_OWNED | brand_key + provider 绑定内部 store_id；核验远端 shop GID，域名可改且重测，不能用品牌作唯一站点 | 配置服务版本化写，前端读脱敏视图，任务按版本复核 |
| 领星账号、店铺、Item ID 的 Listing L9 | REBUILD_SYNC | 现有 mart 的 item_id、msku、local_sku 分开保存。sale_price_amount + 2，sale_price_currency_code 必须 USD，Decimal 半入至分，库存只用于优选 | 领星任务写，发布服务读。最新一次同步成功且不超过24小时，未完成或过期不创建 |
| 目标商品和变体 L0 → L2 → L6/L7 | REBUILD_SYNC | Shopify Product.id、Variant.id、sku、handle、tags、status、publishedOnPublication、media、price 和 Woo 商品标识按平台分开；主键保存为文本 | 后台同步写去敏证据及映射，页面读本地；每次写前实时复查，任一页不完整禁止该站新增 |
| 发布声明与操作记录 L11/L12 | NEW_SYSTEM_OWNED | provider、store_id、item_id、请求标记、结果、错误码、操作者和时间；UTC 存储，页面 Asia/Taipei | 平台独立执行器写，任务中心读；未知提交只回查。保留审计，禁用不删历史 |
| 一次性历史脚本、CSV 和 Excel | ARCHIVE_ONLY | 仅为验收背景，不导入密钥或作为商品来源 | 线上不依赖，不回放历史批次 |

空 SKU、标题相似或多候选只提供冲突证据。图片、标题沿用正式 Listing 与有效监控结果。权限沿用现有配置和任务授权，凭据加密、日志不含令牌。停用目标可回退，映射可从平台重建，未决声明须保留。调查仅依据仓库和用户提供的验收输出，无生产读写。

### 独立站商品表格

Shopify 同步读取 vendor、createdAt、publishedAt、descriptionHtml、全部媒体页及变体页，保存变体图、库存跟踪、数量、库存策略、可售状态和对比价。沿用 dim_shopify_products.snapshot，商品描述按页读取并转纯文本。完整描述接口仅查当前授权店铺的最近完整快照。

本地只读匹配使用 biz_shopify_publish_items 的已验证声明、商品标记和 dim_walmart_listings。按来源账号、店铺、商品 ID 对齐 mart_listing_management_current，复用 Woo 的监控成交价和划线价优先级。多候选不猜测，多个店铺的同一商品 ID 保留各自来源。筛选和搜索在来源权限过滤之后执行。页面读不请求外部平台。
