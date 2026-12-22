# 财务沃尔玛调用迁移 · 数据源决策补充

2026-12-22，后端工程师 Codex。核查 main 0e7b0fd5，状态 READY_FOR_PRP，无 NEED_OWNER_DECISION 项。用户已同意迁移三条线，实施方案已确认。拟登记于 docs/data-sources/decisions/finance-walmart-gateway-decision.md。

## 需求与边界

SEM 扣费与效果报表、WFS 费用与评价加速器、回款对账沿用 Walmart 美国站和当前任务中心、财务查询页面。保留现有业务 API 的方法、路径、分页和响应结构。迁移内部出站调用，按公共网关批准的操作、店铺和业务权限执行。

## 调查与权威来源

| 核查项 | 结论 |
|---|---|
| 旧页面、旧 API 与接口位置 | 本次复用新系统现有任务中心、WFS 明细、回款对账。无旧系统页面或旧数据库依赖。旧调用分别位于 sem_ads/sync.py、wfs_fees/report_sync/store_route.py、walmart_bills/recon_payout_sync.py 的 production_call。 |
| SEM 读写 | REBUILD_SYNC。Walmart billing-history 和 SEM_PERFORMANCE 为权威，由 walmart_sem_sync 调 sem_ads/sync.py 写 ods_walmart_sem_billing_records、ods_walmart_sem_performance_daily，沿用日汇总与缺失检查。ods_walmart_sem_report_requests 维护远端回执。 |
| WFS 读写 | REBUILD_SYNC。SETTLEMENT、WFS_STORAGE_FEE 和评价报名列表由 report_sync/steps.py 写入既有导入流程和快照。raw_walmart_wfs_fee_files 追溯原件，fact_walmart_wfs_fee_lines 和 ods_walmart_review_accelerator_snapshots 沿用既有读取链。 |
| 对账读写 | REBUILD_SYNC。Walmart 账单日期及 JSON 页由 recon_payout_sync.py 写 raw_walmart_recon_report_pages 并更新 mart_walmart_bill_periods。保留现有账期和打款额定义。 |
| 人工写库、配置与状态 | NEW_SYSTEM_OWNED。任务中心按权限发起并记录审计。既有人工费用调整独立。新增 WFS 申请引用仅由后台任务持久化，历史空值兼容。复用网关写台账，同一申请同一引用。 |
| 定时、脚本、外部取数 | 保留现有 Celery 手动、排期、重试和异步步骤。可用官方接口重新获取，受授权、保留期和限流约束，先复用回执。独立旧脚本不纳入新入口。 |
| 少量配置与过渡 | 既有店铺映射和受保护公共网关足以表达目标线路。按业务与店铺控制放量，权限和数据范围在服务端校验，禁止把放量等同于平台授权。 |
| 长期归属 | 公共网关负责传输、契约、请求审计和审批。财务模块负责排期、请求状态、字段解析和对账。页面读取已落库数据。金额币种、时区、刷新周期和利润归期沿用已批规则。 |

## 证据与变化

依据 docs/data-registry/DATA_INTERFACE_REGISTRY.md 的 SEM 条目、finance-walmart-recon-payout-decision.md、finance-wfs-report-backfill-decision.md、PR #466、#488 和 12 月 18 日财务迁移交接。已核对分层及字段标准。此次补充取代旧 WFS 决策中要求迁移店铺使用子服务器的路径限定。原有数据来源、存储责任沿用。实施和生产变更分开批准。