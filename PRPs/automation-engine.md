# 业务自动化引擎总体架构 PRP（AUTO-PRP-01）
> Status: D01–D08 本地开发获原则授权；D01 29 表映射及隔离迁移获专项批准；D03 字段/用途、D04 群范围和 D09 生产/真实外发仍受独立门禁
> Baseline: e67984b600c71723b44ff2dc1039aa1a969cdd36 (main, PR #377); 2026-12-01。
> 本文件最初为设计审查件；2026-12-01 负责人后续授权在原 PR #380 分支进行 D01–D08 本地开发和隔离测试。该授权不包含生产迁移、部署、真实外发或未批准源字段。五份文件作为同一设计包审查，冲突时以 AGENTS.md 和已批准的数据契约为准。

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
原始设计阶段仅五份 Markdown。负责人后续批准在同一 PR #380 实施 D01–D08 的本地代码及隔离测试；下列为目标范围，具体进度见 §17：
- 动态数据源/字段/关联/指标，安全表达式、事件/定时/人工试运行；跨已登记维度，分支、多动作、静默、汇总、提醒、恢复。
- 持久化事件、运行水位、对象异常状态、动作任务、独立发送尝试、日志；幂等、权限、限流、补偿、版本、停止开关。
- 飞书应用私聊和获批群聊；钉钉、站内渠道同等适配契约，按真实能力分别验收后启用；渠道未验收时不可选为生效动作。
- 现有业务配置 Tab 内完整规则、数据源、指标、模板、实例/记录和运行监控。复用系统任务中心和审计，不新增独立后台。
Out of scope：任意 SQL/Python/JS、直接扫描 RAW/旧库、改变财务/库存/PMC 公式、跨权限发送、自动修改业务数据、工作流编程平台、采购/审批自动写入、直接部署；不改变旧 Webhook 的既有业务行为或其他 Celery 队列。

## 4. 逻辑架构与模块责任
业务 read model / 已提交标准事件 → 受治理的 source catalog → 类型化表达式编译和依赖计划 → dispatcher / evaluator → instance state + immutable run evidence → action planner → channel adapters → attempt/audit。
业务模块拥有业务事实、读模型、身份映射及事件；自动化拥有规则和运行状态。规则计算无外部 IO 副作用，provider 读取通过 adapter；发送 Worker 不读取任意业务表，只获取经过权限校验的动作投影，发送前复核权限。分层 Router / Schema / Service / Repository / Model；核心不得 import PMC/Listing/销售等具体业务实现，以注册入口加载 provider。可使用单独 automation namespace；现有 notification_rules API 通过兼容 facade 切换，避免双引擎同时发送。禁止新增每规则 Celery task。统一 dispatcher/evaluate/send/reconcile 任务；PostgreSQL 为真源，Redis/Celery 只调度；复用现有 notifications 路由需先确认吞吐、隔离和旧任务兼容（不改变旧任务配置）。失败与重试隔离，发送不回滚业务。通知 ACK 不是业务处理完成。

## 5. Navigation / UI
现有 /settings/business-config 的通知规则 Tab，保留名称（不擅自改导航）；目标状态 planned，发布后需独立验收。保留现有紧凑列表和 Modal + Tab 交互；不将既有弹窗替换为抽屉或强制分步流程。普通配置沿现有标签页，进阶能力在同风格控件中按需展开聚合、跨域、恢复、多分支。列表列：规则名、数据源、触发、接收对象、渠道、状态、最近/下次运行、命中/失败；筛选状态/业务/渠道/搜索；编辑、复制、试运行、发布、暂停、回滚、归档；记录页可按规则、对象、员工、渠道、run ID、失败原因查找。真实试运行展示数据截至时间、命中/未命中/未知/过期、预估接收人/消息数、缺负责人及权限过滤原因，分页限量且零外发。导入只创建禁用草稿、版本校验、无秘密；导出受数据与字段权限控制。
Component Reuse Plan：PageShell（既有页面容器与帮助入口，避免嵌套）；ReportTableShell/CommittedSearch/ConnectedSearch（表格/筛选）；复用现有状态、抽屉、分页和 backendRequest；检查 UI_COMPONENT_CATALOG、ADMIN_LAYOUT_RULES、DESIGN_SYSTEM_AND_COMPONENT_REUSE_RULES，未经批准不造共享组件。页面维持业务配置既有访问入口，不把 UI 隐藏当授权。空/加载/错误/部分失败分别显示；不得使用 demo 作为真实数据。

## 6. Permissions（原始草案；实际 IAM key 以本 PR 的 catalog 为准）
page:settings:business-config:view（现有映射需复核）；建议独立动作 automation.rules.read/edit/publish/pause/archive、automation.sources.manage、automation.metrics.manage、automation.templates.manage、automation.preview、automation.send_test、automation.retry、automation.audit.read、automation.channel.manage；最终 key 由 IAM owner 审批并遵循实际命名。默认超管可管理，普通员工仅有获授权限；角色名不写死。规则的授权主体、来源及最大数据范围在发布快照中记录；动态范围仅在授权内扩张；调度服务身份不能借超管通配权限读取全部业务。创建、试运行、发布、生成动作、每次实际发送/重试均校验源权限、行/店铺/source_account_ref、字段权限和接收对象；收件人的当前授权与规则授权取交集；群需审批群范围及字段白名单，无法证明可见范围时拒绝敏感字段或整条发送；离职、缺映射、权限变化 fail closed；身份使用内部 employee ID，渠道 ID 带 app/tenant scope，不按姓名自动长期绑定。启用、批量测试、重发、群敏感范围变更需高危确认/审计。凭据仅 secret_ref，日志脱敏；不新增或输出真实密钥。

## 7. Data Source gate
参见 AUTO-PRP-03，24 源接入开发范围已批准；具体通知用途字段、权限、事件及来源仍须逐项批准。现有数据页与 PMC 的 READY_FOR_PRP 只适用于原业务，不扩大到通知。不读 old-system、legacy MySQL、RAW、临时表或生产数据。新库写入仅 AUTO-PRP-02 的自动化专属表；业务表新增通知字段=0。若业务缺少事实由其 owner 单独决策；未过源字段门禁不得开放真实业务接口。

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
以 §13 的 12 个任务包（T01–T12）、细任务 DAG 和 AUTO-PRP-05 的阶段准入为实施顺序。负责人已特批在同一 #380 原分支分切片开发；各 source 的证据调查可提前进行，但真实业务接口必须过逐源数据源决策门禁。生产及真实外发仍禁止。

## 10. Validation gates
实施切片必须运行适用的规则包、后端定向/全量、Ruff、隔离 PostgreSQL 迁移及并发测试；有前端改动再跑前端检查及 Playwright。真实发送另授权。历史纯文档验收结果不替代本 PR 当前代码验收。

## 11. Rollback / 禁止动作
全局/渠道/规则三级开关，默认停止外发；暂停时取消未开始动作，in-flight 必须记录未知状态，已发不可撤回。先停新 dispatcher 和 sender，隔离旧队列；保留 DB 新表及历史，代码可回退到旧草稿 UI，不再写双份规则；旧表不删除。新表有数据拒绝 destructive downgrade；迁移采用 Alembic additive only，编号在实施时重读 main/生产版本后确定。禁止连接生产、改 .env、读取密钥、调用真实外部 API、部署、合并、直接改 main 或 old-system。不得把规则发布/通知送达当成业务审批。详见 AUTO-PRP-02/04。

## 12. Owner decisions / acceptance
已确认：一次设计完整、配置驱动；#380 原分支实施；D01 29 张专属物理表与隔离迁移；D02 复用 IAM 不扩权；D03 24 源接入开发范围；D04 三渠道开发/隔离测试；D05 首次静默；D06 参数可配置；D07 旧规则及记录保留、迁入默认禁用；D08 专项规范/测试可增。飞书两人旧测试记录不是本轮外发授权。
待确认：D03 各源权威字段/粒度/关联/敏感用途、群聊权限范围、站内 inbox 权威存储、钉钉实际接口与权限、D06 正式配额/留存/性能预算。D09 生产迁移、部署、真实通知和生产数据处理未批准。
- [ ] 五份设计相互一致，批准边界和数据源门禁。
- [ ] 后续实施：PMC 等新增合规业务通过 manifest，无核心改动、无业务通知字段。
- [ ] 真实数据试运行、启停、版本恢复、跨模块聚合、权限、并发/补偿/重试、消息发送均按 AUTO-PRP-05 验收。
- [ ] registry、SOP、API 文档、CODEX_HANDOFF、测试完成；未通过不宣称 ready。
完成报告使用 AI_DAILY_RULES 的 Done / Files changed / Commands run / Tests run / Context / Risk / Acceptance / Next step。

## 13. 实施任务账本（Rev 2；具体进度以 §17 和 Task Registry 为准）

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
| T12.01 新业务接入门禁 | A/O DOC/TEST | T10.05,T11.01、至少一 PMC Bxx | SDK/契约模板、registry/CI 检查提案、未知 source 扩展验收 A25/A35/A37；规范变更另批准 |
| T12.02 安全与故障验收 | Q/I TEST | T08.05,T10.05,T09.04 | A09/11/12/13/19/21/26/27/28/33 全链路证据；无高风险未关闭问题 |
| T12.03 性能及留存/恢复 | Q/B TEST | T11已批准范围,T12.02 | 10/50/200店压测、SLA、备份恢复、留存与 dedupe；A20/A36 |
| T12.04 文档、运维和交接 | A/Q DOC | T10.05,T12.02,T12.03 | API/OpenAPI/SOP/help/registry/catalog/CODEX_HANDOFF、运行告警、启停回滚演练 |
| T12.05 最终验收与灰度计划 | O/Q DOC | T12.01–04、所有已承诺 Bxx 验收 | A01–A38（按明确批准范围）；未验收渠道/数据源标 BLOCKED，单独授权生产迁移/发布/外发 |

### 依赖与阶段交付说明
关键路径 T01→T02→T03→T04→T05.01/02→T06→T07→T08→T09→T10→T11→T12。T05.04 只依赖 T06.01（编译合同），T06.03 再使用影响定位，无环；T08.01 可在 T07 之前并行，T02.04 在新 schema、规则编译、身份解析齐备后执行，不阻塞基础计算；T11 已批准源可在 T05.01 后并行 provider，但正式运行待 T08/09/10。T09 各渠道独立，T10.04 的 T09.04 依赖为受控接口及至少飞书隔离验收，不要求真实钉钉/站内已开；其他渠道仍可保持 BLOCKED。T12 以 owner 明确批准的接入范围为验收集合，不能把未批准任务当已完成。任何任务需要改变既有业务表或公共权限策略时先暂停，提供单独变更 PRP。

## 14. API 和配置覆盖补齐
原 §8 的目标 API 需要补齐：GET/PUT /settings（CAS、全局开关）；GET /channels、PUT /channels/{id}、POST /channels/{id}/health-test；GET/POST /recipient-bindings、/recipient-preferences、/group-grants，按资源 ID PUT/撤销；GET /capabilities（类型、函数、触发器、动作、模板组件与 schema）；GET /sources/{key}/dependencies、/metrics/{id}/versions、/templates/{id}/versions、POST 对应 publish/retire；GET /runs/{id}/preview-items、/runs/{id}；GET /instances/{id}/history；GET /aggregation-windows（受审计权限）、/health（只读健康与队列水位）；POST /{rule_id}/resume、/import、/{rule_id}/export（导出改 GET 或 POST 明确请求，敏感字段权限）；POST /deliveries/{id}/reconcile（仅有证据才能解除 UNCERTAIN）、POST /deliveries/{id}/cancel；GET /audit。所有写操作必须有 expected_revision 或 Idempotency-Key，资源 ID、作用域、分页、错误码、权限和审计在 T01.02/T03.01 对应 schema、OpenAPI 和 API 测试锁定。通用配置不得绕过渠道凭据管理；测试发送需确认单目标与限额。新增功能只注册能力，不扩展核心路由为每业务专属 API。

## 15. 负责人决策表（不把建议当批准）
D01 29张逻辑表及现有 IAM/配置复用映射；D02 权限 key、授权主体与群范围；D03 各 Bxx 数据源、字段、事件、关系及新鲜度；D04 真实飞书群/钉钉/站内能力和是否第一期启用；D05 首次静默、版本切换 baseline、历史回放；D06 配额、最大延迟、留存、备份、SLA；D07 旧规则迁移及旧 Webhook 兼容；D08 是否允许新增规范/CI 门禁；D09 生产迁移、部署、外发独立批准。每项状态默认 PENDING，负责人签署日期、决定、适用范围、证据；不能以本轮设计文档修改代替批准。

## 16. 负责人确认的前端保护及未来业务扩展验收（Rev 3）
2026-12-01：负责人确认按 #380 推进，前提是先交付可逐项勾选的任务清单；确认保持现有前端样式/交互为基线，并增加人事、绩效扩展验收。此次变更仅文档，未批准合并、生产、真实外发、具体数据源/权限及物理 DDL；D01–D09 仍按实际批准记录关闭。以最新 main `e67984b600c71723b44ff2dc1039aa1a969cdd36` 的 `frontend/src/pages/settings/NotificationRulesPanel.tsx`、`NotificationRulesPanel.css`、`BusinessConfigPage.tsx` 及 `frontend/src/api/notificationRulesApi.ts` 为视觉和交互基线。保留设置→业务配置→通知规则、现有卡片/紧凑表格、刷新/新增/编辑/复制/版本入口、1050px 编辑 Modal、固定 Tab 与滚动区域、底部取消/保存按钮、条件组及分支、接收对象、发送策略、通知内容和模拟验证交互。已有编辑器数据结构可重构、接口可兼容升级，但不得擅自更改弹窗形式/宽度、全局主题、字体/颜色/间距、其他配置 Tab 或原有操作习惯。动态字段、跨源条件、真实预览、渠道与历史等能力以原布局局部扩展；新增管理界面复用系统公共组件；明显布局或流程变化须单独提交差异说明及负责人确认。T01.04 固定源码与后续隔离环境截图基线，T02–T09 后端任务不修改现有前端；T10.01–05 在接口稳定后接入，T12.02/T12.05 验收 A38。已有功能若需调整以完成新能力，先证明最小差异；未经批准不做视觉重设计。测试截图不可包含真实敏感数据，实际截图待隔离环境执行。
人事、绩效均作为未来独立业务的合成隔离 source（非本期业务模块开发，不创建正式人事/绩效业务表），验收员工/部门/主管、审批关系、日期/统计、跨源指标、敏感字段/群权限；核心、通用 UI、自动化 schema 无专项修改。T12.01/T12.05 增加 A37；不扩大 B01–B24 正式接入范围。所有规则阈值和数据均为测试示例。详细见 AUTO-PRP-05 §9。

## 17. 实施进度清单（负责人查看；72项，与 §13 唯一编号一致）
**当前：8/72 已完成独立任务验收（T01.02、T01.03、T02.01、T02.02、T02.03、T04.02、T04.03、T05.02）。** 此处是按任务的可读进度镜像，`docs/tasks/TASK_REGISTRY.md` 为仓库正式任务状态真源。负责人已批准 D01 作为 T02.01 隔离存储专项前置；T01.04 仍需独立签收。T02.02/03 仅关闭配置和运行存储原语，不代表权限、调度、服务接线或外发完成。D03 敏感字段/权威来源、D04 群聊数据范围、D06 正式生产参数仍待专项确认。D06 的 500 行/chunk、30 秒查询、10,000 对象/run、7/90/365 天仅作为隔离开发及压测的可配置初值，不启用生产策略或清理任务。D09 生产操作未授权。其余组件未满足完整任务验收时不勾选。

更新规则（每次实际完成必须执行）：
- 开始每项任务前重读最新 main、PRP 和规则；在正式任务登记中记唯一任务 ID、主执行角色、worktree/branch、base、exact allowlist、批准和依赖。实施 PRP 明确纳入本进度镜像/registry 更新范围，不擅自修改其他任务。
- 未开始 `[ ] PLANNED`；等待依赖/审批 `[ ] BLOCKED`；开发中 `[ ] IN_PROGRESS`；代码写完但验证未通过 `[ ] TESTING`。只有实际交付物、所要求验证（含最新 head CI 适用检查）及证据齐全，才 `[x] VERIFIED`；负责人签收及合并状态单独记 ACCEPTED/merge commit，不把勾选等同已上线。若回归失败，撤销勾选并记录原因；未批准或 NOT RUN 项保持未勾选。
- 每完成一个任务，在同一已批准任务 PR 内更新 registry 与本 §17（或按项目批准的独立 docs 进度 PR 维护镜像），填写 PR URL/head SHA、实际测试与验收 ID、PASS/FAIL/NOT RUN、负责人确认及剩余风险；同步聊天报告「本轮完成/累计 x/72/下一任务/阻塞」。新会话从 Git 事实恢复。禁止直接写 main 或复用已经合并的旧分支作为实施分支。本项目负责人特批例外：当前尚未合并的 #380 作为自动化建设单一实施分支，按任务边界逐次提交并验证，不另建分支/PR；不扩大权限、业务数据源、生产或实际外发批准。
- 一次只勾选已经验证的任务；T11.01–24 各自独立计数；Axx 组件阶段与最终端到端验收区分。新增需求通过批准变更单更新总数，不偷偷把计划任务计为完成。此清单固定72项；A37/A38 为既有 T12/T10/T01 任务新增验收要求，不另计任务。

### 开发前置检查（不计入72项）
- [x] 五份设计及72项任务清单已编写。
- [x] 样式保护与人事、绩效扩展验收纳入 Rev 3。
- [ ] #380 最新 head CI 与负责人最终验收；负责人于 2026-12-01 明确指定在原 #380 分支直接实施，先合并文档 PR 的前置条件对本分支内纯契约实现不再适用。不得擅自合并 main。
- [ ] D01–D09 按阶段取得批准，确定第一个实施任务的 allowlist、责任人及所需数据源门禁；D01 29 表物理映射及隔离迁移开发已批准，D02–D08 依正文原则推进，D03 逐字段与群聊范围仍待审批，D09 生产操作未批准。

### T01 架构与契约（2/4）
- [ ] T01.01 设计与批准 — BLOCKED；五份设计已具备，但 D03 逐字段与敏感通知用途、D04 群聊/站内权限、D06 正式参数仍需负责人集中签收，不能将原则性开发授权等同设计终审
- [x] T01.02 契约与扩展 ABI — VERIFIED；RuleSpec/Manifest/Extension/Action 严格 schema、版本与 canonical hash、valid/invalid 及 golden fixtures 已完成；57 项定向测试通过，`554cae1` 的 GitHub CI 18/18 PASS。此项仅验收契约，不授权执行或发布。
- [x] T01.03 数据源及能力调查 — VERIFIED；B01–B24 候选源、源码证据、未决权威及逐源批准计划已登记，24 项编号齐全；IAM/飞书既有目录与通道复用边界已调查。所有 Bxx 仍是候选，逐字段血缘、通知用途和实际接入需各自批准，不计作源接入完成。
- [ ] T01.04 执行计划及安全预算 — TESTING；交付/验收：各任务 exact allowlist、责任人、配额/SLA/保留期/审计/部署授权清单；owner 签收

### T02 数据库基础设施（3/4）
- [x] T02.01 存储模型和迁移 — VERIFIED；A18 隔离验收：D01 29 表映射；同步最新 main 后自动化迁移顺延为 0110，接在 0109 后且为唯一 head；ORM metadata 对齐、FK/check/index、非空降级拒绝、空表升降级、旧业务表列未变；隔离 PostgreSQL 从空库到 0109 再到 0110、相关测试 8 passed。`ddce3ed` CI 17/17 PASS 是此前 0107 版本的历史记录；0110 的 `620ab9ed` CI 19/19 PASS。负责人批准本任务使用 D01 专项前置；T01.04 和生产 D09 不随之批准。
- [x] T02.02 配置版本及审计仓储 — VERIFIED；A16/A26 仓储组件：全局关闭态配置与版本读回、规则草稿历史复制、通道停用均有 CAS、命令幂等、脱敏审计和事务回滚；真实授权、启用及撤权属于 T03/T07/T09。
- [x] T02.03 运行存储及并发原语 — VERIFIED；A12/A27 仓储组件：lease/fence、幂等队列、成员窗口冻结、历史/预览分页、多层配额预占/结算及双连接竞争均通过隔离 PostgreSQL；不包含 T07 自动 worker、T08 发送策略或真实外发。
- [ ] T02.04 历史草稿迁移器 — PLANNED；交付/验收：nr2_/nc2_ 映射、dry-run/hash、重复迁移、禁用、旧记录保留；A17；实际迁移另批准

### T03 权限与身份底座（0/4）
- [ ] T03.01 权限 key 与授权主体 — IN_PROGRESS；交付/验收：当前 policy 映射核实，动作权限、rule grant、撤权 fail closed；A09/A19组件
- [ ] T03.02 源/行/字段权限与读执行上下文 — PLANNED；交付/验收：scope 编译、交集、权限缓存失效，preview/export 同控；A04/A09/A22组件
- [ ] T03.03 员工及组织身份适配 — PLANNED；交付/验收：内部 ID、现有 IAM 映射引用、离职/主管/部门/角色解析；A08组件
- [ ] T03.04 渠道绑定、群授权、偏好 — PLANNED；交付/验收：app/tenant scope、目标授权、首选渠道/免打扰、群范围、不可证即拒绝；A09/A28

### T04 统一能力注册（2/4）
- [ ] T04.01 注册中心与版本加载 — TESTING；交付/验收：manifest validator、approved provider allowlist、动态 catalog、缓存失效；A01/02组件
- [x] T04.02 触发器/函数/指标注册 — VERIFIED；typed registry 对精确版本、函数签名/单位/币种、指标 DAG/cycle 和事件/定时触发器声明均做 fail-closed 校验；A03/A25 组件定向 40 passed，合并 0109 后 #380 CI 19/19 PASS。真实 source 批准、IAM 及运行时执行属于 T04.01/T03/T06，不视为本组件已经授权执行。
- [x] T04.03 关系/身份/接收对象注册 — VERIFIED；已批准 catalog 中的关系、基数和跨 scope 键合同，以及接收对象 resolver 的精确版本、来源、角色、权限引用、内部员工 ID 输出合同均 fail closed；A04/A08 组件定向 15 passed，`6ef5ca0` CI 19/19 PASS。真实 IAM 人员解析和发信前目标权限复核仍归 T03.03/T08.01，不在此处冒认。
- [ ] T04.04 动作/渠道/模板组件注册 — PLANNED；交付/验收：capability descriptors、配置 schema、未知插件 fail closed；A25组件

### T05 业务数据读取（1/4）
- [ ] T05.01 provider SDK 与只读查询 — IN_PROGRESS；已实现获批 catalog 的 scan/get/history、同一只读快照跨页扫描、字段/身份权限和输出契约校验；change/aggregate/resolve 与正式源注册尚未实现，暂不勾选
- [x] T05.02 首个真实只读源 — VERIFIED（仅获批 B01 隔离只读范围）；固定 Listing MART 适配器、通用 SDK 的 scan/get、账号与字段权限交集、同一只读快照及有限条件试算经隔离 PostgreSQL 8 passed，`6ef5ca0` CI 19/19 PASS。B01 是 snapshot-only；T05.01 的 change/aggregate/resolve、正式 source 发布与真实通知仍独立阻断。
- [ ] T05.03 数据质量与一致读 — PLANNED；交付/验收：freshness、source revision、缺失/迟到、snapshot/cohort；A03/A22/A29
- [ ] T05.04 跨源 join/aggregate 与影响定位 — PLANNED；交付/验收：依赖索引、逆向 key、基数、有限重扫、时间依赖；A04/A30组件

### T06 核心计算引擎（0/4）
- [ ] T06.01 AST 编译及 schema — TESTING；交付/验收：discriminated union、类型/单位/权限/资源验证、合法及非法 fixtures；A03/A25
- [ ] T06.02 纯函数计算及三态 — TESTING；交付/验收：比较、逻辑、数值/日期、历史窗口、连续、聚合；A03/A29
- [ ] T06.03 规则依赖/分支/动作计划 — IN_PROGRESS；已完成纯函数分支优先级与三态动作键计划；仍缺 reverse deps、grain、获批依赖及运行计划集成，不计完成；A04/A30
- [ ] T06.04 真实只读预览 API — PLANNED；交付/验收：preview run/明细分页、fingerprint、零动作；A06 preview 部分/A31

### T07 自动运行引擎（0/5）
- [ ] T07.01 持久化事件及 fanout — PLANNED；交付/验收：transactional outbox、commit bridge、event schema、冲突隔离；A05/A30
- [ ] T07.02 通用调度/水位/时间周期 — PLANNED；交付/验收：dispatcher、DST slot、deadline/sustained、catch-up；A15/A32
- [ ] T07.03 运行 worker 与增量执行 — PLANNED；交付/验收：bounded scan、lease、cursor 原子推进、跨源重算；A05/A12/A30/A32
- [ ] T07.04 异常实例与历史 — IN_PROGRESS；交付/验收：episode、unknown、恢复、ACK、提醒/升级意图、历史分页；A07组件/A33
- [ ] T07.05 发布/暂停/恢复及补偿 — PLANNED；交付/验收：preview CAS、epoch、baseline、reconcile、旧任务取消；A06/A13/A21组件

### T08 通知动作引擎（0/5）
- [ ] T08.01 动态接收对象解析 — PLANNED；交付/验收：固定/动态/部门/角色/主管/群、去重、缺人诊断；A08/A28
- [ ] T08.02 模板与消息渲染 — PLANNED；交付/验收：模板版本、变量白名单、text/card/table/summary、深链及预览；A19/A34
- [ ] T08.03 汇总、窗口与发送计划 — PLANNED；交付/验收：group/member occurrence、冻结/分片/重验权限；A14/A27
- [ ] T08.04 限流/配额/时间策略 — PLANNED；交付/验收：多层配额 reserve/finalize/release、quiet/cooldown、延期/过期；A15/A27
- [ ] T08.05 通用动作执行与重试 — PLANNED；交付/验收：独立 action/task、sender、unknown/reconcile、开关、fallback；A10/11/13/21

### T09 通知渠道（0/4）
- [ ] T09.01 飞书人员与群适配 — PLANNED；交付/验收：复用现有授权和目录、私聊/获批群、mock/契约测试；真实外发仍 BLOCKED
- [ ] T09.02 钉钉适配 — PLANNED；交付/验收：核实授权/API/群/身份、adapter，未验收不可启用；A10组件
- [ ] T09.03 站内通知适配 — PLANNED；交付/验收：核实已有 inbox/权限；若缺存储另批准设计，不伪造支持；A10组件
- [ ] T09.04 渠道健康/测试发送/真实验收 — PLANNED；交付/验收：健康检查、限额、故障监控、单目标测试、A24每渠道独立签收；真实外发另授权

### T10 前端功能（0/5）
- [ ] T10.01 配置壳与目录/指标 UI — PLANNED；交付/验收：动态字段/类型/函数/关联/指标、简单高级模式；A01/02 UI
- [ ] T10.02 规则编辑与模板 UI — PLANNED；交付/验收：WHEN/IF/THEN、分支、动态对象/渠道策略、模板变量、导入复制；A25/A34
- [ ] T10.03 真实预览、发布、版本 UI — PLANNED；交付/验收：分页明细、预估、确认、CAS、暂停/恢复/归档；A06/16/31
- [ ] T10.04 实例/发送/日志/监控 UI — PLANNED；交付/验收：过滤分页、episode 历史、ACK、受控补发、错误解释、任务中心链接；A23/A33
- [ ] T10.05 旧 UI 兼容切换与 E2E — PLANNED；交付/验收：facade 单写、旧规则只读/禁用、UI E2E、回退开关；A17/23

### T11 业务逐源接入（0/24）
- [ ] T11.01 Listing — PLANNED；交付/验收：对应 B01；逐源审批/适配/真实隔离验收
- [ ] T11.02 新品测评 — PLANNED；交付/验收：对应 B02；逐源审批/适配/真实隔离验收
- [ ] T11.03 新品采购审批 — PLANNED；交付/验收：对应 B03；逐源审批/适配/真实隔离验收
- [ ] T11.04 每日销售 — PLANNED；交付/验收：对应 B04；逐源审批/适配/真实隔离验收
- [ ] T11.05 订单利润 — PLANNED；交付/验收：对应 B05；逐源审批/适配/真实隔离验收
- [ ] T11.06 广告 — PLANNED；交付/验收：对应 B06；逐源审批/适配/真实隔离验收
- [ ] T11.07 产品主数据 — PLANNED；交付/验收：对应 B07；逐源审批/适配/真实隔离验收
- [ ] T11.08 库存/WFS — PLANNED；交付/验收：对应 B08；逐源审批/适配/真实隔离验收
- [ ] T11.09 独立站 — PLANNED；交付/验收：对应 B09；逐源审批/适配/真实隔离验收
- [ ] T11.10 回款对账 — PLANNED；交付/验收：对应 B10；逐源审批/适配/真实隔离验收
- [ ] T11.11 结算利润 — PLANNED；交付/验收：对应 B11；逐源审批/适配/真实隔离验收
- [ ] T11.12 同步与任务中心 — PLANNED；交付/验收：对应 B12；逐源审批/适配/真实隔离验收
- [ ] T11.13 PMC 补货 — PLANNED；交付/验收：对应 B13；逐源审批/适配/真实隔离验收
- [ ] T11.14 PMC 采购计划 — PLANNED；交付/验收：对应 B14；逐源审批/适配/真实隔离验收
- [ ] T11.15 PMC 采购单与到货 — PLANNED；交付/验收：对应 B15；逐源审批/适配/真实隔离验收
- [ ] T11.16 PMC 国内批次 — PLANNED；交付/验收：对应 B16；逐源审批/适配/真实隔离验收
- [ ] T11.17 PMC 国内入库 — PLANNED；交付/验收：对应 B17；逐源审批/适配/真实隔离验收
- [ ] T11.18 PMC 打包审批 — PLANNED；交付/验收：对应 B18；逐源审批/适配/真实隔离验收
- [ ] T11.19 PMC 打包/仓库 — PLANNED；交付/验收：对应 B19；逐源审批/适配/真实隔离验收
- [ ] T11.20 PMC 发货/物流/海外到仓 — PLANNED；交付/验收：对应 B20；逐源审批/适配/真实隔离验收
- [ ] T11.21 售后 — PLANNED；交付/验收：对应 B21；逐源审批/适配/真实隔离验收
- [ ] T11.22 WFS 费用与异常 — PLANNED；交付/验收：对应 B22；逐源审批/适配/真实隔离验收
- [ ] T11.23 清货及运营计划 — PLANNED；交付/验收：对应 B23；逐源审批/适配/真实隔离验收
- [ ] T11.24 跨模块审批/AI 任务 — PLANNED；交付/验收：对应 B24；逐源审批/适配/真实隔离验收

### T12 治理及最终验收（0/5）
- [ ] T12.01 新业务接入门禁 — PLANNED；交付/验收：SDK/契约模板、registry/CI 检查提案、未知 source 扩展验收 A25/A35；规范变更另批准
- [ ] T12.02 安全与故障验收 — PLANNED；交付/验收：A09/11/12/13/19/21/26/27/28/33 全链路证据；无高风险未关闭问题
- [ ] T12.03 性能及留存/恢复 — PLANNED；交付/验收：10/50/200店压测、SLA、备份恢复、留存与 dedupe；A20/A36
- [ ] T12.04 文档、运维和交接 — PLANNED；交付/验收：API/OpenAPI/SOP/help/registry/catalog/CODEX_HANDOFF、运行告警、启停回滚演练
- [ ] T12.05 最终验收与灰度计划 — PLANNED；交付/验收：A01–A36（按明确批准范围）；未验收渠道/数据源标 BLOCKED，单独授权生产迁移/发布/外发

### 每次任务完成回填格式
`任务 ID | VERIFIED/ACCEPTED/BLOCKED | PR URL | head/merge SHA | 实际交付 | 验收编号与测试命令/结果 | 负责人确认 | 未完成/风险`
当前无任何已完成实施任务的证据记录；不得填写虚假 SHA/测试/负责人确认。

## 18. 原分支连续实施授权及首批进度（2026-12-01）
负责人明确要求“你直接在380的分支上完成任务清单”。单分支例外仅限本自动化建设、按任务边界逐次提交；不得修改 main、自动合并、部署、生产迁移或真实发送。五份原设计保持历史 Draft/待决项说明；本节记录实施授权范围：允许不接数据库、不接业务 API、不外发的纯通用契约先行实现。具体 D01–D09、B01–B24 仍按实际证据和门禁处理。不是对全部数据源、权限、物理 DDL 或渠道的无条件批准。

| ID | 状态 | 本轮交付与证据 | 未完成 |
|---|---|---|---|
| T01.01 | IN_PROGRESS，未勾选 | 记录原分支实施授权、最新 main e67984b600c71723b44ff2dc1039aa1a969cdd36、原设计 head e46b9bcc4e48eae40d0c10c136164bfdf747b863 | D01–D09 各阶段决策、完整验收 |
| T01.02 | IN_PROGRESS，未勾选 | 新增 automation/contracts.py，ExtensionRef、ExtensionDescriptor、受限 canonical JSON/SHA-256、严格结构校验及未知业务 fixture；Python 3.13.5/Pydantic 2.13.5 隔离测试 20 passed；compileall PASS；文件 SHA 对照后提交 #380 | 完整 RuleSpec/Manifest/Action 机器 schema、跨引用及插件 allowlist/授权校验、golden fixtures、完整仓库 CI 和 A03/A25 验收 |
| T01.03 | PLANNED，未勾选 | 已有 Listing 候选模型/registry 只读证据 | 全24源、权限及通道复用调查与签收 |
| T01.04及其余 | PLANNED，未勾选 | 本轮未实施 | 按依赖推进 |

本轮 exact allowlist：backend/app/modules/automation/__init__.py；backend/app/modules/automation/contracts.py；backend/tests/modules/automation/test_automation_contracts.py；PRPs/automation-engine.md；docs/tasks/TASK_REGISTRY.md。主执行角色：后端工程师（纯契约子任务）。不修改现有前端、其他模块、迁移、权限、Celery、API router、生产配置。ExtensionDescriptor 只校验声明结构，不等于真实批准、可执行 plugin 注册或 JSON Schema 语义验证；任何 approval_ref 字符串不能作为实际授权。所有能力仍未接线。

验证：隔离容器 /tmp/automation-380/backend 执行 `PYTHONPATH=. pytest -q --confcutdir=tests/modules/automation tests/modules/automation/test_automation_contracts.py` → 20 passed；`python -m compileall -q app/modules/automation tests/modules/automation` → PASS。完整私有仓库 checkout 因当前容器无法解析 github.com 未取得；`bash scripts/ci-preflight.sh all` / Ruff / 完整 pytest / app import / PostgreSQL / 前端 E2E → NOT RUN。当前 PR 保持 Draft，最新 head CI 必须实际验证，不能沿用旧 head 结果。回滚：仅撤销本次独立提交及对应进度记录；无运行时或数据变更。累计已验收任务仍 0/72。

## 19. T01.02 第二批实际交付（2026-12-01）
上一提交 c86b9c87673ed6f9bde29f7c4d48aff8924f90b7 的17项 GitHub 检查全部 SUCCESS（提交前核查）。本次按负责人继续开发授权，将此前暂存的 8 文件补丁交付同一 #380 分支；源补丁 SHA256 d065bac967bc69aa9ce54a771993ac235ca8d2ded9521623327c6b5d3ef346c8，提交前核对原始 blob 与补丁目标 blob。
- [x] ExtensionDescriptor/schema_version 严格类型与 canonical config identity。
- [x] expressions.py 有界 AST 结构、literal/field/metric/compare/logic/function/aggregate/relation 语法。
- [x] rule_spec.py 规则、范围、触发器、接收对象、发送策略、动作/提醒/升级/恢复引用结构。
- [x] manifest.py 业务源、字段、关联、角色、事件和身份键的声明结构。
- [x] 隔离测试再次实际运行 66 passed；compileall PASS。
- [ ] 完整版本锁定、注册能力/权限真实批准及跨引用类型/单位语义编译，按 T04/T06 边界交付；T01.02 golden schema/fixtures 完整性终审。
- [ ] 最新提交完整 CI 及本地全仓 Preflight（当前私有仓库 checkout 不可用；NOT RUN）。
本批仅后端纯契约及对应测试、任务镜像/登记；不新增数据库表、业务接口、注册运行接线、前端或生产写入。T01.02 保持 IN_PROGRESS，累计 0/72。子项勾选仅表示本批实际代码及隔离验证完成，不代表正式任务 VERIFIED。后续不等待无关 CI 才开始隔离开发；PR 合并及正式任务验收仍要求最新提交的适用检查通过。回滚仅撤销本批提交及对应进度记录。

## 20. T01.02 第三批：版本依赖锁与 CI 修复（2026-12-01）
基线 e5a1c5c4af23eda3054ddbd3ffcdf0aea8a27e00 的 backend-if-present 在 job 142586052970 因 Ruff format（rule_spec.py 与 test_automation_expressions.py）失败，尚未进入全量 pytest。本批按日志修复这两份文件的明确格式差异。新增 dependency_lock.py 和 test_automation_dependency_lock.py：收集规则直接结构引用及显式 extension_refs，要求固定版本与 SHA-256 内容哈希，拒绝缺失、冲突、非法哈希，确定性排序；支持未来 HR/绩效 source key，不含业务枚举。真实 registry 权威验证、间接字段/关联/事件/指标/模板组件依赖闭包及语义/权限编译仍待 T04/T06 完成；不可将锁定哈希当授权。前端/数据库/业务模块/生产均不动。
- [x] 直接引用版本锁、缺失/冲突拒绝、哈希验证及隔离 fixture。
- [x] 隔离测试累计 70 passed，compileall PASS，全部4个本批代码文件的 Git blob 对照通过。
- [x] 上一失败 CI 原始日志定位及两文件明确格式修复。
- [ ] Ruff 0.16.5 本地不可用（uvx --offline 无缓存），完整 checkout/preflight NOT RUN；修复和新增代码的最新 CI 必须重新验证。
- [ ] 完整 RuleSpec/Manifest/Action/Extension schema 与 golden fixture 契约终审；T01.02 未勾选。
本批 exact allowlist：backend/app/modules/automation/rule_spec.py、dependency_lock.py；backend/tests/modules/automation/test_automation_expressions.py、test_automation_dependency_lock.py；PRPs/automation-engine.md；docs/tasks/TASK_REGISTRY.md。主执行角色：后端工程师。隔离验证命令：`PYTHONPATH=. pytest -q --confcutdir=tests/modules/automation tests/modules/automation` → 70 passed；`python -m compileall -q app/modules/automation tests/modules/automation` → PASS。累计仍 0/72；不把源码与隔离测试冒认完整仓库验收。旧 head 检查不能代替新 head。

## 21. T01.02 第四批：间接依赖闭包与最新 CI 修复（2026-12-01）
Task ID：T01.02；主执行角色：后端工程师；起始基线：`d761758c351c280f6c3174f758fff8f3eb5c714a`；前置：负责人本次同 PR 实施授权，T01.01 的 D01–D09 专项决定仍各自独立。仅允许修改 `backend/app/modules/automation/dependency_lock.py`、`backend/tests/modules/automation/test_automation_dependency_lock.py`、本 PRP 与 `docs/tasks/TASK_REGISTRY.md`。本批只处理纯契约和 CI，不接数据库、业务源、运行时或外发。

已修复 backend-if-present 在 `test_automation_dependency_lock.py` 的 Ruff 格式错误。依赖收集现覆盖表达式中的 relation 节点、字段/聚合的 relation_path，并要求这些关系有显式版本；`lock_dependency_closure` 对调用方提供的固定注册快照逐层锁定哈希，拒绝缺失、同名多版本和依赖环。注册快照是否有真实批准、权限、语义或可执行实现仍由后续 T04/T06 校验，闭包结果本身不授权发布。合成 HR/绩效 fixture 只用于 A25/A37 的契约验证，不是正式数据源。

本批局部验收：Ruff 0.16.5 `format --check` 和 `check` 覆盖后端 1256 文件，均 PASS；隔离 `pytest -q --confcutdir=tests/modules/automation tests/modules/automation` → 73 passed；全后端 `pytest -q` → 4235 passed、477 skipped（最后一个深度边界测试添加前执行，故隔离测试单独补跑）；`import app.main` PASS；rule-pack PASS。最新提交远端 CI 尚未执行。T01.02 暂为 TESTING，正式进度仍 0/72；T01.03 数据源只读调查已开始，B01–B24 各自的通知用途及权限批准仍缺失，不标完成。对应验收 A03/A25 的结构组件已有测试，完整语义与端到端验收尚未通过。

## 22. T01.02 文档 fixture 与 T01.03 只读证据（2026-12-01）
T01.02：主执行角色后端工程师，基线 `27d1670`（已合入最新 main），前置及批准范围沿用 §21；本批 allowlist 为 `PRPs/automation-engine/rule-execution.md`、`backend/tests/modules/automation/test_automation_documented_fixtures.py`、本 PRP、`docs/tasks/TASK_REGISTRY.md`。修正文档中 repeat 缺少 action_keys 的结构错误，新增机器测试直接解析两份设计文档的三段合成 JSON 示例，`parse_rule`/`parse_manifest` 均成功，候选 source 不被误认为批准。自动化隔离测试 75 passed、Ruff format/check PASS；合入最新 main 后全后端 `pytest -q` → 4274 passed、508 skipped（后续新增三态测试前执行），单一 Alembic head `20261201_0106_walmart_sem_ads`，应用导入、rule-pack PASS。A03/A25 的文档与结构一致性组件已验证，语义/权限/注册实现仍未完成，T01.02 保持 TESTING，不勾选。

T01.03：主执行角色架构师（只读源码调查），基线 `27d1670`；前置为本轮实施授权和最新 main 差异核对；allowlist 仅 `docs/data-sources/decisions/automation-engine-data-source-decision.md`、本 PRP、`docs/tasks/TASK_REGISTRY.md`。目标是逐源记录权威、粒度、身份、权限及通知用途批准缺口。现已对 B01–B24 做源码候选调查，详见数据源决策 §10；B13、B20、B23、B24 尚无已证实的完整权威 read model，所有 Bxx 都缺逐字段血缘、写入方、scope、敏感字段通知用途批准与隔离数据验证。模型存在不等于来源批准。T01.03 状态 IN_PROGRESS，正式进度仍 0/72，不允许真实 source adapter/API/发送。

## 23. T06.02 三态纯函数切片启动记录（2026-12-01）
Task ID：T06.02；主执行角色：后端工程师；起始基线 `27d1670`；前置依赖 T06.01/T05.03 尚未完成，本批仅实现不接业务事实的独立三态布尔代数原语，不冒认完整表达式执行器。allowlist：`backend/app/modules/automation/tri_state.py`、`backend/tests/modules/automation/test_automation_tri_state.py`、本 PRP、`docs/tasks/TASK_REGISTRY.md`。验收条件：AND/OR/NOT 的 TRUE/FALSE/UNKNOWN 真值表、UNKNOWN 原因保留、空表达式拒绝、无外部 IO；全量函数/历史窗口/权限/数据质量仍需前置任务。当前状态 IN_PROGRESS，正式进度不变。

实现记录：三态 AND/OR/NOT 的纯函数计算、UNKNOWN 原因枚举和非法状态拒绝已加入本域模块；合成测试覆盖九组双值真值表、短路胜出、原因传播、非法结果及 100 子条件上限。全自动化隔离测试 87 passed，后端 1277 文件 Ruff format/check PASS。未接 AST 编译器、真实字段、数据库或渠道，故 T06.02 仍为 TESTING，不勾选；A03/A29 仅是纯逻辑组件证据。最新提交远端 CI 待实际结果，不以本地测试代替。

## 24. T04.01 已批准能力快照校验切片启动记录（2026-12-01）
Task ID：T04.01；主执行角色：后端工程师；起始基线 `e35add1`；前置 T01.02 结构契约已有局部测试，T02.02/T03.02 仍未完成。本批仅实现纯内存的启动/发布前快照校验，不接持久化、权限或业务读取，不冒认完整注册中心。allowlist：`backend/app/modules/automation/catalog.py`、`backend/tests/modules/automation/test_automation_catalog.py`、本 PRP、`docs/tasks/TASK_REGISTRY.md`。验收条件：缺权威批准验证器默认拒绝；候选/停用/重复版本拒绝；implementation 与 adapter 必须在部署代码显式 allowlist；未知版本不可降级到最新；合成新业务无核心硬编码。完整版本化存储、真实批准、字段权限及缓存失效需后续任务。

实现记录：纯内存 `build_catalog_snapshot` 接受显式部署 allowlist 和调用方权威批准验证器，缺任一条件即安全拒绝；已检查重复身份、跨 source 描述符与 manifest 哈希覆盖、未知版本、嵌套配置被后续改写等。合成人事/绩效 key 可通过同一泛型接口登记，不含业务专项分支。隔离测试累计 93 passed、Ruff format/check PASS。当前没有真实批准验证器、数据库版本存储、权限上下文和运行时加载，因此 T04.01 仍为 TESTING，A01/A02 只是组件测试，不勾选；构造 synthetic verifier 绝不代表正式批准。

## 25. T04.02 计算能力类型注册切片启动记录（2026-12-01）

Task ID：T04.02；主执行角色：后端工程师；起始基线 `6ce395e`；T04.01 的快照合同已有局部测试，但权威批准/持久化/权限尚未齐备。本批只实现离线的函数签名与指标依赖 DAG 校验，不加载生产能力、不执行公式、不把 T04.02 冒认为完成。exact allowlist：`backend/app/modules/automation/computation_registry.py`、`backend/tests/modules/automation/test_automation_computation_registry.py`、`backend/tests/modules/automation/test_automation_rule_spec.py`（T01.02 golden hash）、`docs/BACKEND_MODULE_CATALOG.md`、本 PRP、`docs/tasks/TASK_REGISTRY.md`。验收：仅从已通过 CatalogSnapshot 版本加载函数/指标声明；签名和单位/币种有类型；指标必须精确锁定依赖；缺失版本、循环、重复定义及过大 DAG 拒绝；无动态代码执行；合成人事/绩效测试无核心业务分支。后续触发器注册、真实批准/权限/数据读取待前置任务。

实现记录：`computation_registry.py` 仅解析已通过 catalog 准入的精确版本声明，函数参数、返回类型、确定性与最大成本有严格契约；指标绑定根源、grain、表达式及已注册版本，DAG 的缺失依赖、循环与过深链被拒绝；金额币种与参数类型不符被拒绝。后续读取时重新校验 catalog 哈希，避免已登记声明被嵌套修改。合成人事和绩效 fixture 不使用真实业务源；自动化隔离测试 108 passed、锁定依赖完整后端预检 4307 passed / 508 skipped / 3 既有 warnings，后端 Ruff format/check 1281 files、应用导入和 rule-pack PASS；远端 CI 待本批提交后核。本任务仍缺触发器、真实批准、权限和运行时注册，状态 TESTING，不勾选。

## 26. T06.01 离线字段类型与权限语义校验切片（2026-12-01）

Task ID：T06.01；主执行角色：后端工程师；起始基线 `db4ba26`。本批 exact allowlist：`backend/app/modules/automation/semantic_validation.py`、`backend/tests/modules/automation/test_automation_semantic_validation.py`、本 PRP、`docs/BACKEND_MODULE_CATALOG.md`、`docs/tasks/TASK_REGISTRY.md`。仅验证已准入的 catalog/source 快照内的字段、指标和函数表达式；调用方必须提供字段权限验证器，缺少验证器一律拒绝；未实现的 relation/aggregate/list 操作一律拒绝。验收条件：合成合法条件可推导布尔类型；未知/越权字段、混币、非布尔条件拒绝；指标嵌套不能绕开字段权限；无 SQL、IO、生产数据或外发。完整 IAM scope、真实 provider、关系/聚合成本及可执行计划仍受前置任务和 D01–D09 门禁限制，不能视为已实现的规则发布。自动化隔离测试 118 passed；现有锁定 Python 3.13 虚拟环境直接运行的完整后端检查 4317 passed / 508 skipped / 3 既有 warnings，Ruff 1283 files、应用导入及 rule-pack PASS。`ci-preflight.sh backend` 包装器在本沙箱无法写入 `~/.cache/uv`，其 `uv sync --frozen` 未执行；本批未声称该命令通过。最新 CI 待提交后核。当前仅局部组件 TESTING，正式进度仍 0/72。

后续独立补强：同一离线组件增加整份 RuleSpec 的 scope、主条件、恢复条件、每个分支条件与 detection_grain 字段检查。测试验证不能利用未检查分支或未知检测键绕开权限；自动化隔离测试 120 passed，完整后端 4319 passed / 508 skipped / 3 既有 warnings，Ruff 和应用导入通过；远端 CI 待本提交核验。此检查仍非完整发布许可。

## 27. T01.04 静态执行成本切片（2026-12-01）

Task ID：T01.04；主执行角色：架构师/后端工程师；起始基线 `1805d1d`。exact allowlist：`backend/app/modules/automation/static_budget.py`、`backend/tests/modules/automation/test_automation_static_budget.py`、本 PRP、`docs/BACKEND_MODULE_CATALOG.md`、`docs/tasks/TASK_REGISTRY.md`。仅统计作用范围、条件和各分支的 AST 节点、函数 max_cost 与指标递归展开；未知版本拒绝，指标递归依赖必须先由注册组件校验。D06 配额制度尚未批准，因此调用方必须显式传入受权威验证器确认的成本上限；缺失上限、验证器或批准即拒绝，不采用建议值当正式政策。合成测试覆盖精确计数、传递指标、缺失版本与无批准上限；自动化隔离测试 123 passed、现有锁定 Python 3.13 虚拟环境完整后端 4322 passed / 508 skipped / 3 既有 warnings，Ruff 1285 files、应用导入和 rule-pack PASS。该成本不包含来源 scan、跨源 fanout、查询耗时、消息配额或实际 SLA，不能独立授权规则发布。完整 T01.04 仍缺各任务最终 allowlist、配额/保留期/SLA/审计和 owner 签收，状态 TESTING，正式进度仍 0/72。

## 28. T04.03 离线关系结构校验切片（2026-12-01）

Task ID：T04.03；主执行角色：后端工程师；起始基线 `0787be4`。exact allowlist：`backend/app/modules/automation/relation_registry.py`、`backend/tests/modules/automation/test_automation_relation_registry.py`、本 PRP、`docs/BACKEND_MODULE_CATALOG.md`、`docs/tasks/TASK_REGISTRY.md`。本批仅对已通过 catalog 快照的 source manifest 关系做结构校验：精确目标版本、双侧 scope 键完整映射、join 键类型及唯一性/cardinality；无法证明的 N:M 关系拒绝。不得执行 join、访问真实业务表、注册收件人或授予字段权限。验收：合成来源允许合法 1:1 / 1:N / N:1 关系；缺范围、错类型、无唯一性证明、缺目标版本均安全拒绝；源快照变更在后续查询时被发现。完整关系审批、反向定位、受权身份解析、数据范围和实际查询待 D02/D03 与 T03/T05 前置任务，不能标记 T04.03 完成。

实现记录：仅对 synthetic source manifest 建立离线关系索引；双侧 scope 映射、join 类型、声明唯一键和版本检查通过后可读取原声明，快照嵌套修改后拒绝。N:M、缺 scope、错误目标类型或无法证明的 1:1 均安全拒绝。自动化隔离测试 131 passed、现有锁定 Python 3.13 虚拟环境完整后端 4330 passed / 508 skipped / 3 既有 warnings，Ruff 1287 files、应用导入和 rule-pack PASS；未执行关系查询、收件人解析或实际数据读取。状态 TESTING，正式进度仍 0/72。

## 29. D01–D08 授权后的物理存储、IAM 与静默基线切片（2026-12-01）

负责人批准 D01 的 29 项新 `automation_*` 物理表映射及隔离迁移开发；D02 复用 IAM 且不扩张其他业务权限；D03 允许调查和开发 24 源，但具体字段/敏感通知用途仍需批准；D04 渠道可开发和隔离测试但不可真实外发；D05 首次静默；D06 参数可配置且推荐值待审；D07 旧规则/记录保留、迁移后禁用；D08 可做专项测试。D09 生产迁移、部署、真实通知及数据处理未授权。具体映射与零业务表影响见 `physical-storage-decision.md`。

本切片起始 main `d05eb64536763cd2c3ddc23dca721ab0b0239b59`，旧唯一 Alembic head `20261201_0106_walmart_sem_ads`。新增 `0107` 迁移在**临时 PostgreSQL 16 隔离库**从空库完整升级成功；29 张表、关键 FK/唯一/CHECK、复合 rate bucket PK、8 个自动化 IAM key 且零旧角色授权、两个运行/外发开关默认关闭、非空拒绝降级、空表降级并重新升级由专项测试验证。新增 IAM 组合授权要求自动化操作 key、原源权限、账号范围及字段权限共同通过；旧业务读权限不能由自动化 key 推导。纯 episode 逻辑覆盖首次确定观测静默、UNKNOWN 不恢复、去重、恢复/再开及旧观测拒绝。全局设置缺失时默认关闭，初始化幂等。

自动化离线测试本切片 `140 passed / 1 skipped`（该 skip 为需显式隔离库 URL 的迁移测试，已单独在隔离 PostgreSQL 执行 `1 passed`）；迁移 head 测试更新后完整后端 `4339 passed / 509 skipped / 3 既有 warnings`，Ruff 和 rule-pack PASS；最新远端 CI 待提交后核验。T02.01、T02.02、T03.01、T07.04 均未完成全部依赖/验收，**不勾选**，正式计数仍 0/72。迁移未在生产执行；未修改前端、业务表、旧系统或环境配置，未触发同步/外发。后续先完善事务仓储、模型及并发，再完成真实源字段审批、运行与 UI 全链路。

## 30. T02.02/T02.03 事务仓储切片（2026-12-01）

在同一 #380 分支追加 `rule_draft_repository.py` 和 `run_repository.py`。规则创建默认 disabled，重复命令返回首次 ID，重复 key 不同内容拒绝，并与脱敏审计和回执在同一事务内。草稿保存要求已有规则、CAS 修订号、结构合法 RuleSpec、调用方提供的依赖锁及范围快照；同一命令在一笔调用方事务内追加新版本（不改旧版本）、改草稿指针、写脱敏审计和幂等回执。相同 key/相同请求返回首次结果，不同请求返回冲突；并发保存按规则行锁串行，旧修订号拒绝。0107 迁移新增四张版本表的 UPDATE/DELETE 拒绝触发器，隔离库已验证规则版本不能被改写或删除。此仓储**不发布规则**，不将调用方提供的锁/范围视为权威批准；正式 API 前仍需 T03/T04 校验。

运行仓储仅提供到期 run 的 `SKIP LOCKED` 租约与 fence、精确发布版本/epoch 门禁，以及持有有效租约时的终结操作。缺全局设置或 runtime=false 时不认领；没有创建正式运行队列、窗口、历史分页、配额预占或 Celery 接线，不能启用自动运行。隔离 PostgreSQL 合成测试覆盖事务回滚、幂等/CAS、两连接并发争用、默认关闭、租约令牌与失效后拒绝；迁移专项另检查索引及约束数量，最新专项 `5 passed`。完整后端 `4339 passed / 513 skipped / 3 既有 warnings`；Ruff `1299 files already formatted` 与 check、rule-pack、diff check PASS。T02.02、T02.03 仍为 IN_PROGRESS，不勾选；正式完成还需权限/发布集成、配置审计及上述运行存储余项。D09 仍禁止。

## 31. 0107 空库链与权限目录回退兼容性（2026-12-01）

额外从全新空隔离库复跑完整 Alembic 链时发现：历史 `0038` 迁移动态导入当前 IAM permission catalog，因当前 catalog 已包含 8 个自动化 key，空库执行到 `0107` 时原始 INSERT 会碰到重复 key。未修改历史迁移。`0107` 改为遇到现有 key 时保留该行，并逐项验证权限类型、模块、页面、动作、风险级别和启用状态；不匹配则显式失败。降级无法辨认该权限行究竟来自 `0038` 还是 `0107`，所以在无角色授权前提下保留权限定义，避免删除历史迁移创建的数据；自动化表依旧空表才可降级。

修复后全新空隔离库从初始迁移升到唯一 `0107` PASS，实查 29 张 `automation_*` 表、4 个版本保护触发器、0 个原角色授权。另一个隔离库执行非空降级拒绝、空表降级及重升、规则事务/CAS/并发和 run 租约共 `5 passed`。这不是生产迁移授权；最新 CI 与完整 API/运行链仍待完成。

## 32. T03.01 IAM 数据范围绑定补强（2026-12-01）

自动化授权不再接受调用方传入的账号可见集合，而是直接调用现有 Integration Sync 数据范围依赖读取已配置账号全集与持久化 IAM 用户/角色的 `source_account` scope，再与自动化动作权限、原业务源权限和字段权限求交。缺账号、权限或 scope 时拒绝；合成测试及现有 IAM 依赖交集测试 `5 passed`。这只覆盖带 `source_account_ref` 的候选来源，店铺、员工、部门、群聊及其他业务数据范围仍需 T03.02/03 和 D03/D04 逐源决策；尚无对外路由或真实业务读取，不把此组件算作 T03.01 全部完成。

## 33. 自动化迁移的 autogenerate 防误删（2026-12-01）

当时 29 张新表由 0107 和事务 SQL 仓储管理，尚未注册完整 ORM metadata。为防止下一次 Alembic autogenerate 把这些已存在表当作“未映射”而生成 DROP，`alembic/env.py` 曾仅在比较阶段忽略**数据库已反射且 metadata 未映射**的 0107 精确 29 张表，不影响正常 upgrade/downgrade；其它未知 `automation_*` 表仍会被报告。测试动态核对 env 列表与迁移列表均为 29 且完全相同，Alembic scaffold 定向测试 `14 passed`。隔离库执行 `alembic check` 后，自动化表的差异建议为 0；仓库其余历史 schema 与 metadata 存在 667 条差异，因此该命令整体不通过，不能声称全库 autogenerate 干净。此临时保护已由 §39 的完整 metadata 取代。正式迁移继续手工审查且禁止凭 autogenerate 直接执行生产 DDL。

## 34. T02.02 默认关闭配置的创建审计（2026-12-01）

首次创建 `automation_settings` 的关闭态 singleton 时，同一调用方事务追加脱敏 `automation_audit_events`；重复初始化不追加审计，失败事务整体回滚。要求明确 actor 与 request ID，未提供则拒绝。隔离 PostgreSQL 验证默认双开关关闭、只写一次审计及回滚后配置/审计均无持久化记录。此组件不提供启用、发布或真实发送能力；T02.02 的正式配置 CAS、策略版本与审计完整链仍待完成。

## 35. 0107 迁移的 CI 回归门禁（2026-12-01）

新 0107 迁移加入后，原 CI 中两处 `alembic upgrade head` 验证仍把唯一 head 写死为 0106，导致 AI runtime 与 Walmart order identity PostgreSQL 作业失败。现将仅这两处**升级到 head 后**的期望改为 0107；历史定点升级/降级断言仍保持原 revision。另增独立 PostgreSQL 16 作业，使用空的 `automation_isolated_ci` 库升级到 head，运行 5 个自动化迁移、事务、并发和租约用例，明确拒绝 skipped。`201d01e` 的 GitHub 检查为 17/18 PASS，新自动化 PostgreSQL 作业通过，但前端通用检查失败；公开日志 API 返回 403，只有通用 exit 1 注释，实际失败阶段待查。本地隔离 Node 24 完整前端 preflight 通过（Vitest 659 passed，Playwright 31 passed/7 skipped）。不能把本地通过冒充 GitHub 全部 PASS，也不能在缺错误日志时推断前端失败根因。

## 36. T02.03 运行历史安全分页（2026-12-01）

`list_rule_runs` 在已有 IAM 授权的调用方事务内按 `rule_id` 查询，使用 `(created_at,id)` 键集游标和 1–100 行上限；只返回 run ID、状态、创建/到期/结束时间和符合安全格式的错误码，不读取授权快照、对象键或业务载荷。隔离 PostgreSQL 验证两页顺序、规则隔离、非法游标/错误码拒绝及事务回滚。当前无 HTTP 路由，不能据此开放运行历史给用户；完整 T02.03 仍缺队列创建、窗口、预览分页和配额预占。

## 37. T01 契约及调查任务终审、T02.02 关闭态策略版本（2026-12-02）

T01.02 对 `RuleSpec`、`SourceManifest`、`ExtensionDescriptor`、`Action` 的版本、严格字段、canonical hash 和有效/无效 fixture 完成核对；定向测试 `57 passed`，本轮开始前的 `554cae1` GitHub CI `18/18 PASS`。T01.03 的 B01–B24 候选源调查与逐源批准计划覆盖 24/24，IAM/飞书复用边界已记录。两项按独立任务验收标记 VERIFIED；不代表 24 个源已批准、接入或可通知。T01.01 的最终待决项签收、T01.04 的生产预算/完整执行计划、T02.01 的 29 表 ORM metadata 仍未满足完整验收，保持未勾选。

T02.02 追加关闭态策略保存：`automation_settings` 行锁与修订号 CAS、策略版本递增、脱敏审计和幂等回执置于调用方同一事务；参数仅可保存到运行及外发均关闭的配置行。500 行/chunk、30 秒、10,000 对象/run 与 7/90/365 天仅用于隔离开发和压测，不能视为正式生产政策，也不触发清理。合成校验覆盖有界严格类型；本地一次性 PostgreSQL 16 从空库升至 0107 后，自动化迁移/事务专项 `6 passed`，包括 CAS、重放、审计和 ROLLBACK；该测试库未连接生产。正式发布授权和 API 仍需后续实现。T02.02 继续 IN_PROGRESS。

## 38. T04.02 触发器版本声明与源字段约束（2026-12-02）

在现有函数签名和指标 DAG 注册组件中增加类型化触发器声明：事件型声明必须锁定来源版本、事件名与事件版本，字段变化型必须声明且验证字段，定时型不能带事件标识；输出必须为不可空布尔值，未知源/事件版本/字段安全拒绝。合成定向测试 `21 passed`，不读取真实业务源、不调用外部 API。T04.02 的离线合同已补齐，但 T04.01 权威批准、持久化/权限上下文和运行时注册仍未完成，故 T04.02 继续 TESTING，不把合成批准断言当成正式能力开放。

## 39. T02.01 29 表 SQLAlchemy metadata 对齐（2026-12-02）

为 0107 已批准的 29 张独立 `automation_*` 表补齐静态 SQLAlchemy `Base.metadata`，覆盖字段类型、可空性、默认值、PK、FK、唯一约束、CHECK 和索引；Alembic 与应用 model registry 均显式导入。删除 §33 只供过渡使用的 29 表 autogenerate 忽略名单，未知表仍正常报告。一次性隔离 PostgreSQL 16 上执行 0107 升降级及事务专项 `3 passed`，其中 metadata 测试逐表比对字段、可空性、外键结构、约束和索引。对该隔离库执行 Alembic metadata comparison，自动化表差异为 `0`；不代表仓库其他历史表均无差异。`ddce3ed` 的 GitHub CI 17/17 PASS。迁移前后原业务表列清单相等断言与隔离 PostgreSQL 专项通过。未改 0107 历史迁移、旧业务表或生产库。负责人已批准 D01 作为本任务的专项前置，T02.01 按 A18 验收；T01.04 执行计划和 D06 生产预算仍独立待签收。

## 40. T02.03 运行队列写入及 CI 专项断言修复（2026-12-02）

`enqueue_evaluation_run` 仅在全局运行开关打开、规则状态为 active、精确发布版本和 epoch 匹配时插入一条 PENDING run；同一触发身份幂等返回原 run ID，不同时间或授权快照复用身份则拒绝。输入长度、UTC 感知时间和 JSON 快照大小有界；所有操作留在调用方事务，失败或回滚无持久化 run。隔离 PostgreSQL 事务测试覆盖关闭态、草稿、旧 epoch、重复、冲突和回滚；本地自动化 PostgreSQL 套件共 `8 passed / 0 skipped`。此方法不启用调度，也不授权调用方自行提供正式权限快照；T02.03 仍缺窗口、预览分页与配额预占。

本次代码定稿后的本地后端全量测试 `4350 passed / 516 skipped / 4 warnings`；跳过项未计通过。Ruff format/check、rule-pack 与 `git diff --check` PASS。

提交 `602b7ec` 的 GitHub 自动化 PostgreSQL 作业失败原因已由公开日志确认：新增 metadata 测试使实际用例数从 6 增为 7，工作流仍断言恰好 6 项；测试本身未失败。工作流现改为至少 8 项且零 skipped，与新增运行队列测试一致。最新提交的 CI 待重新验证，不把旧失败描述成通过。

## 41. T02.02 全局配置读回合同（2026-12-02）

在关闭态配置的 CAS 写入、幂等回执和审计基础上增加严格类型的 `read_policy_snapshot`：尚未配置时返回无策略，不把空 JSON 解释为生产批准；保存后读回修订号、策略版本、配额、留存及 canonical hash。数据库数据若不符合同一版本的类型合同则显式拒绝。隔离 PostgreSQL 的同事务读回与回滚测试通过；配置 API、权限校验和正式启用仍属于后续任务，不能因为可读回而启动调度或清理。T02.02 等待 T02.01 最新 CI 和仓储终审。

## 42. T02.03 预览安全分页（2026-12-02）

运行仓储增加预览摘要键集分页：必须同时给出规则 ID、run ID 和调用方从现有 IAM 解析出的非空 scope 集合；SQL 在读取时按 scope 过滤，返回结果状态、安全原因码和观察时间，不加载对象键、原始证据、接收人或业务载荷。游标与页大小有界，未知规则、无 scope、非法结果均安全拒绝。隔离 PostgreSQL 测试验证跨 scope 隐藏、两页读取、规则隔离及事务回滚。此仓储函数不是 API；当前没有服务端 IAM 取数与字段权限定稿，不能把调用者自填的 scope 当作正式授权。T02.03 仍缺聚合窗口和配额预占的事务闭环。

本次代码定稿后的后端全量回归 `4350 passed / 516 skipped / 4 warnings`，Ruff format/check、rule-pack、`git diff --check` 通过；跳过项未计通过。

## 43. T02.03 聚合窗口身份存储（2026-12-02）

增加独立的事务仓储 `open_aggregation_window`：只有全局 runtime 开启、规则精确发布版本和 epoch 有效、通道已启用且 ready 时，才能建立一个 OPEN 窗口。相同身份重复请求返回同一 ID；窗口终止时间改变或窗口已冻结时显式拒绝；输入时间必须带时区且结束晚于开始。隔离 PostgreSQL 合成测试验证默认关闭、草稿、未启用通道、幂等、冲突、冻结及回滚，自动化 PostgreSQL 仓储全套 `9 passed / 0 skipped`，CI 专项明确纳入窗口测试。后端全量 `4350 passed / 517 skipped / 4 warnings`，Ruff format/check 和 rule-pack PASS；跳过项未计通过。函数不接收业务数据、不发送通知，所有写入仅在调用方事务；生产调度保持禁用。T02.03 仍缺成员入窗/冻结及配额预占，保持 IN_PROGRESS。

## 44. T02.02 历史规则复制为新草稿（2026-12-02）

`copy_historical_rule_to_draft` 从同一规则的既有不可变版本读取定义，经现有 `parse_rule` 与 `save_rule_draft` 重新验证并追加新版本；调用方必须重新提供经过当前权威校验的依赖锁和 scope 快照，不沿用历史授权。旧版本、发布指针及原有 Run 均不改。隔离 PostgreSQL 测试覆盖不存在的历史版本拒绝、历史定义复制、新快照、幂等回放、审计及事务回滚，定向 `3 passed`。该方法仅是仓储能力，尚无 IAM 授权服务或 API；T02.02 的配置/通道并发、撤权及 A26 完整验收仍需补齐，保持 TESTING。

## 45. T02.02 两管理员配置 CAS 争用（2026-12-02）

隔离 PostgreSQL 双连接并发测试让两个管理员基于相同 revision 修改关闭态全局策略：第二个事务等待行锁，第一笔提交后只第一笔成功，第二笔得到 `SETTINGS_REVISION_CONFLICT`；最终 revision/policy_version 均为 2，运行和外发开关仍关闭，仅有一条成功审计及一条命令回执。测试使用合成身份并在结束时清理隔离库记录；自动化 PostgreSQL 仓储全套 `10 passed / 0 skipped`。通道 CAS、撤权及正式权限服务尚未验收，T02.02 继续 TESTING。

## 46. T02.03 配额桶与预占事务原语（2026-12-02）

新增 `quota_repository.py`，在调用方事务内按 scope、策略桶和窗口复用 PostgreSQL 复合主键桶，锁定桶后检查显式上限并预占 action 尝试。全局 runtime/outbound 未启用、action 非待发送、规则版本或 epoch 不再有效时拒绝；全局开关在调用方事务内取共享锁，防止检查后、预占提交前被并发关闭；同一尝试幂等，变更数量冲突。受理后可转已消耗，明确拒绝可释放，网络结果未知保持占额且不能直接释放；重试消费不会重复计数。`limit` 必须由后续权限/策略服务按批准版本提供，本仓储不把 D06 隔离初值当正式政策，不负责外发。隔离 PostgreSQL 覆盖默认关闭、草稿、超额、UNKNOWN 保留、消费、释放及 rollback，全套仓储 `11 passed / 0 skipped`，CI 专项已纳入；后端全量 `4350 passed / 519 skipped / 4 warnings`，Ruff 与规则检查通过。多层 bucket 统一预占已按稳定键排序并使用事务保存点，任一层超额会撤销本次全部新增占额；T02.03 仍需多 worker 竞争、聚合成员与冻结及正式服务接线，保持 IN_PROGRESS；D09 生产自动运行和外发仍禁用。

## 47. T02.03 聚合成员与冻结事务原语（2026-12-02）

`add_aggregation_member` 以窗口行锁串行化成员入窗与冻结；仅允许 OPEN 且成员 scope 与窗口一致。相同 occurrence/member/source revision 可幂等重放，变更来源版本拒绝覆盖。`freeze_aggregation_window` 对非空窗口按有序成员身份和来源版本生成 SHA-256 manifest，并在同一事务中将状态置为 FROZEN、递增冻结版本；冻结后不能再入窗。隔离 PostgreSQL 测试覆盖空窗口、scope 越界、重复/冲突、冻结及事务回滚。当前没有接入真实来源或发送；权限快照、正式服务接线属于 T03/T07/T08，不能从仓储通过推断为已完成。

## 48. T02.03 双连接配额竞争验收（2026-12-02）

在一次性隔离 PostgreSQL 中以两个真实连接争用同一上限为 1 的合成配额。首个事务预占且未提交时，第二个事务遇到 PostgreSQL 锁超时 `55P03`；首个事务提交后第二个连接重试得到 `QUOTA_LIMIT_REACHED`，桶内仍只有 1 个预占。测试限定 `APP_ENV=test` 和 `automation_isolated_*` 数据库，并清理合成数据；CI PostgreSQL 专项要求至少 12 个用例且不允许跳过。T02.03 的运行存储与并发原语独立验收完成；自动调度、真实源/权限上下文、发送策略和外部渠道仍由后续任务交付，D09 未授权。

## 49. T02.02 通道停用的 CAS 与审计（2026-12-02）

新增 `channel_repository.disable_channel`，只提供停用：按 `channel_id` 锁定通道行、检查 expected revision，原子置 `enabled=false` 并递增 revision；同事务记录脱敏审计和幂等命令回执。相同命令重放返回原结果，不同请求复用 key 拒绝。隔离 PostgreSQL 覆盖单事务回滚及两个管理员争用：第二个事务不能抢锁，首个提交后旧 revision 拒绝，最终仅一条审计。没有启用通道、配置凭据或网络请求入口。T02.02 的配置版本与审计**仓储**任务独立验收；真实 IAM、撤权、发布与发送继续由 T03/T07/T09 负责。CI PostgreSQL 专项增至 14 个用例且不接受 skipped；D04/D06/D09 仍待批准。

## 50. T03.01 执行时 IAM 撤权复核（2026-12-02）

自动化动作、来源和字段权限在执行时同时核对请求 Principal 与当前持久化 IAM 用户/角色；用户停用、角色授权撤回或超管降级均拒绝旧 Principal 快照，账号范围也使用复核后的 Principal 求交。合成定向测试 `7 passed`，隔离 PostgreSQL 用真实 IAM 角色权限删除验证旧快照无法继续访问；隔离 PostgreSQL 专项 `15 passed / 0 skipped`，后端全量 `4352 passed / 523 skipped / 4 warnings`，Ruff、rule-pack 和 diff 检查通过。CI PostgreSQL 专项纳入此用例且不接受 skipped。该组件尚未接入真实自动化路由、规则级授权及发送前复核，T03.01 保持 IN_PROGRESS；不把单次事务内权限复核解释为跨事务权限锁定。

## 51. B01 Listing 首批真实读模型接入（2026-12-02）

负责人批准仅 `source_account_ref + store_id + item_id` 内部键、`listing_status`、`wfs_available_quantity`、`calculated_at` 用于隔离只读试算。数据源决策 §11 已限定权限与用途；`data_pages/automation_listing_source.py` 只从现有 L9 Listing MART 按账户和稳定业务键进行参数化、限页读取，先复核自动化预览动作权限、原 Listing 页面权限及当前 IAM 账号范围。返回值仅含获批字段；NULL 状态和库存原样保留，不把缺失当零；`calculated_at` 只表示 MART 新鲜度。没有外部 API、同步、业务表写入、公共路由或真实通知。隔离 PostgreSQL 实表测试覆盖两账户隔离、键集分页、精确取键、NULL、未授权拒绝及 rollback；自动化隔离套件 `16 passed / 0 skipped`，后端全量 `4352 passed / 524 skipped / 4 warnings`，Ruff、rule-pack、diff 检查通过。T05.02 仍待通用 provider SDK、注册和规则试算闭环，暂不勾选。

## 52. B01 只读条件试算与回滚验证（2026-12-03）

`automation/listing_preview.py` 在独立 PostgreSQL `REPEATABLE READ, READ ONLY` 事务内扫描已批准的 Listing MART 字段，设置本地 30 秒语句超时、单页 500 行与单次 10,000 行开发上限，结束时始终 rollback；只返回匹配、不匹配和未知的聚合数量。条件只允许已批准的 `listing_status`、`wfs_available_quantity`、`calculated_at`，不允许在表达式中读取标题、价格或内部键；NULL 库存保持 UNKNOWN，不作为零库存。比较/布尔三态计算由共享 `automation/evaluation.py` 执行，Listing 仅提供获批字段解析；尚未实现的函数、关系和聚合 fail closed，不另起 Listing 专用规则算法。测试使用合成账户和隔离数据库，覆盖真实 MART 查询、账号拒绝、扫描上限、聚合结果、原始行保持及 PostgreSQL 拒绝写语句，最终定向 `12 passed / 0 skipped`。这不是公开 API、正式规则发布或事件/历史源，`calculated_at` 不充当源 revision。T05.02 仍缺通用 provider SDK、获批 catalog 注册与完整规则试算；T06.02 仍缺通用数值、日期、历史窗口及聚合计算，均继续 TESTING。旧本机虚拟环境缺少锁定的 `pypdf`，曾使无关财务 PDF 测试失败；改用 `/private/tmp` 中按 `uv.lock` 离线创建的独立虚拟环境后，共享计算初版后端全量 `4358 passed / 525 skipped / 4 warnings`；最终静态校验补丁经定向 12 例、Ruff 与 rule-pack 复核，最新 CI 待执行。

## 53. 通用获批源只读 SDK（2026-12-03）

`automation/provider_sdk.py` 仅从已核验的 `CatalogSnapshot` 选择固定代码绑定的 adapter。`scan`、`get_by_keys` 和 `scan_snapshot` 逐次复核自动化预览动作、来源账号及所有返回字段（含内部身份、范围、revision 和 as_of）的现有 IAM 权限；请求不能提供 SQL、表名或动态模块。PostgreSQL 事务设为 `REPEATABLE READ, READ ONLY`，按 manifest 设置语句超时并始终 rollback；跨页扫描在同一事务内执行，超页、超总数、重复或乱序键、越账号/越字段返回、无进展游标均拒绝。未声明的能力返回 `UNSUPPORTED_CAPABILITY`，未实现 change/aggregate/resolve 不伪装成已接入。合成获批源在独立 PostgreSQL 测试验证只读拒写、权限传递和跨页一致性；自动化套件 `185 passed / 0 skipped`。后端全量在最终取键顺序补丁前 `4362 passed / 530 skipped / 4 warnings`；最终定向套件已复测通过。B01 Listing 尚无权威 source revision，仍是受控本地预览，不得借 SDK 将它标记为正式 approved manifest 或开放真实通知。T05.01 继续 IN_PROGRESS；T05.02 继续 TESTING。后端全量、CI 状态以后续执行结果为准。

补充：`history_snapshot` 只在 manifest 声明 history 且配置窗口上限后可用，按源业务时区限制请求窗口，并分开传入历史窗口和运行快照时间；固定对象键允许多个观察版本，但拒绝重复 `(object_key, as_of, revision)`、越账号/越字段/越版本返回和截断。所有历史分页在同一个 `REPEATABLE READ, READ ONLY` 事务内，始终 rollback。隔离 PostgreSQL 自动化套件更新为 `188 passed / 0 skipped`，后端全量 `4362 passed / 533 skipped / 4 warnings`。历史业务日期过滤及参数化查询仍由获批固定 adapter 实现；当前没有真实历史源、自动通知或生产读取。 change cursor 必须先有获批的可重放源和 provider revision 比较规则，aggregate/resolve 还需已审核的聚合口径与人员/群权限契约；目前不能用字符串游标大小、页面数据或假接收对象补齐。

## 54. T07.04 异常状态的原子持久化切片（2026-12-03）

`episode_repository.record_episode_observation` 将现有首次静默、TRUE/FALSE/UNKNOWN 转移纯函数接入 `automation_instances` 与追加式 `automation_instance_history`。同一调用方事务内先锁全局运行开关、精确发布规则和有效 run 租约，再锁定目标 instance；按版本、epoch、fence、规则根来源和观察 key 拒绝失效 worker、preview run、跨源写入、旧观察或同 key 不同内容；新 episode 清空旧 ACK 与提醒槽。每次有效观察同时更新 instance 与不含商品明细的历史；首次基线不生成通知动作，运行开关默认关闭。隔离 PostgreSQL 合成测试覆盖禁用、基线、重复、进入、未知、恢复、错误租约、旧观察和整事务 rollback；自动化套件 `189 passed / 0 skipped`，完整后端 `4362 passed / 535 skipped / 4 warnings`，CI 同款隔离 PostgreSQL 专项 `18 passed / 0 skipped`；Ruff、rule-pack、diff check 通过。新增按当前 IAM 派生 scope 过滤的键集历史分页仓储，仅返回状态/时间摘要，不返回对象键或 evidence；隔离 PostgreSQL 验证跨 scope 隐藏及翻页。此切片不包含完整 T07.04 的 ACK、提醒/升级策略或 T07.03 worker 接线，也不启用调度、外发或生产操作；正式任务仍为 IN_PROGRESS。

## 55. T04.01 持久化活跃来源版本加载（2026-12-03）

`catalog_repository.load_approved_source_catalog` 从 `automation_sources` 和活跃 `automation_source_versions` 的同一 SQL 快照读取候选，逐项核对 approved 状态、精确版本、manifest 中的来源/owner/contract/authority/approval 字段、SHA-256 checksum 和固定 adapter allowlist；缺少权威批准验证器直接拒绝，批准引用字符串本身不算授权。每次调用重新读取数据库，不使用可能过期的进程缓存；可按精确 source key 选择，未知或候选版本安全拒绝。隔离 PostgreSQL 合成测试验证成功加载、缺批准、非 allowlist、错 checksum、候选版本、未知源及事务 rollback；自动化套件 `190 passed / 0 skipped`，CI 同款 PostgreSQL 专项 `19 passed / 0 skipped`，定向 mypy、Ruff 和 diff check 通过。该代码是未开放路由的加载原语，尚无真实 owner/admin 批准证据、运行时 IAM 权限上下文、实际 provider 绑定或真实源开放；B01 的 `calculated_at` 不能充当权威 revision。T04.01 仍为 TESTING，不将合成 verifier 视为真实批准。

## 56. T06.01/T06.02 有界比较运算切片（2026-12-03）

共享表达式执行器增加精确列表成员、文本包含/前缀和日期前后比较；语义校验仅接受与已授权字段类型一致的同类型非空列表，不猜类型或时区。缺失值保留 UNKNOWN，类型不匹配保留 INVALID；关系、聚合、未获批准字段及不支持的函数继续拒绝。Listing B01 预览维持自身更窄的运算符白名单，不因共享引擎扩展而开放文本包含。合成测试覆盖正反列表、大小写精确匹配、时间比较、缺失和类型不匹配；隔离 PostgreSQL 自动化套件 `193 passed / 0 skipped`，完整后端 `4365 passed / 536 skipped / 4 warnings`，Ruff、rule-pack 和 diff check 通过。尚缺完整算术、历史窗口、连续/聚合及发布时实际 IAM 语义，T06.01/T06.02 仍为 TESTING。

## 57. B01 Listing 只读 SDK 适配切片（2026-12-03）

`automation/listing_adapter.py` 将既有 L9 `mart_listing_management_current` 的获批首批字段接入通用 `ProviderReader` 合同。它只读账号/店铺/Item ID 内部键、平台状态、WFS 库存和 MART 计算时间；MART UUID 仅作分页游标，不进入记录字段或通知正文。`snapshot_revision` 是对这些获批值的技术指纹，库存变化时会变化，但不是同步事件序列或源事件时间，不声明 change/history 能力。`ProviderReader` 在同一隔离 PostgreSQL 只读快照内执行账号和字段权限复核、跨页 scan、精确 get_by_keys；测试用合成批准 verifier，不注册真实 source，不开放路由或外发。隔离自动化套件 `194 passed / 0 skipped`；后端全量 `4365 passed / 537 skipped / 4 warnings`。单测试涵盖两账号隔离、NULL 库存、字段白名单、版本指纹变化和冻结快照；CI PostgreSQL 专项加入此测试，至少 20 项且零 skipped。T05.02 仍缺真实权威 source approval、正式权限/版本注册及完整规则试算，维持 TESTING；`calculated_at` 和技术指纹均不能替代可靠事件 cursor。

## 58. T06.03 分支动作键计划切片（2026-12-04）

`automation/evaluation.py` 在既有三态求值器之上，按 priority 升序、同级按规则原始顺序生成 `first_match` 或 `all_match` 的分支键与 enter 动作键。条件未知或尚有可能改变选中分支的未知结果时不生成动作键；其他阶段动作不在此计划内。它不读取业务数据、不解析接收人、不发送，也不绕过来源权限和版本校验。合成测试覆盖优先级、并列顺序、未知阻断和 all_match；定向 27 passed，自动化套件 168 passed / 29 PostgreSQL opt-in skipped，后端全量 4368 passed / 537 skipped / 4 warnings，Ruff/rule-pack/diff PASS。T06.03 仍缺 reverse deps、grain 与获批运行计划集成，保持 IN_PROGRESS；正式完成数仍为 5/72。

## 59. 最新 main 合并后的验收层级与集中决策（2026-12-04）

原 #380 分支已合并 main `93662808e1cab0bcce78ce176d6c4be0db329f9b`。main 占用 0107–0109，自动化迁移改为唯一 0110，`down_revision` 指向 0109；隔离 PostgreSQL 已从空库升到 0109 再升 0110，相关仓储及迁移测试 8 passed，未操作生产。原 §58 的 5/72 是该切片当时的历史进度，以 §17 和任务登记的最新状态为准。

验收层级不改变 72 项数量或 A01–A38 标准：组件任务以其原定合同、隔离测试及适用 CI 关闭；模块集成任务必须验证真实权限、数据和事务接线；全系统 E2E 留在 T12；生产迁移、开关及真实外发留在 D09 和各渠道专项授权。不能拿生产未启用阻止已验证的离线组件关闭，也不能用合成批准代替真实来源批准。T04.02 的触发器/函数/指标类型注册是离线组件，T04.01 的权威批准与 T06 的执行不是它的验收替代项；其他任务仍按各自缺口判断。

| 待负责人决定的具体事项 | 推荐决定及安全默认 | 影响任务 | 未批准时 |
|---|---|---|---|
| D03：B01 Listing 从隔离试算进入正式只读预览时，`calculated_at` 只证明 MART 刷新；能否提供可重放来源 revision、事件提交时间及 source owner 批准证据？ | 暂只允许已批准的账号/店铺/Item ID、平台状态、WFS 库存、MART 更新时间在隔离库读取；正式实时变化/通知须由 Listing owner 提供权威 revision、字段血缘及批准记录。 | T04.01、T05.02/03、T07.01/03、T11.01 | 不注册正式 source，不发布通知规则 |
| D03：B02–B24 每个来源的具体字段、业务粒度、权限键、时效和通知用途是什么？B13/B20/B23/B24 还缺可信 read model。 | 按数据源决策文档 §1/§10 的逐源编号签收；每源仅开放经业务 owner 核对的非敏感字段和现有 scope，敏感金额/人员/群聊默认不开放；无 read model 的源先保持候选。 | T01.01、T04.01、T05.03/04、T11.02–24 | 候选源不进入 catalog 或运行计划 |
| D04：飞书群是否允许看跨店、财务或个人数据？钉钉身份/群 API 和通用站内 inbox 的权威载体由谁提供？ | 群授权按应用、来源、scope、字段、到期时间显式审批；默认仅员工私聊隔离 mock，钉钉与站内 adapter 不启用真实发送，确认权威载体后再接。 | T03.03/04、T08.01、T09.01–04、T12.03 | 群/钉钉/站内真实投递关闭 |
| D06：正式每页读取、单次对象数、查询超时、留存和发送配额采用什么预算？ | 500 行/chunk、30 秒、10,000 对象/run、7/90/365 天仅作隔离压测初值；提交隔离 p95/容量和受保护记录清理结果后再批准生产值，默认关闭清理及发送。 | T01.01/04、T05.01、T07.03、T08.04、T12.04 | 不启用生产调度或清理 |
| D09：生产迁移、部署、真实读取和外发何时授权？ | 先完成 A01–A38 适用隔离验收、权限与渠道单独签收，再按独立维护窗口审批；本 PR 不执行。 | T09.04、T12.02–05 | 保持全部生产开关关闭 |

已批准的 D01 物理表、D02 不扩权、D05 首次静默、D07 旧记录保留与 D08 专项测试无需重复询问；它们不自动批准上表事项。T01.01/T01.04 仍需相应负责人签收，不能因表格写出建议而勾选。

T04.03 的原前置 T03.03 属于真实员工身份解析，不阻止纯声明合同的组件验收；T05.02 对 snapshot-only B01 仅依赖 T05.01 已实现的 scan/get 和现有关系合同，未实现的 change/aggregate/resolve 不属于该首源能力。此依赖分层不减少 T03.03、T05.01 或 A08/A22 后续验收。
