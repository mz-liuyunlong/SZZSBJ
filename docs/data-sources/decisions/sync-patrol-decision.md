# 同步异常只读巡检数据源决策
2026-12-29，架构师，main 2c5235b6。GET /api/integrations/sync-failures。接口总体状态 READY_FOR_PRP。NEED_OWNER_DECISION 数据集无；已批准本地实现和测试，测试环境只读联调待发布。后续 [PRP](../../../PRPs/sync-patrol.md)。

|前置项|结论|
|---|---|
|旧页面、旧 API、旧接口文件位置|三项均不适用，完全使用新系统任务中心，未读取旧系统|
|读取表|唯一业务来源 gov_integration_sync_runs，粒度为一次运行，NEW_SYSTEM_OWNED|
|表写入方|integration_sync 下 scheduler、service、execution 及各任务执行器，巡检不写入|
|cron / 脚本 / 外部 API|celery_app.py 调度；巡检仅读平台内记录，不重拉数据|
|人工写库入口|无。原手动任务依旧通过任务中心产生运行|
|外部平台重新获取可能性|不适用，运行结果属于内部证据|
|少量配置数据可行性|使用已有授权范围和 Agent 定时能力，不加系统配置表|
|短期策略|按权限查询本表终态异常，禁止读取 RAW、报错原文、请求参数|
|长期策略|保留运行表真源。跨来源、WFS 独立报表和未执行检测另决策，当前不推断|

### 血缘与边界
[模型](../../../backend/app/modules/integration_sync/models.py)、[范围依赖](../../../backend/app/modules/integration_sync/dependencies.py)、[已有查询](../../../backend/app/modules/integration_sync/repository.py)。已有 IAM 授权为 NEW_SYSTEM_OWNED，沿用权限与来源账号服务，范围为空拒绝。历史运行取 L12 执行证据，在 L9 请求时投影，不落新表。无其他权威源、旧库、缓存、原始归档读取或双写。

每个字段原样映射 id → run_id、provider、interface_key、status、work_items_failed、retry_of_run_id，时间取 finished_at 缺失回退 created_at 标注来源。error_code 与 work_items_succeeded 仅用于生成 category，原错误码不返回。账号只作范围过滤。ID 保持类型，空值不擅自补零，枚举未识别保留未知类别，数量整数，UTC 传输台北展示，币种、单位换算、金额、业务日清洗不适用。字段按版本登记和测试。按时间与 ID 排序，每运行只返回一次。实时读取已提交记录，分页或授权失败禁止宣称正常。只读查询不新增留存，Agent 仅保留去重标识与时间，不输出原始内容。停用调度和路由即可退出。未接入真实 API 或数据库。

247 巡检入口补充决策：已获准使用既有 SSH 身份，限本次登记的测试来源。来源键来自 gov_integration_sync_configs.source_account_ref（NEW_SYSTEM_OWNED，配置服务写），仅保存摘要白名单，部署时固定，运行时取交集，变更须重新核准。命令和 HTTP 共用 IntegrationSyncService.list_failures；无网络鉴权例外。检查点仅保存时间和运行去重摘要。停用入口及定时任务即可撤销。
