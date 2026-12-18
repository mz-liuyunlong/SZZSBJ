> #403 更新：下文保留为历史设计记录。当前商品和仓储费页面采用 `build_production_gateway` 及受保护共享策略，不再使用本地文件、SSH、子服务器或自定义 Vite 插件。当前运行说明见 `frontend/dev/walmart-storage-fee-preview.md`。旧设计中的部署和迁移步骤不适用于本次变更。

# Walmart US 数据支撑平台数据源决策

- 调查基线：`f522075ec6f74fed8e4dbe438391089d981c01d8`（#400 合并后 main）
- 审计证据：负责人提供的 `WALMART_API_DELIVERY_CURRENT_20261207_V2.zip` 与 `WALMART_API_DELIVERY_STAGE_05_STATUS.zip`；历史数据包中的 `WALMART_PRODUCTS.json`、127 份脱敏官方 CSV/ZIP 归档及 API 实测响应
- 接口总体状态：`READY_FOR_PRP`（仅限本决策明确列出的已证实数据集；未证实能力排除在首期）
- Owner approval：负责人已明确批准“沃尔玛只做数据支撑”、复用现有系统、建立正式数据库和动态任务配置，并要求由 AI 预配置、页面仍可修改
- 广告：明确排除；不得新增 SEM/广告采集或读取广告报表

## 1. 前置调查

| 项目 | 调查结论 |
|---|---|
| 旧页面/当前本地页面 | 旧 `WalmartProductsPage` 使用 Vite `__local/walmart-products` SSH 快照；旧仓储费页面使用本地 snapshot API。两者仅作为 UI/字段参考，不是正式数据源 |
| 现有后端 | `data_pages` 已有 `dim_lingxing_stores`、`dim_walmart_listings`、`fact_walmart_listing_inventory_daily`、销售/订单/退款事实与 MART；`sku_detail` 有领星 SKU 身份、产品资料、包装资料；`walmart_monitor` 有独立监控 RAW/L3/MART；`wfs_fees` 有费用 RAW 文件、费用事实、核对及报表任务模型 |
| 写入方/来源边界 | `dim_walmart_listings` 与现有 Daily Sales 等是现存业务链路，禁止把新 Walmart 官方 API 值直接覆盖 Lingxing/既有业务字段。官方数据须有来源标识、RAW request ref 和观察时间；来源不同的事实不得混写 |
| 官方传输 | 复用 `app.integrations.walmart.unified_api`、reviewed contract registry、SCF V3 签名网关和 `walmart_scf` 审计/幂等账本；不自建 SSH/HTTP/Token 通道 |
| 同步治理 | 复用 `integration_sync` 的接口目录、配置、run/work item、RAW blob/request ref、parse job、lineage、锁、scheduler、#400 execution registry 和 `integration-control` 队列 |
| 历史来源 | 上传的历史 JSON/官方 CSV/ZIP 是一次性迁移证据，不作为线上运行时 fallback；真实业务数据不提交 Git |
| 短期策略 | 已验证的官方数据按 `REBUILD_SYNC`；已有历史文件按受控 `MIGRATE_ONCE`；已有新系统权威数据直接复用，不双写 |
| 长期策略 | Walmart 官方采集数据归新系统 ODS/标准化层/专用维度事实层；业务 API 只读 MART/READ MODEL，不查 RAW |

## 2. 身份粒度：禁止把同一 Item ID 的店铺字段合并覆盖

历史 `WALMART_PRODUCTS.json` 实测 3,713 条店铺 Listing 行、3,199 个不同 Item ID；501 个 Item ID 出现在多个店铺，共有 514 条重复店铺行。重复 Item ID 的 SKU、售价、Buy Box、履约类型、库存/状态、评分/评论数量等字段存在跨店差异。因此：

- 商品公共身份以美国站 `item_id` 为候选全局身份；仅存经一致性校验的 WPID/GTIN/UPC 等身份字段。
- 店铺 Listing 身份固定为 `source_account_ref + store_id + item_id`；MSKU、SKU 是属性/业务匹配键，不替代主身份。
- 所有卖家/店铺可变字段、报告观测、库存、价格、状态、Buy Box、评分、评论数量、履约规格均保留店铺粒度和观察时间，不得按 Item ID 直接覆盖。
- 当同一 Item ID 的公共身份字段冲突时保留冲突证据，不自动合并、不丢弃任一店铺行。

## 3. 数据集分类与首期边界

| 数据集 | 分类 | 首期处理 | 证据/限制 |
|---|---|---|---|
| 店铺身份 | 复用 `dim_lingxing_stores` + 现有受信任店铺映射 | 复用；检查九店映射和账号范围 | 不新增店铺维表；运行店铺范围从服务端配置取得 |
| Walmart Listing 当前资料（ITEM v6） | `REBUILD_SYNC` | 新增官方来源当前投影/快照；保留55字段原始 JSON 与重点 typed fields | 九店历史3,713行；不覆盖 `dim_walmart_listings` |
| 公共商品身份 | `REBUILD_SYNC` | 新增 `dim_walmart_products`，仅保存经验证稳定的身份字段及冲突状态 | 不把店铺可变字段写入公共主表 |
| 商品图片 | `REBUILD_SYNC` | 首期只保存 ITEM v6 已证实主图 URL；按店铺 Listing 记录 | 全部副图URL/顺序未证实，排除 |
| 商品属性/内容质量 | `REBUILD_SYNC` | 保存 CONTENT_QUALITY、LISTING_QUALITY 的店铺商品粒度观测/明细 | 历史9店数据存在；字段语义、报告版本和粒度需按报告契约保留 |
| Buy Box | `REBUILD_SYNC` | 保存 BUYBOX 已证实字段及快照 | 不能推断完整跟卖列表 |
| 库存 | 复用/扩展 | Walmart INVENTORY/WFS_INVENTORY_LOG 优先复用 `fact_walmart_listing_inventory_daily`，保留来源及报告观察时间 | FBM/WFS 与库存状态必须区分；不能把 WFS 库存当总可售 |
| WFS 仓储费 | 复用/扩展 | 复用 `raw_walmart_wfs_fee_files`、`fact_walmart_wfs_fee_lines`、核对表和现有 parser；扩展 parser/extra/reader，完整保留20个官方字段 | 已有人工报表与API历史对账证据；不新建重复费用事实表，不改变财务符号/归属/核对规则 |
| WFS配送/入库费用 | 现有系统权威来源优先 | 复用既有 WFS 费用/入库链路；仅在实际费用官方数据集和字段证据确认后扩展 | 不把报价、估算当实际收费；不改变财务公式 |
| ITEM_PERFORMANCE | `REBUILD_SYNC` | 新增按报告期间/店铺/Item 的官方表现事实 | 历史9店报告；明确期间窗口，不并入订单利润公式 |
| PROMO/DISCOUNT | `REBUILD_SYNC` | 作为商品促销数据保存，按店铺商品和有效期 | 报表类型/版本需逐项登记；不涉及广告 |
| SEARCH_INSIGHTS_PERF_REPORT / SQR_REPORT | `REBUILD_SYNC` | 独立搜索表现/搜索词事实 | 保留查询词、期间、店铺及指标来源，不推断缺失维度 |
| WFS_CUSTOMER_RETURNS | `REBUILD_SYNC` | 首期作为 WFS 退货数据集，受敏感字段规则保护 | 不替代 `fact_walmart_refund_items` 的财务退款口径 |
| WFS_INVENTORY_LOG | `REBUILD_SYNC` | 保存库存流水事实或与现有流水模型合并 | 55,127历史来源行有重叠可能，需幂等去重 |
| INVENTORY_RECOMMENDATIONS | `REBUILD_SYNC` | 保存官方建议快照，标注建议性质 | 不直接触发采购/补货动作 |
| 评论正文、完整评论明细 | `ARCHIVE_ONLY`/排除首期 | 不建表、不启任务 | 当前 Reviews API/RAP 不证明完整顾客评论正文 |
| 完整副图及排序 | `ARCHIVE_ONLY`/排除首期 | 不宣称支持 | 现有证据只有主图URL |
| 卖家申报包装长宽高重 | `ARCHIVE_ONLY`/排除首期 | 不从 WFS 实测值或领星商品尺寸推断 | 申报来源/权限/字段证据缺失 |
| 完整跟卖卖家列表 | `ARCHIVE_ONLY`/排除首期 | 不建表、不宣称支持 | BUYBOX 报告/Top-five webhook 不等于全部 offers |
| 广告/SEM | 排除 | 不建表、不注册任务、不采集 | 负责人明确禁止 |
| 未验证的官方 API 模式 | `ARCHIVE_ONLY` | 只保留接口目录/证据，不自动请求 | 40次探测含29有效数据、3个200无有效业务数据、8失败；不得将HTTP200无数据当成功 |

## 4. RAW/标准化/事实层规则

- 原始响应、报表 ZIP/CSV 进入现有 `ods_api_raw_blobs` / `ods_api_raw_request_refs`；请求元数据与执行记录复用 `gov_integration_sync_*`。
- 报表解析复用 `gov_parse_jobs`、`gov_data_lineage`；每个报告类型必须有独立 parser key/version、字段映射版本和DQ结果。
- 前端不得查 RAW；查询层读取官方当前投影和按需事实表。
- 原始报表字段必须保留原始名称/值/单位/币种/报告版本/期间/店铺/Item ID/MSKU/观察时间；ID一律字符串，金额 Decimal，时区保留原值并规范化。
- 缺失值必须区分未采集、接口不支持、源返回空、解析失败，不得补零或猜测。

## 5. 权限、店铺与数据安全

- 继续使用现有 IAM 页面权限和财务权限；不得为本功能增加超级管理员绕过或扩大店铺数据范围。
- 所有请求在服务端验证账号/店铺范围；不接受前端传入的任意店铺列表作为授权依据。
- SCF 凭证/Token 留在受保护云端；主服务器只使用既有签名网关身份。日志不写请求体、Token、签名或完整个人信息。
- 历史交付 ZIP 含真实业务数据，只用于受控导入；不得提交 Git、前端 public 或普通文档附件。

## 6. 负责人批准记录

负责人已在当前对话确认：沃尔玛模块仅提供数据支撑；采用现有系统基础设施；按已确认逻辑模型执行；任务中心增加平台 Tab/业务分组但保留原有详情/配置/弹框；同步配置保留动态数据库配置，由 AI 负责预置初始配置；本决策排除广告，并将未证实的四项 P0（完整副图、评论正文、卖家申报包装规格、完整跟卖列表）留待后续证据，不得猜测。

- 决定：批准已证实数据集进入 PRP/实现；未证实数据集排除首期。
- 迁移：以当前 main Alembic Head `20261207_0111_review_action_comment_only_for_reject` 为起点，候选下一迁移 `20261208_0112_walmart_data_foundation`；编码前重新核对 Head 与编号占用。
- 生产数据库、真实 API 调用、配置启用、历史数据写入和部署仍须单独执行门禁，不由本记录自动授权。
