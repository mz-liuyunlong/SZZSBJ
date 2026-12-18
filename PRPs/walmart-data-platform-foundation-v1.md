> #403 更新：下文保留为历史设计记录。当前商品和仓储费页面采用 `build_production_gateway` 及受保护共享策略，不再使用本地文件、SSH、子服务器或自定义 Vite 插件。当前运行说明见 `frontend/dev/walmart-storage-fee-preview.md`。旧设计中的部署和迁移步骤不适用于本次变更。

# Walmart US 数据支撑平台 V1 — PRP

- 状态：`approved_for_implementation`（按负责人当前对话批准范围；不等于生产授权）
- 基线：`f522075ec6f74fed8e4dbe438391089d981c01d8`（#400 已合并、CI 16/16通过）
- 分支：`feat/walmart-data-foundation-20261208`
- 迁移基线：`20261207_0111_review_action_comment_only_for_reject`；候选新迁移 `20261208_0112_walmart_data_foundation`，实现前重新核验单 Head 与编号占用
- 主执行角色：Backend Engineer；Frontend Engineer 仅按批准 UI 范围接入
- 业务定位：沃尔玛仅作为 SZZSBJ 的数据支撑中心，不做卖家运营管理/审批/编辑系统
- 数据源决策：`docs/data-sources/decisions/walmart-data-platform-foundation-decision.md`

## 1. Goal

建立正式 Walmart 数据底座：将已有9店历史 ITEM v6 与官方 CSV/ZIP 数据受控入库；接入已验证的只读官方数据采集；通过现有 Integration Sync、#400 统一执行租约/心跳/异常回写、SCF V3 网关、RAW/lineage/DQ 和动态任务配置运行；将本地 Vite SSH 与仓储费 Snapshot 读取替换为正式 FastAPI/PostgreSQL 查询；产品大表与仓储费页面统一服务端分页、筛选、排序和导出；为其他 SZZSBJ 模块提供可复用的数据读取服务。

## 2. Scope

### In scope

- [ ] 建立公共商品身份与店铺 Listing 官方数据分离模型；禁止跨店覆盖。
- [ ] 复用现有 `dim_lingxing_stores`、`dim_walmart_listings`（身份/既有业务值，不覆盖来源）、`fact_walmart_listing_inventory_daily`、销售/订单/退款事实、SKU身份资料、WFS费用事实、RAW/lineage、任务中心等。
- [ ] 新增最小官方来源模型：`dim_walmart_products`（仅公共身份字段）、`dim_walmart_listing_official_current`（店铺粒度55字段官方当前投影及source JSON）、`fact_walmart_listing_source_snapshots`（店铺/Item/报告/期间/观察时间粒度的报告事实/快照）、必要的 typed report tables 仅在查询/唯一性需要时增加。
- [ ] ITEM v6、BUYBOX、CONTENT_QUALITY、INVENTORY、INVENTORY_RECOMMENDATIONS、ITEM_PERFORMANCE、LISTING_QUALITY、PROMO、DISCOUNT、SEARCH_INSIGHTS_PERF_REPORT、SEARCH_INSIGHTS_SQR_REPORT、WFS_CUSTOMER_RETURNS、WFS_INVENTORY_LOG、WFS_STORAGE_FEE 等已存在历史证据的数据集，逐一字段映射、确定 grain、注册 parser 和任务；报告版本必须独立记录。
- [ ] WFS_STORAGE_FEE 优先复用 `raw_walmart_wfs_fee_files` / `fact_walmart_wfs_fee_lines`；扩展解析完整20个官方字段（尺寸、重量、费率、日均库存、计费天数、原价、优惠、最终费用），保留原始值/单位/期间/来源；不改变费用符号、归属、重复、守恒、核对和调整规则。
- [ ] 复用 `reports_catalog.py`、`operations_catalog.py`、`unified_api.py`、签名SCF网关；按已验证报告类型建立严格白名单。POST report request 仅作为受限 read-semantic 报表生成操作，必须有合同、限频、幂等、轮询与下载边界。
- [ ] 在 `execution_registry.py` 增加 Walmart data execution family；每个 handler 经 `execution.py` 公共执行器；复用 integration-control 队列、#400租约/心跳/超时/异常回写，不新建 Celery 队列或旁路 worker。
- [ ] `gov_integration_interfaces` / `gov_integration_sync_configs` 动态登记；首次初始化为数据库配置，默认禁用，初始化只补缺失配置，不覆盖人工配置；任务中心现有配置抽屉可改频率、时间、页长、批量、重试、店铺范围；接口强制限流上限在后端合同校验。
- [ ] 任务中心增加“全部/领星/沃尔玛/其他”平台 Tab 和沃尔玛业务分组；保留现有表格列、详情、配置、手动同步、补数据、重试、日志、定时计划、异常中心弹框及权限，不重做交互组件。
- [ ] 产品页面沿用旧 `WalmartProductsPage` 的表格列分组、筛选、运行时列配置、图片预览、导出；移除 `/__local/walmart-products` 和 Vite SSH 插件，改为正式后端 API。
- [ ] 仓储费页面沿用现有列、汇总、筛选、导出；移除本地 snapshot/preview API；正式查询复用 `/api/finance/wfs-fees` 费用链路并补齐Walmart官方报表所需字段。
- [ ] 历史 JSON/CSV/ZIP 迁移工具：支持 dry-run、批次清单、sha256、店铺/报告/期间核验、重复识别、字段拒收、行数/金额守恒、断点续传；真实业务数据文件不入 Git。
- [ ] 九店账号/出口映射只从受信任服务端配置读取；每店单独授权检查；未知/未验证店铺保持禁用，不得因已有历史数据推断当前API授权。
- [ ] 提供 freshness、覆盖率、DQ、任务记录和来源追溯查询。

### Out of scope / blocked by evidence

- [ ] 不采集广告/SEM。
- [ ] 不实现完整副图URL/顺序（证据未证明）。
- [ ] 不实现完整顾客评论正文（RAP不等于review text）。
- [ ] 不实现卖家申报包装长宽高重（不得用WFS实测/领星尺寸推断）。
- [ ] 不实现完整跟卖卖家列表（BUYBOX/top-five不等于all offers）。
- [ ] 不调用写接口，不发布/修改商品，不做价格调整、库存写入、订单履约或退货操作。
- [ ] 不读取 legacy DB 作为运行时 fallback；不保留 Vite SSH/Snapshot 正式路径。
- [ ] 不改变财务利润、佣金、退款、成本、仓储费计算口径；不把WFS退货报表直接替换财务退款事实。
- [ ] 不执行生产迁移、真实API请求、历史生产数据写入、SCF发布、Worker/Beat重启或部署，除非另有明确授权。

## 3. Data model and migration

### Reuse first

- `dim_lingxing_stores`：店铺元数据和来源账号。
- `dim_walmart_listings`：既有 Listing identity and Lingxing-derived listing values；不可用官方值静默覆盖。
- `fact_walmart_listing_inventory_daily`：可承载经字段映射批准的官方库存快照，需来源区分和冲突策略。
- `fact_walmart_sales_item_daily`、`fact_walmart_order_items`、`fact_walmart_refund_items`、现有 MART：不重复创建，不将官方报告随意并入不同业务粒度。
- `dwd_lingxing_sku_identity_index`、`dwd_lingxing_sku_product_info_current`、`dwd_lingxing_sku_product_images`：仅作为领星来源资料，绝不伪装为Walmart申报数据。
- `raw_walmart_monitor_events` / `std_walmart_monitor_listing_observations` / `mart_walmart_monitor_listing_current`：监控来源独立，不把SCF官方API响应写成monitor provider。
- `raw_walmart_wfs_fee_files`、`fact_walmart_wfs_fee_lines`、`mart_walmart_wfs_fee_checks`、`ops_walmart_wfs_report_jobs`、`fact_walmart_wfs_inbound_items`：复用费用及报表模型；检查现有报表任务模型仅支持SETTLEMENT/WFS_STORAGE_FEE，扩展前评估其现有已废弃/未启用状态，不假设 handler 仍存在。
- `gov_integration_interfaces`、`gov_integration_sync_configs`、`gov_integration_sync_runs`、`gov_integration_sync_run_work_items`、`gov_integration_sync_run_events`、`gov_integration_sync_locks`、`ods_api_raw_blobs`、`ods_api_raw_request_refs`、`gov_parse_jobs`、`gov_data_lineage`：全部复用。

### Proposed additive tables (final DDL only after ORM/registry duplicate scan)

1. `dim_walmart_products`：Item ID 公共身份主表；唯一键 `marketplace + item_id`；只存经一致性检查确认稳定的 WPID/GTIN/UPC 等身份字段、冲突状态和审计时间，不存店铺价格/库存/状态/评分。
2. `dim_walmart_listing_official_current`：唯一键 `source_account_ref + store_id + item_id`；存55个ITEM v6标准字段的重点 typed projection、完整原始字段 JSONB、raw_request_ref、report version、source_observed_at、synced_at；店铺可变值不得上移公共主表。
3. `fact_walmart_listing_source_snapshots`：粒度 `source_account_ref + store_id + item_id + report_type + report_version + report_period + record_key`；保留不同报告的源行 JSONB、标准化 payload、source raw ref、parser version、观察时间；有明确 grain 的高频/大数据集再拆专用 fact 表，不用一张超宽事实表伪装所有报告。
4. `dim_walmart_listing_attributes` only if CONTENT_QUALITY field mapping confirms stable attribute identity/grain and query need; otherwise keep standardized rows in source snapshot fact.
5. `fact_walmart_buybox_snapshots` only if BUYBOX grain and historical period semantics are validated; else keep in generic report fact.
6. `fact_walmart_search_insights` only if performance/SQR row grain and metrics mapping are approved; separate report type/version.

不得为完整评论、全图、卖家申报包装、全部offers建空表占位。不得重复创建WFS费用表、店铺表、Listing表、订单/销售/退款表。

### Migration

- 新迁移候选：`20261208_0112_walmart_data_foundation`，`down_revision = 20261207_0111_review_action_comment_only_for_reject`。
- 生成迁移前再次 `alembic heads`、检查所有迁移文件和远程 main；必须保持单 head。
- 注册所有新增 ORM model；更新 migration scaffold、CI head assertions、真实隔离 PostgreSQL upgrade/downgrade tests。
- downgrade 若存在业务数据应 fail closed，禁止静默丢数据。

## 4. Integration Sync design

- Provider=`walmart`；source_account_ref按真实已配置来源账号区分，store_id是Walmart seller store id；不把“9家店”硬编码成业务授权。
- 任务按业务组：商品目录/Listing、内容质量、BuyBox/价格、库存/WFS、WFS费用、商品表现、促销、搜索洞察、退货/物流、基础目录；底层每个实际API/report contract仍单独登记。
- 报表申请/状态查询/下载/解析组成一个业务同步工作流，不暴露成四个需要用户逐个设置的一级任务。
- 初始配置写入 `gov_integration_sync_configs`；每个店铺/接口一条配置；自动注册不覆盖已有配置。默认 outbound/schedule disabled，完成合同/权限/店铺出口检查后由批准的启用流程开放；AI负责预置建议值，用户仍可编辑。
- 配置项：enabled、schedule_enabled、schedule_cron、page_size/batch_size/max_pages、max_attempts、retention policy、backfill window、per-seller token budget、report submit cooldown、poll interval/timeout、store scope；动态配置缺失字段需增量扩展 config model，不允许代码常量代替页面配置。
- 限流：按Walmart卖家级 token bucket；记录响应头 `x-current-token-count`、`X-Next-Replenishment-Time`、Retry-After；429/520/网关拒绝退避并设置停止阈值；不通过切换店铺绕过卖家级限额；报表请求避免重复创建，持久化 request_id 和 checkpoint。
- 不把HTTP200消息体/空数据当成功；区分 source fetch、parse、DQ、publish各阶段。
- `execution_registry.py` 新增 `(walmart, interface_key)` execution family；`execution.py` 新增handler分支；确保所有Walmart tasks有#400统一租约、心跳、异常回写和硬超时；不使用另一个独立队列。
- #400独立 `integration-control` queue首次部署门禁仍由 `docs/operations/sync-control-worker-rollout.md` 管理；本PR不修改生产unit或环境。

## 5. APIs and UI

### Product data center

- 页面仍在产品数据中心；沿用原有列分组、筛选、固定列、运行时列配置、图片预览和导出交互。
- 正式 API 仅读 MART/READ MODEL，服务端分页、排序、筛选、facet counts；支持按店铺/Item/MSKU/SKU/GTIN/品牌/状态/类目/评分/库存等已批准字段过滤。
- 数据 freshness、报告期间、source status、字段缺失原因可查看；不显示“完整评论/全图/完整卖家列表”虚假占位。
- 删除 `walmartProductsLocalData.ts` SSH bridge、`frontend/vite.config.ts` 插件、`/__local/walmart-products` 调用；本地和生产统一走 FastAPI backend。

### Storage fee

- 复用现有 `/api/finance/wfs-fees` permission/filter/summary/export semantics；不得新建第二套仓储费计算或财务事实。
- 把WFS_STORAGE_FEE 20个官方字段映射到现有 line `extra`/必要的typed columns；保留标准、旺季、长期库龄费率和平均库存、尺寸重量、days、original/discount/final；金额精度Decimal；原报告期间优先，不以月份推算覆盖真实期间。
- 删除 `warehouse_storage_fee` local preview router、snapshot file dependency and `WALMART_STORAGE_FEE_PREVIEW_NOT_IMPORTED` behavior; frontend calls formal backend only.

### Task center

- 只增加平台Tab和业务分类；现有任务列表/统计/筛选、详情、配置抽屉、手动同步、补数据、重试、日志、定时、异常中心的交互/权限沿用。
- 任务分组只用于视觉组织；接口目录、配置、执行run仍逐接口/店铺存储。

## 6. Initial configuration proposal

初始建议频率不是硬编码常量；在PRP批准的初始化程序中写入数据库，任务中心可修改。按实际API限额与报告刷新周期确认后才启用：

- ITEM v6：每日目录检查；有lastUpdated/增量窗口时增量，定期完整核对。
- CONTENT_QUALITY/LISTING_QUALITY：每日或每周由实测更新周期与配额决定；默认低频，变更数据优先。
- BUYBOX：每日或按报告更新周期；不得当成完整offers。
- INVENTORY：每日多次只在接口配额证明足够时启用；库存流水增量。
- WFS_STORAGE_FEE：按官方报表可用账期检查；报告申请频率受每卖家/报表类型限频约束。
- ITEM_PERFORMANCE/PROMO/DISCOUNT/SEARCH_INSIGHTS：按报告实际可用周期安排；补数据窗口独立配置。
- WFS_CUSTOMER_RETURNS：按官方可用时间窗口增量，不覆盖财务退款事实。
- 未验证/无效数据接口：注册为 disabled 或不注册执行 handler；不能仅因API目录存在就自动运行。

## 7. Historical data migration

- 输入来自用户上传交付包的 `historical/json/WALMART_PRODUCTS.json`（3,713店铺Listing行、3,199个Item ID）及127份官方CSV/ZIP历史归档；历史行数可能重叠，不能直接相加为独立商品。
- 导入先 dry-run：校验9店清单、行数、store+item身份、报告类型/版本/期间、字段映射、重复与冲突、金额守恒、文件SHA256；HK2612 ITEM扩展覆盖为287/289，差异两行必须进入DQ reject，不可补造。
- Item ID重复跨店514条是正常店铺粒度，不应全局删除；只有公共身份维度去重。
- 所有原始文件留在受控归档目录；Git只保存导入代码、manifest schema和脱敏测试夹具。
- 历史数据迁移必须分批、可重放、幂等、可审计；不连接生产库或写入生产。

## 8. Security / permissions

- 页面权限沿用数据中心/产品与财务既有权限，不新增超级管理员绕过。
- 店铺数据范围由Principal和受信任账号映射决定。
- API执行通过SCF signed contract gateway；主服务器不持有Walmart长期Token。
- 不允许调用者指定URL/method/path/headers；只使用审查后的operation key与contract。
- RAW敏感字段脱敏、最小保留、归档与删除策略需明确；Customer Order ID/退货物流信息不得进入普通商品大表。

## 9. Implementation plan

1. 完成逐报告字段字典、grain、类型、身份和来源优先级；锁定首期白名单。
2. 建ORM模型、0112迁移、indexes、DQ与lineage测试。
3. 建历史导入CLI和dry-run/manifest，先合成夹具验收。
4. 建Walmart官方报表/GET handler，复用SCF统一网关、RAW和#400执行器。
5. 注册接口目录及数据库动态配置初始化，配置默认关闭且不覆盖用户值。
6. 完成商品大表正式API及页面迁移，移除Vite SSH。
7. 完成WFS费用报表完整字段解析及现有费用API扩展，移除本地Snapshot。
8. 任务中心平台Tab/业务分组最小改造，沿用现有抽屉/弹框。
9. 全量测试、CI、PR审查；真实API/生产数据导入/生产迁移/部署另行审批。

## 10. Validation

- 单元测试：报告字段/版本解析、身份冲突、Item ID跨店去重、重复导入、分页、cursor、限流退避、report request状态机、下载大小上限、parser DQ、费用守恒、来源血缘。
- 隔离PostgreSQL：0111→0112升级、索引/唯一键、并发幂等、失败事务回滚、downgrade保护。
- SCF MockTransport：只读合同、店铺越权、未知operation、读语义POST allowlist、429/520/超时、签名拒绝、ZIP安全边界。
- 任务生命周期：queued/running/succeeded/partial/failed、租约过期、worker crash、heartbeat、retry、control queue routing；真实外部API不在CI调用。
- Frontend：移除local bridge后所有页面通过backendRequest；分页/筛选/排序/列配置/空值/部分数据/freshness；任务中心旧交互回归。
- `scripts/ci-preflight.sh all`、GitHub CI全绿；Alembic单Head。

## 11. Forbidden / rollout

- 不改 `old-system/`；不连接生产DB；不读/写真实密钥；不触发真实Walmart请求；不启用任务；不部署/重启服务；不清理Redis；不改notifications/ai-keyword队列；不启用Listing自动化。
- 本PR合并不代表生产迁移或生产任务开启。
- 正式部署必须满足#400的独立control worker SOP；先核实服务/队列/Beat，再启用control queue。
- 历史数据生产初始化、九店真实同步、任务频率启用、生产数据库迁移各自需要单独验收与授权。
