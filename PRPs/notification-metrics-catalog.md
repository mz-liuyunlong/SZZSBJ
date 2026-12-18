# 通知指标目录 P1 PRP

- Status: Approved for local implementation and isolated synthetic verification（2026-12-18 项目负责人本次直接指令，授权记录见数据源决策）。
- Task: notification-metrics-p1；主执行角色：架构师；模块：notification_rules。
- Worktree: `D:/projects/SZZSBJ-notification-p1`；branch: `codex/notification-metrics-p1`；base: `f04cf538fe59ee2283a718ce36c8ae7c6fabf3b5`。
- 数据源决策：`docs/data-sources/decisions/notification-metrics-catalog-decision.md`，READY_FOR_PRP，P1 范围无待决数据集。
- 施工输入：项目笔记《通知-全量交付》 implementation PRP、catalog/owner/acceptance v1.5；主树设计 v3 只读参考，不复制 dirty 实现。

## Goal / Why / Scope

在现有设置→业务配置→通知规则配置唯一采购逾期指标，保存与回读草稿、恢复版本、合成模拟；投递恒为0。避免新草稿污染旧版本读取，先交付隔离维护能力。页面保持 building/testing，全部验收后交审；无新增导航或第二套后台。

本期不做激活、事件生产、真实 DWS 扫描、补扫、收件人目录、外发、生产迁移/部署、其余11指标。1560未批准，不写入注册表生效值；真实刷新与覆盖/as_of识别留P2。新草稿收件配置默认空，不请求 live targets；旧规则兼容，测试时拦截其外部目录调用。

这是一个用户明确指定的端到端通知配置切片，跨 API/既有页面/隔离迁移与文档；若文件超过20个，原因是同一规则契约与回滚依赖必须共同可验收。原子回滚边界为：停写→隔离metric草稿→回退代码；旧规则保留，不混其他业务模块。最终 Git 发布由负责人执行。

## 冻结 API 与权限契约

前缀 `/api/business-rules/notification-rules`。基线 CRUD 在空后缀，不另加 `/rules`。统一 `{success,data,error,meta,request_id}`，目录 meta=null；Pydantic response_model / OpenAPI 必备。

| Method/path（前缀后） | request / response / permission |
|---|---|
| GET /pages | data=[{page_key,label,permission_key,metrics_count}]；缺目录权限403；缺源权限空；两层齐唯一页 |
| GET /metrics?page_key=... | data=指标数组；字段字典见决策；未获批/不可见为空，不提供include_unapproved |
| GET /fields | 原FIELDS契约保持，metric_alert不加进旧FIELDS |
| GET 空后缀 | 旧列表形状不变，metric规则须复核源页权限 |
| POST 空后缀 / PUT /{rule_id} | 扩展RuleSpec可选page_key/metric_key；新规则三键严格匹配；200；enabled=false |
| GET /{rule_id}/versions | 保持版本元数据，metric规则服务端复核源页权限 |
| POST /{rule_id}/restore/{version} | 原版本恢复生成新草稿版本；重新校验注册表、权限及维护门禁 |
| POST /simulate | {rule:RuleSpec,samples:[{object_key,facts}]}；沿用total/matches/unknowns/no_matches/results；新结果可加delivery_count=0与每行渲染预览 |

目录权限 `page:settings:fee-rules:view`，指标权限 `page:pmc:purchase-board:view`；通配授权沿用现有实现。旧规则动作门禁不退化。新规则写/恢复沿用 write_perm，模拟沿用既有read_perm并复核指标权限（不发消息）；不新增权限模型，不写死角色名。

错误码：422 `NOTIFICATION_METRIC_NOT_APPROVED` / `NOTIFICATION_METRIC_PAGE_MISMATCH` / `NOTIFICATION_METRIC_EVENT_MISMATCH` / `NOTIFICATION_METRIC_FIELD_UNREGISTERED` / `NOTIFICATION_METRIC_OPERATOR_UNSUPPORTED`；新规则enabled=true在DB前409 `NOTIFICATION_METRICS_DISABLED`；迁移缺失409 `NOTIFICATION_STORAGE_UNAVAILABLE`；维护停写409 `NOTIFICATION_RULE_MAINTENANCE`。旧接口错误保持。新增静态路由先注册。

## 纯合成引擎契约

只有overdue_days、stage_code、wfs_not_ready可作自定义条件。硬准入stage_code∈S2/S3/S4且store_attributed=true且overdue_days>0，规则只能缩小。正例S3/5/true；S9、0、false分别反例；必需事实缺失或非法类型→unknown（不借默认值命中）。类型/运算符来自注册表；旧规则仍走FIELDS。范围只接受决策的四维，模板仅condition_fields及event_key/message，不暴露额外facts。simulate不连接业务库/外部API，不写任何投递行；未知计数单列。额外测试指标只能通过测试注入，实际注册表始终一项。

## 隔离、迁移与 V2 夹具契约

基线 Alembic revision=`20261215_0122_woo_site_coverage`。新迁移固定文件 `backend/alembic/versions/20261218_0124_notification_quarantine.py`、revision=`20261218_0124_notification_quarantine`、down_revision=0122完整revision；不创建/修改/导入dirty 0123。

最小表ops_notification_rule_quarantine保留原ID/event_key/version/完整原始行JSON、操作者、时间、理由、恢复结果/冲突差异。写入新metric草稿前验证迁移存在。维护锁必须跨进程生效：保存、更新、版本恢复与隔离/恢复使用相同PostgreSQL事务 advisory lock；维护停写状态必须持续覆盖回滚窗口（仅进程锁/仅脚本运行期间锁不够）。实际持久门禁为0124同迁移的 `ops_notification_rule_maintenance`（control_key=`notification_rule_write`，初始false），禁止引入P2运行表。操作需要显式actor/reason及隔离环境确认（CLI由 `backend/scripts/notification_rule_quarantine.py` 提供）。

隔离定位nr2_规则且metric_key非空并event_key=metric_alert；锁行后同事务原样备份并移除，失败整体回滚。恢复保留原标识，比版本取大、记录冲突；相同版本不同内容不得静默覆盖。重复操作幂等。未恢复资料存在时downgrade失败关闭。旧字段/targets/规则/legacy模板列表可读，旧队列metric_alert仍422 EVENT_NOT_ALLOWED。

V2未在指定提交内。仅独立合成兼容夹具模拟其sync_failed草稿/绑定引用/版本快照和投递哨兵，验证隔离前后不变；不得搬运2d16/notification-runtime/主树dirty文件，不声称运行过原0123实现。验收报告须明示P1-05采用专门夹具替代，完整V2运行回归待其批准代码基线，不把缺失代码写成已通过。

## 文件归属与实施顺序

所有写入仅本工作树；不改.env、old-system、依赖锁、CI、生产配置、共享旧树。

| 成员 | 唯一写入归属 |
|---|---|
| architect | 本PRP、决策、docs/tasks/TASK_REGISTRY.md、通知API/SOP/操作/验收交付文档、docs/data-registry/DATA_INTERFACE_REGISTRY.md、CODEX_HANDOFF.md、.planning/current与本地证据 |
| backend | backend/app/modules/notification_rules/**、新0124迁移、backend/scripts/notification_rule_quarantine.py、backend/tests/modules/notification_rules/**、必要backend/tests/db/test_alembic_scaffold.py；不改业务连接器运行代码 |
| frontend | frontend/src/api/notificationRulesApi.ts及定向测试、frontend/src/pages/settings/NotificationRulesPanel.tsx及新增专属子组件/定向测试、frontend/src/pages/data-center通知目录API文档及apiDocsMockData.ts注册、现有帮助映射内容、frontend/e2e/通知专用spec |
| verifier | 隔离工具链及本地证据目录；全量验收与环境准备，不覆盖工程师源文件；测试补充先协调归属 |
| reviewer | 只读审查与审查报告；发现交由对应文件owner修复 |

依赖：t1→环境t2与前端t4；t2→后端t3；t3+t4→文档t5→验收t6→独立审查t7→集成t8。维护迁移/门禁必须先于新草稿写入开放。

可用项目本地Skill：后端按backend/AGENTS读取backend-module-designer；前端按frontend/AGENTS读取react-component-architect；官方文档查询、Playwright本地合成验收可用；不引入高风险外部Skill/自动部署。第三方API用法由实现成员核对当前安装版本官方文档。

## Component Reuse Plan / Docs

复用BusinessConfigPage→NotificationRulesPanel、MainLayout、PageShell、已有API客户端、条件编辑器及Ant Design表单/Select/Alert/Modal/Empty/Spin；先读组件目录。页面/指标异步加载、空态、失败重试、权限态分别展示；切换确认后重置条件/恢复/分支/收件人/策略；无启用入口，明确“仅保存草稿”“合成模拟，不发送”。既有PageShell帮助入口接通知SOP，数据中心API文档同步。

### 帮助接线范围澄清（2026-12-18 captain 确认）

frontend 另负责 BusinessConfigPage 通知 tab 的 PageShell `headerActions` 帮助链接与定向测试，以及 `frontend/public/help/notification-metrics-catalog.html`；若确有需要，仅修改 navigation 对应精确条目。帮助 URL 固定 `/help/notification-metrics-catalog.html`，新标签打开，内容与 architect 负责的 `docs/sop/notification-metrics-catalog.md` 对齐。不全面改造 MainLayout 的 page.help 消费；全局 `/help/onboarding` fallback 保持。数据中心 API 文档注册仍由 frontend 独占，Markdown API 文档由 architect 写入 `docs/api/notification-metrics-catalog.md`。

## 验证命令与验收

Python3.13、uv，Node24/npm；禁止替换项目工具链。verifier先提供隔离PG环境，以随机schema/专用合成库运行，绝不复用.env。

从backend执行：`uv sync --frozen`；`uv run pytest tests/modules/notification_rules -q`；`uv run pytest tests/db/test_alembic_scaffold.py -q`；`uv run ruff check app/modules/notification_rules tests/modules/notification_rules`；适用格式/import检查；隔离PG0122→0124→0122→0124及有数据拒绝降级、失败注入/并发门禁用例。

从frontend执行：`npm ci`；`npm run test -- --run src/pages/settings/NotificationRulesPanel.test.tsx src/api/notificationRulesApi.test.ts`（按实际新增专属测试补充）；`npx tsc -b --pretty false`；`npm run lint`；`npm run build`；`npm run test:e2e -- <通知专用spec>`。package.json无typecheck脚本，不能把--if-present当验证已执行。

根目录最终真实运行 `bash scripts/ci-preflight.sh all`、`git diff --check`；如基线/环境阻塞，保留原始原因，执行其余适用检查，不吞错、不关测试、不修改CI。

验收逐项CAP-01空目录（测试注入零获批）、02双层权限、03非法规则422、04纯模拟；P1-01保存/渲染、02切换重置、03错误重试、04无启用、05旧草稿及V2专门夹具、06事务隔离、07旧读取器、08legacy模板/队列、09版本恢复、10幂等/故障/完整隔离记录、11权限、12合法非法保存、13直调启用拒绝、14降级资料保护。所有投递0。未跑/跳过不算通过。最终报告保留PR/CI待负责人发布事实。

## P1 实现与文档记录（2026-12-18）

实现：t3（backend）落 `metric_registry.py`、`engine.py` 扩展、`router.py` 目录/权限/模拟/保存校验、
`quarantine.py`、0124 迁移与 CLI；t4（frontend）落 `NotificationRulesPanel` 目录/模拟/帮助接入、
`notificationRulesApi.ts` 类型与客户端、`notificationMetricsApiDocs.ts` 注册及 Playwright。
文档：`docs/api/notification-metrics-catalog.md`、`docs/sop/notification-metrics-catalog.md`、
`docs/delivery/notification-metrics-catalog-acceptance-matrix.md`、
`docs/delivery/notification-metrics-catalog-handoff.md` 与 `docs/data-registry/DATA_INTERFACE_REGISTRY.md`。
上述实现经 t6 独立验收 CAP-01～04 4/4、P1-01～14 14/14 PASS；t7 F-01 经 t9 修复、t11 复跑 89 passed、
t10 复审 verdict=pass 关闭；t8 集成复核完成。未合并/部署。环境基线限制见验收矩阵（0122 stamp →
0124 → 0122 → 0124；全链被0036 blocking）；V2 仅专门夹具。
