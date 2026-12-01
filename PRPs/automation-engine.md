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
以 §13 的 12 个任务包（T01–T12）、细任务 DAG 和 AUTO-PRP-05 的阶段准入为唯一实施顺序。先架构/DB、权限/身份、能力注册，再接入首个已批准真实只读源和计算，之后持久化调度、动作及渠道，最后完整 UI、其余业务、治理和最终验收。各 source 的证据调查可提前并行，但任何业务接口实现必须过独立数据源决策门禁。不得借本 docs PR 进入实现。

## 10. Validation gates
本轮只核对文档和 Git diff；未执行项目测试/生产测试。未来独立 checkout 中运行 repo root `bash scripts/ci-preflight.sh all`（或按适用项 rules/backend/frontend，并明确未运行项），backend 在 backend 目录 `uv run ruff check .`、`uv run pytest`、`uv run alembic check`，CI PostgreSQL/Redis 隔离环境迁移、并发和重启测试；frontend 在 frontend 目录 `npm run lint`、`npm run typecheck`、`npm run test`、`npm run build`、`npm run test:e2e`（以实际脚本存在为准），OpenAPI、secret scan、old-system scope gate。Playwright 真实隔离后端覆盖完整配置和权限拒绝；第三方 API 版本与能力开发前查官方文档/Context7；真实发送另授权。

## 11. Rollback / 禁止动作
全局/渠道/规则三级开关，默认停止外发；暂停时取消未开始动作，in-flight 必须记录未知状态，已发不可撤回。先停新 dispatcher 和 sender，隔离旧队列；保留 DB 新表及历史，代码可回退到旧草稿 UI，不再写双份规则；旧表不删除。新表有数据拒绝 destructive downgrade；迁移采用 Alembic additive only，编号在实施时重读 main/生产版本后确定。禁止连接生产、改 .env、读取密钥、调用真实外部 API、部署、合并、直接改 main 或 old-system。不得把规则发布/通知送达当成业务审批。详见 AUTO-PRP-02/04。

## 12. Owner decisions / acceptance
已确认：一次设计完整、配置驱动；飞书两人测试成功，钉钉授权前提；一个 docs branch/PR。
待确认：专属存储29表设计、授权主体和群范围、具体 source 字段/口径/事件、跨店关联与映射、站内能力复用、钉钉接口及权限、首次启用是否通知存量（建议静默）、配额/留存/性能预算；建议值非现行制度。
- [ ] 五份设计相互一致，批准边界和数据源门禁。
- [ ] 后续实施：PMC 等新增合规业务通过 manifest，无核心改动、无业务通知字段。
- [ ] 真实数据试运行、启停、版本恢复、跨模块聚合、权限、并发/补偿/重试、消息发送均按 AUTO-PRP-05 验收。
- [ ] registry、SOP、API 文档、CODEX_HANDOFF、测试完成；未通过不宣称 ready。
完成报告使用 AI_DAILY_RULES 的 Done / Files changed / Commands run / Tests run / Context / Risk / Acceptance / Next step。

## 13. 实施任务账本（Rev 2，全部 PLANNED / NOT AUTHORIZED）

本节为实施任务唯一编号；AUTO-PRP-02/03/04 约束设计，AUTO-PRP-05 定义测试。每个任务交付对应代码、合同/文档、测试证据、回滚说明，不能仅以“完成阶段”关闭。任务级实施 PRP 必须从当时最新 main 明确 exact allowlist（下表为预期归属而非授权路径）、依赖 SHA、测试命令、数据源批准及 owner；一个任务/可原子回滚任务包一个 worktree/branch/PR，禁止跨域顺手修改。后续实际实施按批准范围拆 PR，不改变本次一个 docs PR。每项状态可为 PLANNED/BLOCKED/READY/IN_PROGRESS/VERIFIED/ACCEPTED；当前所有实现任务 PLANNED，涉及数据源/真实发送等标 BLOCKED。只有代码、测试、验收证据齐全才改 VERIFIED；owner 签收才 ACCEPTED。未满足依赖禁止开始后继实现，允许只读调查并行。

### 文件范围与责任代码
- A = 架构师/自动化 owner；B = 后端自动化工程师；F = 前端工程师；D = 对应业务/data owner；I = IAM/集成 owner；Q = 测试/运维负责人；O = 项目负责人。
- CORE = 拟新 backend/app/modules/automation/ 下按 contracts/catalog/compiler/evaluator/runtime/actions/adapters/repository/router/schemas/models 分层；复用 notification_rules 纯函数经合同测试，不直接复用静态事件枚举。API facade 仅 backend/app/modules/notification_rules/；接线 backend/app/main.py、backend/app/celery_app.py、backend/app/db/model_registry.py 仅所需最小改动，经共享变更审批。
- DB = CORE models + backend/alembic/versions/ 当期新 revision；SEC = 既有 IAM/permission_policy_v2 配置及经批准的最小集成；不硬编码角色。UI = frontend/src/pages/settings/NotificationRulesPanel*、BusinessConfigPage.tsx（仅必要接线）、frontend/src/api/notificationRulesApi.ts 及同域子组件/类型；复用 Shared，不新增一级菜单。SRC = 经批准的业务 provider 归属模块（AUTO-PRP-03）；TEST = backend/tests/modules/automation/、同域 frontend tests/E2E（按现有测试结构确认）；DOC = PRP、API/SOP、Data Interface/Page/Task Registry、组件/模块目录、CODEX_HANDOFF 的适用条目。禁止未经 owner 同意改业务公式/业务表/旧通知队列/生产配置。
- 下表验收 ID 对应 AUTO-PRP-05；出现“合同/单测”是阶段级组件测试，整链路 Axx 必须待所有依赖完成；不能提前标端到端通过。

| 任务 | 主责 / 范围 | 前置 | 交付物及验收证据 |
|---|---|---|---|
| T01.01 设计与批准 | A/O DOC | 无 | 本五份 PRP 终审、待决项签收；无实施授权默认 BLOCKED |
| T01.02 契约与扩展 ABI | A CORE/DOC | T01.01 | RuleSpec/Manifest/Extension/Action schema、版本及 canonical hash、valid/invalid fixtures；A03/A25 |
| T01.03 数据源及能力调查 | D/I DOC | T01.01 | AUTO-PRP-03 B01–B24 各源调查与批准计划、IAM/通道复用清单；待批准源保持 BLOCKED |
| T01.04 执行计划及安全预算 | A/Q DOC | T01.02 | 各任务 exact allowlist、责任人、配额/SLA/保留期/审计/部署授权清单；owner 签收 |
| T02.01 存储模型和迁移 | B DB/TEST | T01.02,T01.04 | AUTO-PRP-02 29表逻辑落点最终核实；DDL additive、FK/check/index、空与非空回退；A18 |
| T02.02 配置版本及审计仓储 | B CORE/DB | T02.01 | CAS、不可变版本、命令幂等、审计、全局配置；A16组件/A26 |
| T02.03 运行存储及并发原语 | B CORE/DB | T02.01 | lease/fence、队列、窗口、历史/预览分页、quota reservation；A12/A27组件 |
| T02.04 历史草稿迁移器 | B CORE/DB | T02.02,T04.01,T06.01,T08.01 | nr2_/nc2_ 映射、dry-run/hash、重复迁移、禁用、旧记录保留；A17；实际迁移另批准 |
| T03.01 权限 key 与授权主体 | I/B SEC/CORE | T01.02,T01.03,T02.02 | 当前 policy 映射核实，动作权限、rule grant、撤权 fail closed；A09/A19组件 |
| T03.02 源/行/字段权限与读执行上下文 | I/B SEC/CORE | T03.01 | scope 编译、交集、权限缓存失效，preview/export 同控；A04/A09/A22组件 |
| T03.03 员工及组织身份适配 | I/B SEC/CORE | T03.01,T01.03 | 内部 ID、现有 IAM 映射引用、离职/主管/部门/角色解析；A08组件 |
| T03.04 渠道绑定、群授权、偏好 | I/B SEC/CORE | T03.03,T02.02 | app/tenant scope、目标授权、首选渠道/免打扰、群范围、不可证即拒绝；A09/A28 |
| T04.01 注册中心与版本加载 | B CORE | T01.02,T02.02,T03.02 | manifest validator、approved provider allowlist、动态 catalog、缓存失效；A01/02组件 |
| T04.02 触发器/函数/指标注册 | B CORE | T04.01 | typed registry、函数签名/版本、指标 DAG/cycle check；A03/A25组件 |
| T04.03 关系/身份/接收对象注册 | B CORE | T04.01,T03.03 | relation 与 resolver contract、scope/cardinality 校验；A04/A08组件 |
| T04.04 动作/渠道/模板组件注册 | B/I CORE | T04.01,T03.04 | capability descriptors、配置 schema、未知插件 fail closed；A25组件 |
| T05.01 provider SDK 与只读查询 | B CORE | T04.01,T03.02 | scan/get/history/change/aggregate/resolve，参数化、分页、超时；A04/A22组件 |
| T05.02 首个真实只读源 | D SRC/DOC | T01.03,T05.01,T04.03；B01独立批准 | Listing 首个获批字段子集及隔离真实 read model 测试；无批准则 BLOCKED，不用 mock 顶替 |
| T05.03 数据质量与一致读 | B CORE | T05.01,T05.02 | freshness、source revision、缺失/迟到、snapshot/cohort；A03/A22/A29 |
| T05.04 跨源 join/aggregate 与影响定位 | B CORE | T04.03,T05.01,T06.01 | 依赖索引、逆向 key、基数、有限重扫、时间依赖；A04/A30组件 |
| T06.01 AST 编译及 schema | B CORE | T04.02,T04.04,T05.01 | discriminated union、类型/单位/权限/资源验证、合法及非法 fixtures；A03/A25 |
| T06.02 纯函数计算及三态 | B CORE | T06.01,T05.03 | 比较、逻辑、数值/日期、历史窗口、连续、聚合；A03/A29 |
| T06.03 规则依赖/分支/动作计划 | B CORE | T06.02,T05.04 | reverse deps、grain、branch priority、不可变计划；A04/A30 |
| T06.04 真实只读预览 API | B CORE/facade | T06.03,T03.02,T02.03 | preview run/明细分页、fingerprint、零动作；A06 preview 部分/A31 |
| T07.01 持久化事件及 fanout | B CORE | T02.03,T06.03 | transactional outbox、commit bridge、event schema、冲突隔离；A05/A30 |
| T07.02 通用调度/水位/时间周期 | B CORE | T07.01,T04.02 | dispatcher、DST slot、deadline/sustained、catch-up；A15/A32 |
| T07.03 运行 worker 与增量执行 | B CORE | T07.02,T05.04 | bounded scan、lease、cursor 原子推进、跨源重算；A05/A12/A30/A32 |
| T07.04 异常实例与历史 | B CORE | T07.03,T06.02 | episode、unknown、恢复、ACK、提醒/升级意图、历史分页；A07组件/A33 |
| T07.05 发布/暂停/恢复及补偿 | B CORE/facade | T07.04,T06.04,T02.02 | preview CAS、epoch、baseline、reconcile、旧任务取消；A06/A13/A21组件 |
| T08.01 动态接收对象解析 | B/I CORE/SEC | T04.03,T03.04,T05.01 | 固定/动态/部门/角色/主管/群、去重、缺人诊断；A08/A28 |
| T08.02 模板与消息渲染 | B CORE | T04.04,T08.01,T06.02 | 模板版本、变量白名单、text/card/table/summary、深链及预览；A19/A34 |
| T08.03 汇总、窗口与发送计划 | B CORE | T07.04,T08.01,T08.02 | group/member occurrence、冻结/分片/重验权限；A14/A27 |
| T08.04 限流/配额/时间策略 | B CORE | T08.03,T02.03 | 多层配额 reserve/finalize/release、quiet/cooldown、延期/过期；A15/A27 |
| T08.05 通用动作执行与重试 | B CORE | T08.04,T07.05,T04.04 | 独立 action/task、sender、unknown/reconcile、开关、fallback；A10/11/13/21 |
| T09.01 飞书人员与群适配 | I/B CORE/SEC | T08.05,T03.04 | 复用现有授权和目录、私聊/获批群、mock/契约测试；真实外发仍 BLOCKED |
| T09.02 钉钉适配 | I/B CORE/SEC | T08.05,T03.04,T01.03 | 核实授权/API/群/身份、adapter，未验收不可启用；A10组件 |
| T09.03 站内通知适配 | I/B CORE/SEC | T08.05,T01.03 | 核实已有 inbox/权限；若缺存储另批准设计，不伪造支持；A10组件 |
| T09.04 渠道健康/测试发送/真实验收 | I/Q CORE | T09.01；分别 T09.02/03 | 健康检查、限额、故障监控、单目标测试、A24每渠道独立签收；真实外发另授权 |
| T10.01 配置壳与目录/指标 UI | F UI | T06.01,T04.01,T03.02 | 动态字段/类型/函数/关联/指标、简单高级模式；A01/02 UI |
| T10.02 规则编辑与模板 UI | F UI | T10.01,T08.02,T06.03 | WHEN/IF/THEN、分支、动态对象/渠道策略、模板变量、导入复制；A25/A34 |
| T10.03 真实预览、发布、版本 UI | F UI | T10.02,T06.04,T07.05 | 分页明细、预估、确认、CAS、暂停/恢复/归档；A06/16/31 |
| T10.04 实例/发送/日志/监控 UI | F UI | T10.03,T08.05,T09.04 | 过滤分页、episode 历史、ACK、受控补发、错误解释、任务中心链接；A23/A33 |
| T10.05 旧 UI 兼容切换与 E2E | F/B UI/facade | T10.04,T02.04 | facade 单写、旧规则只读/禁用、UI E2E、回退开关；A17/23 |
| T11.01–T11.24 业务逐源接入 | D SRC/DOC | T05.01,T04.03,T03.02；对应 Bxx 批准 | 与 AUTO-PRP-03 B01–B24 一一映射；B01 初始接入由 T05.02 完成，T11.01 只做完整字段扩展及复验；禁止核心专项改动 |
| T12.01 新业务接入门禁 | A/O DOC/TEST | T10.05,T11.01、至少一 PMC Bxx | SDK/契约模板、registry/CI 检查提案、未知 source 扩展验收 A25/A35；规范变更另批准 |
| T12.02 安全与故障验收 | Q/I TEST | T08.05,T10.05,T09.04 | A09/11/12/13/19/21/26/27/28/33 全链路证据；无高风险未关闭问题 |
| T12.03 性能及留存/恢复 | Q/B TEST | T11已批准范围,T12.02 | 10/50/200店压测、SLA、备份恢复、留存与 dedupe；A20/A36 |
| T12.04 文档、运维和交接 | A/Q DOC | T10.05,T12.02,T12.03 | API/OpenAPI/SOP/help/registry/catalog/CODEX_HANDOFF、运行告警、启停回滚演练 |
| T12.05 最终验收与灰度计划 | O/Q DOC | T12.01–04、所有已承诺 Bxx 验收 | A01–A36（按明确批准范围）；未验收渠道/数据源标 BLOCKED，单独授权生产迁移/发布/外发 |

### 依赖与阶段交付说明
关键路径 T01→T02→T03→T04→T05.01/02→T06→T07→T08→T09→T10→T11→T12。T05.04 只依赖 T06.01（编译合同），T06.03 再使用影响定位，无环；T08.01 可在 T07 之前并行，T02.04 在新 schema、规则编译、身份解析齐备后执行，不阻塞基础计算；T11 已批准源可在 T05.01 后并行 provider，但正式运行待 T08/09/10。T09 各渠道独立，T10.04 的 T09.04 依赖为受控接口及至少飞书隔离验收，不要求真实钉钉/站内已开；其他渠道仍可保持 BLOCKED。T12 以 owner 明确批准的接入范围为验收集合，不能把未批准任务当已完成。任何任务需要改变既有业务表或公共权限策略时先暂停，提供单独变更 PRP。

## 14. API 和配置覆盖补齐
原 §8 的目标 API 需要补齐：GET/PUT /settings（CAS、全局开关）；GET /channels、PUT /channels/{id}、POST /channels/{id}/health-test；GET/POST /recipient-bindings、/recipient-preferences、/group-grants，按资源 ID PUT/撤销；GET /capabilities（类型、函数、触发器、动作、模板组件与 schema）；GET /sources/{key}/dependencies、/metrics/{id}/versions、/templates/{id}/versions、POST 对应 publish/retire；GET /runs/{id}/preview-items、/runs/{id}；GET /instances/{id}/history；GET /aggregation-windows（受审计权限）、/health（只读健康与队列水位）；POST /{rule_id}/resume、/import、/{rule_id}/export（导出改 GET 或 POST 明确请求，敏感字段权限）；POST /deliveries/{id}/reconcile（仅有证据才能解除 UNCERTAIN）、POST /deliveries/{id}/cancel；GET /audit。所有写操作必须有 expected_revision 或 Idempotency-Key，资源 ID、作用域、分页、错误码、权限和审计在 T01.02/T03.01 对应 schema、OpenAPI 和 API 测试锁定。通用配置不得绕过渠道凭据管理；测试发送需确认单目标与限额。新增功能只注册能力，不扩展核心路由为每业务专属 API。

## 15. 负责人决策表（不把建议当批准）
D01 29张逻辑表及现有 IAM/配置复用映射；D02 权限 key、授权主体与群范围；D03 各 Bxx 数据源、字段、事件、关系及新鲜度；D04 真实飞书群/钉钉/站内能力和是否第一期启用；D05 首次静默、版本切换 baseline、历史回放；D06 配额、最大延迟、留存、备份、SLA；D07 旧规则迁移及旧 Webhook 兼容；D08 是否允许新增规范/CI 门禁；D09 生产迁移、部署、外发独立批准。每项状态默认 PENDING，负责人签署日期、决定、适用范围、证据；不能以本轮设计文档修改代替批准。
