# 五类产品业务报表导出数据源决策（2026-12-03）

状态：READY_FOR_PRP；负责人已在当前任务确认五个页面全量筛选及完整字段方案。依据 main `b2e9f7f7a44125c1f7afc5c43bb3df0145a219e7` 与本地任务补丁（备注 0107、WFS/测评进度排序、后续采购）。本次没有连接数据库或外部接口。旧系统不适用：不读取、不依赖、不写入旧库；不新增同步、配置或数据迁移。

| 数据集 | 当前权威与调用证据 | 分类、边界 |
|---|---|---|
| 新品表现 | `NewProductService.list` + `evaluation_workflow.decorate_page`；Listing MART、已同步经营事实、保存评分/人工确认 | REBUILD_SYNC：原有同步事实；NEW_SYSTEM_OWNED：人工评估/采购/复核，沿用原列表服务，不改变公式或评分 |
| 新品备注 | `remark_service.attach_page`；`manual_new_product_performance_remarks`（0107） | NEW_SYSTEM_OWNED，按账户/店铺/Item；选中备注列时读取，未迁移不得伪造空值 |
| 独立站链接 | `woocommerce_products.service.read_listing_links`；已确认的 Woo/Listing 三元组关联 | NEW_SYSTEM_OWNED，原已有映射，按页批量读取 |
| 打品详情 | `tracking_read.detail_list`，`TrackingDecision`、`NewProductTrackingCurrent`，原始跟踪结果快照 | NEW_SYSTEM_OWNED；经营数据沿用 Listing/MART REBUILD_SYNC；历史快照保持；现有真实销量仅30天，60/180无可靠值留空 |
| 采购/后续采购 | `PurchaseApplication`、`workflow_read._approved_purchase_stores`、`NewProductReplenishmentApplication`、`ActionEvent` | NEW_SYSTEM_OWNED；精确授权身份和最新申请，事件按申请ID匹配；不调用领星 |
| 新品管理 | `sku_progress_query.list_page`，原 SKU/MART 业务读模型及采购/推进来源 | REBUILD_SYNC：原已有同步事实；NEW_SYSTEM_OWNED：推进/备注/独立站与采购状态；一 SKU 多 Listing 展开，未上架保留 |
| 清货分析 | `clearance.service.search_listings`；现有 `risk_only=True`、当前 Listing 库存、保存风险和原经营窗口 | REBUILD_SYNC：现有事实；NEW_SYSTEM_OWNED：风险规则和清货任务，原风险池不扩大；快筛按现有 UI 条件全量处理，不查询 RAW |
| 清货管理 | `hybrid_v28.list_applications` + `batch_read.enrich_application_rows` + `attach_clearance_names` | NEW_SYSTEM_OWNED：申请与审批；REBUILD_SYNC：已同步计划窗口经营事实；沿用当前/申请快照成本优先级 |
| 导出审计 | `RbacRepository.append_audit_event` 写 `iam_audit_events` | NEW_SYSTEM_OWNED；只记录操作者、范围、字段、筛选指纹、结果及文件名；不写经营表、不持久保存下载文件 |

权威来源、写入方及新鲜度继承上述既有业务服务：现有 integration/Celery 发布原 MART，现有业务接口写人工数据。导出只读取此刻各业务服务响应，不建第二权威。既有字段单位、币种与公式不改；未知值留空，USD指标在表头标注；SKU价格保留独立币种。Walmart 日期洛杉矶；一般业务时间台北，清货时间按页面洛杉矶。原表字段合并/拆分见代码 CATALOG 和投影，风险/采购缺失证据留空。分页不一致、超限、权限不足或审计失败则禁止生成成功文件。

敏感字段使用既有 `field:sales:order-profit:gross-profit`、`profit-margin`、`field:products:product-management:purchase-cost`、`logistics-cost`。风险依据文本可能带财务数值，要求对应字段权限组合。页面权限加既有 Listing/产品导出动作权限，非授权角色不自动授予，不新增权限键。仅以已验证业务范围为准，源账号范围由原依赖负责。导出为有限同步读取，最大2000条（新品管理10000展开行），超限显式拒绝；异步大文件任务不在本次范围。清货快筛阈值继承当前页面已提交规则状态；全局排序缺值置后，实际页面旧排序有当前页限制。本地测试和真实数据库验收未完成前保持 candidate。
