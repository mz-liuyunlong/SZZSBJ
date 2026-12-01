# 业务自动化引擎总体架构 PRP（AUTO-PRP-01）
> Status: Draft / Owner Approval Required / Implementation: NOT AUTHORIZED
> Baseline: e67984b600c71723b44ff2dc1039aa1a969cdd36 (main, PR #377); 2026-12-01。
> 本文件只用于方案验收，不是实现、迁移、外发或部署许可。五份文件须作为同一设计包审查，冲突时以 AGENTS.md 和已批准的数据契约为准。

## 1. Goal / Why
底层能力一次性设计完整，业务规则永远通过配置实现。建设与业务域解耦的通用触发、计算、状态、动作、审计基础设施。第一期动作限定通知；可扩展待办、审批等，但不自动修改业务事实或审批状态。后续新增 PMC、客服等模块只需按标准提供已批准数据/事件/身份关系，不得改引擎核心或前端字段枚举。未提供的数据或新的动作适配器仍须开发与批准，不承诺任意未来需求零代码。

## 2. 设计包与事实基线
- [数据库设计 AUTO-PRP-02](automation-engine/database-design.md)
- [业务数据源统一注册协议及数据源决策草案 AUTO-PRP-03](../docs/data-sources/decisions/automation-engine-data-source-decision.md)
- [规则表达式与执行机制 AUTO-PRP-04](automation-engine/rule-execution.md)
- [新业务接入及验收 AUTO-PRP-05](automation-engine/onboarding-acceptance.md)

现有证据（均在上述固定 SHA）：
| 证据 | 已实现与限制 |
|---|---|
| frontend/src/pages/settings/BusinessConfigPage.tsx, NotificationRulesPanel.tsx（同目录）及 frontend/src/api/notificationRulesApi.ts | 设置→业务配置→通知规则；草稿编辑、模拟；非正式运行 |
| backend/app/modules/notification_rules/{router,engine,live_targets}.py | 静态10类事件/字段，条件三态、模板、发送策略、分支；nr2_ JSON 文档借用 biz_notification_templates；禁止启用及 evaluate/dispatch；实例/发送历史无正式运行存储 |
| backend/app/modules/business_connectors/{router,tasks}.py；backend/app/celery_app.py | 旧 Webhook 路由/队列、60秒 tick、notifications 队列；外发默认禁用；不是新规则执行器 |
| backend/alembic/versions/20261025_0059_business_connector_control.py | 旧 connector/template/route/delivery 表及审计 |
| backend/app/modules/iam/{feishu_service,feishu_directory_service}.py | Feishu 应用凭据、通讯录及发送能力；用户确认两位员工测试成功，未在本任务重新调用 |
| backend/app/modules/data_pages/registry.py；backend/app/modules/pmc_purchase/registry.py | 已有接口及数据对象登记；非完整自动化字段契约 |
| backend/app/core/permission_policy_v2.py | 通用 business-rules 路径映射需专项核实，不能把费用规则权限当自动化授权 |

钉钉授权由用户确认，实际目录、身份与发送未验收；站内通知现有可复用存储待核实。所有以下新增能力均为目标设计，非上线事实。

## 3. Scope
本次 PR 仅五份 Markdown；无代码、DDL、registry 生效条目、权限或配置变更。拟实施范围（需另行授权）：
- 动态数据源/字段/关联/指标，安全表达式、事件/定时/人工试运行；跨已登记维度，分支、多动作、静默、汇总、提醒、恢复。
- 持久化事件、运行水位、对象异常状态、动作任务、独立发送尝试、日志；幂等、权限、限流、补偿、版本、停止开关。
- 飞书应用私聊和获批群聊；钉钉、站内渠道同等适配契约，按真实能力分别验收后启用；渠道未验收时不可选为生效动作。
- 现有业务配置 Tab 内完整规则、数据源、指标、模板、实例/记录和运行监控。复用系统任务中心和审计，不新增独立后台。
Out of scope：任意 SQL/Python/JS、直接扫描 RAW/旧库、改变财务/库存/PMC 公式、跨权限发送、自动修改业务数据、工作流编程平台、采购/审批自动写入、直接部署；不改变旧 Webhook 的既有业务行为或其他 Celery 队列。

## 4. 逻辑架构与模块责任
业务 read model / 已提交标准事件 → 受治理的 source catalog → 类型化表达式编译和依赖计划 → dispatcher / evaluator → instance state + immutable run evidence → action planner → channel adapters → attempt/audit。
业务模块拥有业务事实、读模型、身份映射及事件；自动化拥有规则和运行状态。规则计算无外部 IO 副作用，provider 读取通过 adapter；发送 Worker 不读取任意业务表，只获取经过权限校验的动作投影，发送前复核权限。分层 Router / Schema / Service / Repository / Model；核心不得 import PMC/Listing/销售等具体业务实现，以注册入口加载 provider。可使用单独 automation namespace；现有 notification_rules API 通过兼容 facade 切换，避免双引擎同时发送。禁止新增每规则 Celery task。统一 dispatcher/evaluate/send/reconcile 任务；PostgreSQL 为真源，Redis/Celery 只调度；复用现有 notifications 路由需先确认吞吐、隔离和旧任务兼容（不改变旧任务配置）。失败与重试隔离，发送不回滚业务。通知 ACK 不是业务处理完成。

## 5. Navigation / UI
现有 /settings/business-config 的通知规则 Tab，保留名称（不擅自改导航）；目标状态 planned，发布后需独立验收。紧凑列表和抽屉/分步编辑，普通模式只展示 WHEN/IF/THEN，进阶模式展开聚合、跨域、恢复、多分支。列表列：规则名、数据源、触发、接收对象、渠道、状态、最近/下次运行、命中/失败；筛选状态/业务/渠道/搜索；编辑、复制、试运行、发布、暂停、回滚、归档；记录页可按规则、对象、员工、渠道、run ID、失败原因查找。真实试运行展示数据截至时间、命中/未命中/未知/过期、预估接收人/消息数、缺负责人及权限过滤原因，分页限量且零外发。导入只创建禁用草稿、版本校验、无秘密；导出受数据与字段权限控制。
Component Reuse Plan：PageShell（既有页面容器与帮助入口，避免嵌套）；ReportTableShell/CommittedSearch/ConnectedSearch（表格/筛选）；复用现有状态、抽屉、分页和 backendRequest；检查 UI_COMPONENT_CATALOG、ADMIN_LAYOUT_RULES、DESIGN_SYSTEM_AND_COMPONENT_REUSE_RULES，未经批准不造共享组件。页面维持业务配置既有访问入口，不把 UI 隐藏当授权。空/加载/错误/部分失败分别显示；不得使用 demo 作为真实数据。

## 6. Permissions（拟定 key，非现有权限）
page:settings:business-config:view（现有映射需复核）；建议独立动作 automation.rules.read/edit/publish/pause/archive、automation.sources.manage、automation.metrics.manage、automation.templates.manage、automation.preview、automation.send_test、automation.retry、automation.audit.read、automation.channel.manage；最终 key 由 IAM owner 审批并遵循实际命名。默认超管可管理，普通员工仅有获授权限；角色名不写死。规则的授权主体、来源及最大数据范围在发布快照中记录；动态范围仅在授权内扩张；调度服务身份不能借超管通配权限读取全部业务。创建、试运行、发布、生成动作、每次实际发送/重试均校验源权限、行/店铺/source_account_ref、字段权限和接收对象；收件人的当前授权与规则授权取交集；群需审批群范围及字段白名单，无法证明可见范围时拒绝敏感字段或整条发送；离职、缺映射、权限变化 fail closed；身份使用内部 employee ID，渠道 ID 带 app/tenant scope，不按姓名自动长期绑定。启用、批量测试、重发、群敏感范围变更需高危确认/审计。凭据仅 secret_ref，日志脱敏；不新增或输出真实密钥。

## 7. Data Source gate
参见 AUTO-PRP-03，设计审查状态 BLOCKED_BY_OWNER_DECISION（未获通知用途字段、权限、事件及来源逐项批准）。现有数据页与 PMC 的 READY_FOR_PRP 只适用于原业务，不扩大到通知。不读 old-system、legacy MySQL、RAW、临时表或生产数据。新库写入仅 AUTO-PRP-02 的自动化专属表；业务表新增通知字段=0。若业务缺少事实由其 owner 单独决策。数据源门禁解决并获得执行授权前禁止写业务接口代码。

## 8. API Contract（提议，详细 OpenAPI 须在实施 PRP 固化）
兼容基址 /api/business-rules/notification-rules；新增子资源命名需防止动态路径吞静态路由。以下相对路径为目标：
| Method / path | Request | Response / behavior |
|---|---|---|
| GET /sources, /sources/{key}/versions/{version} | filters/cursor | approved catalog 与 typed fields/relations/capabilities，受字段权限 |
| POST /sources/{key}/versions, POST /sources/{key}/publish | manifest, expected_version | schema/adapter/owner 校验；草稿与批准分离 |
| GET/POST /metrics, /templates；PUT /{resource}/{id}/draft | typed AST/template, expected revision | 版本草稿；发布走专用 action |
| GET/POST /；GET /{rule_id}；PUT /{rule_id}/draft | name, config, expected_revision | draft/published pointers + status |
| POST /{rule_id}/preview | version, bounded scope, as_of | preview run ID，异步分页结果；不产生发送任务 |
| POST /{rule_id}/publish | version, preview_run_id, activation_mode, idempotency_key | CAS 发布、epoch、状态；默认基线静默 |
| POST /{rule_id}/pause, /restore, /archive | expected_revision, reason | pause/新版本恢复/归档；不删除历史 |
| GET /runs, /instances, /deliveries, /deliveries/{id}/attempts | scoped cursor/filter | 运行、实例、任务及尝试，分页/权限 |
| POST /deliveries/{id}/retry | reason, idempotency_key | 仅可重试的目标；UNCERTAIN 先核验，不盲重发 |
| POST /instances/{id}/ack | reason, expected_revision | 独立确认；不改变业务状态 |
| POST /test-send | channel, approved_target, template/text, idempotency_key | 单独授权/确认/限流，不启用规则 |
内部 event ingest/adapter 不开放任意外部写接口；若需 webhook 另立 PRP，认证、签名、重放防护。复用 SuccessEnvelope；返回 request_id、meta.source/source_tables（经安全映射）、契约版本、as_of、cursor；错误示例 SOURCE_NOT_APPROVED、FIELD_NOT_ALLOWED、CONTRACT_STALE、RULE_VERSION_CONFLICT、SCOPE_DENIED、PREVIEW_REQUIRED、CHANNEL_NOT_READY、RATE_LIMITED、DELIVERY_UNCERTAIN、OUTBOUND_DISABLED。401/403/409/422/429/503 语义明确；返回不得携带 token/原始供应商错误。API doc、OpenAPI metadata、SOP helpUrl、PAGE/DATA_INTERFACE/TASK registry 与模块目录更新为实施交付门禁，本 PR 不虚报 implemented。

## 9. Implementation plan（独立批准的实施 PRP / 可分批 PR）
P0 负责人验收五份设计及数据决策；P1 存储、版本、迁移和注册加载（关外发）；P2 类型化编译、聚合、关联、真实数据只读预览；P3 durable event / schedule / instance / action outbox，重启补偿；P4 权限、身份、模板、飞书 adapter 与模拟钉钉/站内契约，真实渠道分别授权验收；P5 原 Tab UI、记录、监控、兼容切换；P6 按数据源批准接入 Listing/销售/新品/PMC 等并完成故障、安全、性能验收；P7 项目开发规范及 CI 接入门禁由 owner 单独批准。阶段依赖与验收见 AUTO-PRP-05。不得借本 docs PR 进入实现。

## 10. Validation gates
本轮只核对文档和 Git diff；未执行项目测试/生产测试。未来独立 checkout 中运行 repo root `bash scripts/ci-preflight.sh all`（或按适用项 rules/backend/frontend，并明确未运行项），backend 在 backend 目录 `uv run ruff check .`、`uv run pytest`、`uv run alembic check`，CI PostgreSQL/Redis 隔离环境迁移、并发和重启测试；frontend 在 frontend 目录 `npm run lint`、`npm run typecheck`、`npm run test`、`npm run build`、`npm run test:e2e`（以实际脚本存在为准），OpenAPI、secret scan、old-system scope gate。Playwright 真实隔离后端覆盖完整配置和权限拒绝；第三方 API 版本与能力开发前查官方文档/Context7；真实发送另授权。

## 11. Rollback / 禁止动作
全局/渠道/规则三级开关，默认停止外发；暂停时取消未开始动作，in-flight 必须记录未知状态，已发不可撤回。先停新 dispatcher 和 sender，隔离旧队列；保留 DB 新表及历史，代码可回退到旧草稿 UI，不再写双份规则；旧表不删除。新表有数据拒绝 destructive downgrade；迁移采用 Alembic additive only，编号在实施时重读 main/生产版本后确定。禁止连接生产、改 .env、读取密钥、调用真实外部 API、部署、合并、直接改 main 或 old-system。不得把规则发布/通知送达当成业务审批。详见 AUTO-PRP-02/04。

## 12. Owner decisions / acceptance
已确认：一次设计完整、配置驱动；飞书两人测试成功，钉钉授权前提；一个 docs branch/PR。
待确认：专属存储17表设计、授权主体和群范围、具体 source 字段/口径/事件、跨店关联与映射、站内能力复用、钉钉接口及权限、首次启用是否通知存量（建议静默）、配额/留存/性能预算；建议值非现行制度。
- [ ] 五份设计相互一致，批准边界和数据源门禁。
- [ ] 后续实施：PMC 等新增合规业务通过 manifest，无核心改动、无业务通知字段。
- [ ] 真实数据试运行、启停、版本恢复、跨模块聚合、权限、并发/补偿/重试、消息发送均按 AUTO-PRP-05 验收。
- [ ] registry、SOP、API 文档、CODEX_HANDOFF、测试完成；未通过不宣称 ready。
完成报告使用 AI_DAILY_RULES 的 Done / Files changed / Commands run / Tests run / Context / Risk / Acceptance / Next step。
