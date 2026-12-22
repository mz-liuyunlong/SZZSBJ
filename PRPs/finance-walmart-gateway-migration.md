# 财务 Walmart 公共网关迁移 · 实施 PRP

2026-12-22 · 负责人已确认本地实施 · 基线 0e7b0fd5 · 主执行角色为后端工程师。依据[数据源决策](../docs/data-sources/decisions/finance-walmart-gateway-decision.md)和 12 月 18 日交接恢复方案。未找到交接所述 fin/walmart-gateway-migration 分支或原 PRP，本文是按当前代码重新核对的版本。

## 目标、范围和验收

按负责人最新要求，将 SEM、财务 WFS、回款对账三个调用方作为同一项财务网关修复，使用 codex/finance-walmart-gateway 一个分支、一个 PR。公共路由只保留一份，保留各自的试点开关和回归测试。

| 切片 | 业务入口和目标操作 | 要改的位置 |
|---|---|---|
| SEM | walmartSemAds，sem_billing_history、report_request_create、report_request_status_get、report_download | sem_ads/sync.py、integration_sync/handlers/walmart_sem_sync.py、财务公共适配代码 |
| WFS | 任务中心定向补拉、定时、财务一键拉取、Worker、重试。report_requests_list、report_request_create、report_request_status_get、report_download、review_accelerator_items | wfs_fees/report_sync、report_models.py、对应任务处理器、必要的 Alembic 迁移与迁移检查 |
| 回款 | 页面同步和每周任务，recon_report_dates、recon_report_json | walmart_bills/recon_payout_sync.py 和调用测试 |

共 11 个调用点、8 个不同操作键。各片同步更新关联测试、任务登记、接口登记、运行手册、SOP 和交接。沿用已登记页面、API、响应及计费规则。排除 PMC、全局切换、云端契约变更、生产配置、外部调用和历史重算。

## 施工与约束

1. 复用 walmart_scf/persistence.py 的 build_production_gateway 和既有 actor 授权。并存模式按交接约定独立读取 <项目前缀>_FINANCE_WALMART_GATEWAY_SEM、<项目前缀>_FINANCE_WALMART_GATEWAY_WFS、<项目前缀>_FINANCE_WALMART_GATEWAY_RECON。空值延续既有分流，店号列表限定试点，星号仅覆盖网关授权店。严格模式强制公共网关。配置无效或网关失败时显式拒绝，迁移店禁止回落到 stable、SSH 或 V4。切换前确认部署票明确列出试点店和任务开关。未启用的新线路不能宣称生产已修复。
2. SEM 复用 ProtectedSemCall 和 walmart-sem-sync，保留租约心跳、原有 sem:report: 编号、扣费分页、历史回执续查及下载。模拟 V4 被拒绝、受保护调用可用的对照用例。线上 EVENT_INVALID 多个校验点均可返回，核对调用协议、实际部署别名和云端拒绝原因后判定。保留跨店失败隔离，验证 35 天报表请求契约与返回解析。
3. WFS 的候选店、预览、手动提交、财务页、自动排期、重试、Worker 每一步使用同一套店铺判定。迁移店校验网关覆盖、审核映射、任务开关和发起人权限，移除其对旧财务白名单、子服务器和 SSH 的依赖。超管按可用店访问。保留 #488 的原始范围快照、撤权拒绝和并发去重。使用 walmart-finance-wfs，列表查询补齐起止日期，评价报名兼容顶层和 payload 翻页。评价任务独立开关。
4. WFS 任务增加可空 submission_ref varchar(160)，按最新 Alembic head 生成可回退迁移。首次提交前持久化稳定引用，approval_ref 与 idempotency_key 同值；已存在 request_id 的旧任务直接续查，旧结果不明时先查单。不得因空引用或时间戳变化重复申请。SEM、WFS 共用同店报表互斥规则。遇到其他未决申请顺延。只按完整证据核销本业务回执。429 由原恢复流程处理，超时、结果不明、未查完分页均保留未决，禁止盲重发。明确失败、已受理、请求内容冲突分别覆盖。
5. 对账调用方使用 walmart-finance-recon，保留原业务审计引用、RAW 页、分页完整检查及期表核对。每个接口执行前验证角色、数据范围和开关，日志不含原始凭证或报表。
6. 仅本地隔离环境。按每片登记 .planning、改动清单及可复现实验。使用 Python 3.13、pytest、Ruff、隔离 PostgreSQL / Redis 和模拟网关；WFS 跑 Alembic 升降级及 #488 浏览器回归。以旧通道禁止调用的探针验证已切店，覆盖手动、排期、补拉、重试、下载、撤权、跨店隔离、并发和故障恢复。对比历史样本的行数、期间及聚合结果。提交前按仓库预检。

## 生产验收与回退

生产另行按票。先离线核对店铺授权、网关版本和调用方，试点只给获批店铺放量。按线核实 SEM 两个报错店的响应和数据覆盖，WFS 单店 11 月 SKU 对账，对账页核对账期和打款额。未批准时以模拟样本完成本地验收。异常时暂停对应任务，核对在途请求及台账，保存回执和范围快照。只有在没有未决申请且验证兼容后回退适配代码。已有引用时保留列及审计，禁止靠恢复旧线路重发。