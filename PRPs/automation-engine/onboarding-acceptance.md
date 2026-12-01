# 新业务接入规范及验收标准（AUTO-PRP-05）
> Status: Draft / Owner Approval Required / Implementation: NOT AUTHORIZED
> Baseline: e67984b600c71723b44ff2dc1039aa1a969cdd36 (main, PR #377); 2026-12-01。
> 本文件只用于方案验收，不是实现、迁移、外发或部署许可。五份文件须作为同一设计包审查，冲突时以 AGENTS.md 和已批准的数据契约为准。

关联 [总体 PRP](../automation-engine.md)、[数据库](database-design.md)、[数据源协议](../../docs/data-sources/decisions/automation-engine-data-source-decision.md)、[规则执行](rule-execution.md)。本文件是拟议的未来开发门禁，不修改或替代 AGENTS.md、AI_DAILY_RULES.md，不代表已经启用 CI 检查。

## 1. 责任矩阵和接入步骤
| 责任 | 业务 owner | 自动化 owner | IAM/集成 owner | 项目负责人 |
|---|---|---|---|---|
| 业务事实/口径/数据源决策/粒度 | 主责 | 校验契约 | 协作 | 审批 |
| approved provider、manifest、事件与变更测试 | 主责 | SDK/validator、通用测试 | 权限协作 | 审批范围 |
| 通用规则/调度/实例/执行/界面 | 不改核心 | 主责 | 安全审查 | 验收 |
| 人员、群、渠道、凭据、权限 | 提供角色关系 | 使用接口 | 主责 | 授权 |
| 配置具体通知规则 | 业务管理员 | 提供能力 | 校验授权 | 高风险审批 |
1. 新业务立项评估可通知对象、字段、事件、数据质量和负责人；无需求可声明 not_applicable + 理由，禁止自动暴露全部字段。
2. 遵照数据源门禁：只读调查、完成独立 Source Decision，确认权威/时区/币种/粒度/映射/写入方/新鲜度/权限；owner 决定 READY_FOR_PRP 后才开始 provider/API 实施。
3. 复用现有 Data Interface Registry、field dictionary、指标字典；按 AUTO-PRP-03 提供 manifest + approved adapter。已有 adapter 提供且获批的字段，只登记配置；新读取方式由业务 owner 实现 adapter，不碰引擎。需要事件触发则事务 outbox 或批准的可重放协议；否则只允许支持的定时/preview。
4. 提供合同测试：字段类型/语义、scope 隔离、key 唯一、版本兼容、空/过期/迟到、分页稳定、关系基数、角色解析、事件幂等。登记证据、owner、状态。业务变更不自行添加通知字段。
5. 自动化 catalog 校验、批准、动态加载；配置 UI 自动出现字段和支持的操作符。业务管理员配置 WHEN/IF/THEN/FOLLOW UP、模板、收件人及分组，真实只读预览；经授权发布。外发默认关闭。
6. 停用/升级数据契约先列依赖、迁移预览、批准发布；breaking 变化阻断引用，旧版本及日志保留。现有项目规范/CI 门禁的实际变更另立批准 PR，不在本 docs PR 实施。

## 2. PMC 接入演示（验收用候选，不是现有字段）
现有 PMC purchase/domestic/replenishment 已有模块；采购 registry 的 dws_purchase_board/dws_purchase_sku_cycle/dwd_purchase_plan 是候选源。未核实实际字段和生产数据。用隔离 synthetic provider 验证机制，真实字段验收另批。
| 配置场景 | 触发/条件 | 动作与预期 |
|---|---|---|
| 待采购超时 | 时间触发；已批准待采购状态且等待>24h | 采购负责人，按人汇总；达到时间无新业务写入仍触发 |
| 采购逾期 | 预计交期已过3天 AND 实收<采购数 | 每日提醒、72h升级主管、恢复通知 |
| 到货率 | received_qty/purchase_qty*100，低于80%；分母0未知 | 配置衍生指标，不增加 PMC 列 |
| 打包审批 | 审批状态变化/等待超时（有可靠事件时） | 当前审批人；ACK 不改变审批 |
| 低库存+未采购 | Listing 销量、库存、PMC 采购按已批准关联和粒度 | 同时通知运营及采购；跨店 scope 不串、1:N 不重复累计 |
| 新的假想 PMC supplier-quality 模块 | 仅提交 approved provider manifest 和 contract tests | 自动出现字段/角色，已有运算与渠道无需改核心 |
以上阈值由管理员配置，不是业务政策。新增缺失业务事实需业务 owner 独立开发；不得用虚假零值替代。测试新增一个完全未知 source（不同 grain），证明核心无业务枚举、前端无硬编码、无需新通知表/列；若新增 provider 则允许业务 adapter 代码，规则配置本身无需部署。

## 3. 验收矩阵（未来实现阶段，全部未运行）
| ID | 可复现输入与操作 | 预期 |
|---|---|---|
| A01 | 注册未知 source 及 enum/date/decimal 字段，审核发布 | UI 自动出现、运算类型正确；核心 evaluator diff=0 |
| A02 | 添加已暴露 optional 字段、改中文 label；禁用字段 | 新字段可选，旧规则稳定；breaking 变化列依赖并阻断发布 |
| A03 | AND/OR/NOT、U、0 分母、混币、无历史、过期；非法 AST/超深/任意 SQL | 三态正确，非法配置拒绝，无外发/无代码执行 |
| A04 | 商品跨店重复 SKU，1:N 多采购行 | 严格 scope+grain；不串店，不重复汇总；缺映射 unknown |
| A05 | 同 rule 事件与定时重复，重复/乱序事件、同 ID 不同 hash | 一次 episode/slot，旧事件不覆写，冲突隔离 |
| A06 | 首次启用已有异常，preview后发布默认模式 | 静默基线；存量发送另确认，preview 0 action/0 send |
| A07 | 正常→异常→持续→升级→ACK→恢复→再次异常，插入 stale | 提醒/升级/恢复一次；ACK 独立；未知不恢复；第二 episode |
| A08 | 员工换负责人、离职、店铺新增、固定/动态 scope | 动态规则仅授权范围更新；历史不变；未绑定阻断 |
| A09 | 超管建立财务通知→普通员工/未批准群/敏感字段 | 发送前权限交集拒绝；预览/API/日志/导出均不越权 |
| A10 | 飞书+钉钉选中，模拟其中一个明确失败 | 仅失败 task 重试；已成功不重复；未验收渠道禁用 |
| A11 | Provider 成功后 Worker 崩溃，超时或 HTTP 429 | UNCERTAIN 先核验，429 限流退避；不盲重发，不伪造已读 |
| A12 | 多 Worker 并发 claim、lease expiry、Redis flush 隔离测试、Beat restart | PG 状态恢复，fence 拒绝旧 Worker，cursor 无漏推进 |
| A13 | pause/切版本/撤销授权发生在 queue 与 send 之间 | 未发送任务取消/阻断；in-flight 明确审计，不承诺撤回 |
| A14 | 30条对象、3负责人、跨窗口多渠道 | 每人权限内合并，deterministic window/group key，无重复成员 |
| A15 | 跨午夜 quiet hours、DST、LA 业务日、错过调度 | UTC 存储，业务日正确，slot dedupe，bounded catch-up |
| A16 | 导入规则模板、复制、并发编辑、回滚历史版 | 禁用草稿、schema/权限验证、CAS冲突、发布新版本 |
| A17 | nr2_ 旧草稿迁移两次，包含未知字段及旧 nc2_ | 幂等，禁用、保留历史，缺映射列异常，无自动发送；旧路由不改 |
| A18 | 空 schema upgrade/downgrade、新表含记录尝试降级 | 单 Alembic head，非空拒绝破坏性回滚，原业务表列数不变 |
| A19 | 无权限用户访问 API、伪造 ACK/外部事件、模板注入、日志含 secret | 鉴权拒绝、回调重放拒绝、转义、秘密不出日志 |
| A20 | 10/50/200店规模隔离压测，100规则、1万对象/轮候选 | 分块/公平调度、不对每规则全表扫、不阻塞现有任务；测量真实 p95/资源 |
| A21 | 关全局/渠道/规则开关，重启所有自动化 worker | 无新外发，状态保留，旧通知队列及业务运行不受影响 |
| A22 | 原业务页面销量/利润/PMC数量与通知读数对照 | 同 grain/时点/公式/单位，缺数据标未知，不重算业务 |
| A23 | 完整页面 E2E：新建→真实隔离数据预览→发布→模拟送达→暂停→记录查询 | API实连隔离环境，不以静态 demo 冒充；loading/error/empty可用 |
| A24 | 真实飞书单员工/批准群，钉钉及站内各自验收 | 另授权；验证身份、权限、消息ID、用户确认；区分受理/实际送达；未验收关闭 |

## 4. 实施阶段准入/退出（Rev 2，以总 PRP §13 的任务 DAG 为准）
| 阶段/任务包 | 进入门禁 | 退出证据（组件验证非端到端签收） |
|---|---|---|
| S01 T01 架构与契约 | 本 docs 授权，后续实施另授权 | 五份设计批准、schema/ABI、实际 allowlist、待决项及数据源调查 |
| S02 T02 存储 | 设计及 DB PRP 批准 | A18/26/27 组件；迁移器 T02.04 等 T04/T06/T08.01 后交付 A17 |
| S03 T03 权限与身份 | IAM owner 批准、基础仓储 | A08/09/19/28 后端合同；preview 前完成读权限 |
| S04 T04 注册中心 | T03 scope/身份 | A01/02/25 后端 catalog/扩展合同；UI 验收留 S10 |
| S05 T05 读取与首源 | B01 独立 READY_FOR_PRP；provider SDK | A04/22/29 真实隔离 read model；T05.04 依赖 T06.01 编译合同 |
| S06 T06 编译与预览 | T05.01/02、T03 权限；T05.04 后完成分支计划 | A03/04/06 的 preview 部分、A31；不提前验收启用运行 |
| S07 T07 运行 | T06 编译/preview、DB runtime | A05/07/12/13/15/30/32/33 的 runtime 组件；动作测试留 S08 |
| S08 T08 动作 | T07 runtime、T03身份；T08.01 可提前 | A08/10/11/14/19/27/28/34 模拟渠道，零真实外发 |
| S09 T09 渠道 | T08、独立 IAM/渠道 PRP | 飞书合同及真实单目标/群另授权；钉钉/站内分别 A24，未验收禁用 |
| S10 T10 UI | 对应 API/运行契约、至少隔离飞书通道验收 | A01/02 UI、A06/16/17/23/31/33/34 全流程；迁移/切换另批准 |
| S11 T11 业务逐源接入 | Bxx 单独 READY_FOR_PRP；可提前并行 provider | B01–B24 逐源证据，PMC 与跨源 A22/30/35；未批准保持 BLOCKED |
| S12 T12 治理、性能、最终验收 | 批准范围内前项完整 | A01–A38 适用全链路、A20/36压测/留存/恢复、SOP/Registry，owner 签收 |
各阶段可拆多个实施 PR，当前只一个设计 PR。全局/渠道/规则三级开关，逐源/逐渠道发布，先 shadow 再启用，小范围试点；失败立即停外发并保留记录。不要把 PRP merge 当实现批准。

## 5. 性能与运维验收建议（待批准，非现有测量）
隔离环境基准：10/50/200店、100规则、每轮1万对象、并发4 worker；记录 query count、scan rows、p50/p95/p99、DB/CPU/内存、queue lag、业务任务 baseline 对照；建议同源分块复用查询、单查询30s上限、常规 rule preview p95 首屏≤3s（异步给 run ID）、有效事件 p95 入队≤60s、发送不计 provider 网络延迟；系统不可丢事件，超预算可延期并告警，不放宽权限/去重。最终规模、SLA、配额、保留由 owner 评审后锁定；无实际压测不得宣称达标。运行 dashboard 显示 source freshness、due lag、queue backlog、uncertain、failed、quota blocked，异常中心支持精确查因，不通过同一失败规则无限通知。
验证命令：repo root bash scripts/ci-preflight.sh all，适用时 rules/backend/frontend；隔离环境后端 Ruff/pytest/Alembic、PostgreSQL/Redis workflow、前端 lint/typecheck/test/build/E2E；OpenAPI、registry、SOP、secret/old-system scope 检查，具体脚本按当时仓库核实。每项记录 PASS/FAIL/NOT RUN、SHA、证据与限制。只验 docs diff 不等价于功能测试。

## 6. Owner 验收清单
- [ ] 总架构、29表职责、无需修改业务表、稳定数据契约和 JSONB 边界认可。
- [ ] 确认首次启用静默、复用 IAM 和任务中心、跨群敏感字段策略、失败/未知发送处理。
- [ ] 确认数据源 gate 未通过时不能进入业务 API 实施；按源批准，不把现有 READY_FOR_PRP 扩大授权。
- [ ] 确认飞书先用已授权应用；钉钉/站内接口及权限待独立验收。
- [ ] 确认性能/配额/保留期建议与实施阶段。
- [ ] 另行给实施授权（本次仅设计 PR，未改代码/数据/配置，未执行测试）。
验收最终判据：新增合规 PMC/其他业务 adapter 后，核心规则引擎/通用 UI/通知 schema 无专项改动，管理人员可创建和变更业务规则而不部署。若需新事实、新运算能力或新外部渠道，仅标准扩展点另行实现与批准；不承诺任意无数据的规则。所有真实生产操作单独审批。

## 7. 补充强制验收 A25–A36
与原 A01–A24 共同构成 38 项验收矩阵（原36项及 §9 新增2项）。全部仍为 planned，未执行。
| ID | 操作与输入 | 必须通过标准 |
|---|---|---|
| A25 扩展 ABI 与 schema | 以 AUTO-PRP-04 §7 合法 fixture、完整无升级/含升级恢复分支；新增未知 source、trigger、function、resolver、action、channel、template component mock adapter；再输入非法 schema | 通用 catalog/UI 发现全部 descriptor，核心无专项枚举或改动；合法结构通过，非法引用/循环/混币/越权拒绝；未来非通知动作默认禁用 |
| A26 配置、命令幂等 | 两管理员并发修改 settings/rule/channel，重复相同 Idempotency-Key 及不同 hash、撤销 grant | CAS 仅一成功，重复同 key 返回原结果，不同 hash 409；开关、版本、审计一致，撤权立即 fail closed |
| A27 汇总与配额竞争 | 多 worker 同时入窗/关闭/生成 part/claim，多层 quota 预占，模拟 crash/明确拒绝/受理/未知 | 一成员一窗口/occurrence，一确定性 part；bucket/reservation 一致，明确失败释放，未知保留，过期/重试有据，不超发 |
| A28 目标解析 | 固定员工、商品/店铺/业务负责人、审批人、主管、部门、角色、群；同名、重复、离职、未绑定、跨 app、群授权过期、偏好与静默冲突 | 内部ID唯一、去重、scope/field 交集；缺人/未授权群阻断并记原因；偏好不扩大授权，历史收件人不改 |
| A29 数据质量/版本 | source stale/missing/null/invalid、迟到、无历史、混合 snapshot、零分母，兼容和 breaking 契约变更 | 正确 UNKNOWN/无恢复；质量规则独立；breaking 依赖阻断；不伪造0或原口径 |
| A30 跨源反向重算 | Listing 根规则依赖 PMC、库存；修改非根数据、旧/新映射、删除、N:M、不同账户同 SKU | 按依赖索引和 reverse locator 只重算受影响 root，旧/新组都覆盖；无映射 bounded rescan/阻断；权限不串，不漏算/放大 |
| A31 真实预览明细与发布 | 1000对象、多个结果状态、分页/截断、变更授权/版本/渠道后使用旧 preview publish | 真实隔离 read model，按权限分页、fingerprint/有效期校验，过期/不完整明确阻断或人工确认；0 event/instance/action/send |
| A32 时间与数据去重 | 固定数据 revision V100 连续四个日 slot，逾期阈值第4天跨越；同日 event+schedule，重复 event，DST | 第4天正常命中；时间 slot 不被 revision 去重；动作层只一次，同 slot retry 幂等 |
| A33 实例历史与变更 | UNKNOWN 插入 active episode，ACK、升级、恢复、重新异常；改模板/接收人、改语义、暂停/恢复、归属撤销 | 当前实例+append-only transition 历史齐全，UNKNOWN 不丢 episode，文案变更不重发，语义变更默认静默，ACK 不改变事实 |
| A34 模板能力与发送安全 | text/card/table/summary，超长分片、变量含特殊字符、无权限字段、未知组件/渠道不支持、deep link | 正确转义/限长/确定性分片/权限重验；不支持阻断或已批准替代；不泄露 secret；跳转服务端再次鉴权 |
| A35 无代码扩展最终门禁 | 配置已接入业务新规则、加已暴露字段、建指标、改时间/模板/对象；增加未见过的 PMC 子模块 provider 与动态 resolver；添加通用 function/channel adapter | 规则/字段/指标配置不需要部署或业务表列；新 provider/resolver/function/channel 仅标准扩展实现，核心、通用 UI、通知 schema 无业务专项 diff；新事实/新能力仍需批准与必要 adapter 部署 |
| A36 留存及灾难恢复 | 按批准策略归档/清理、active/UNCERTAIN/hold/引用版本、重放已清理 key、备份恢复、重启 | 不删除保护数据，FK/幂等 tombstone 有效，恢复后 cursor/episode/queue 不丢，清理审计完整；隔离压测达到 D06 签收预算 |

A25/A35/A37 为独立硬门禁，不能以“支持配置”文字或静态 mock 页面代替；A31/A22 必须使用隔离真实 read model 数据及原业务页面口径，不允许生产连接；真实渠道 A24 另授权、分渠道记录 API 受理与人工收件确认。A12 中 Redis flush 仅测试隔离实例，禁止清理生产 Redis。

## 8. 无代码扩展证据和任务闭环
T12.01/T12.05 必须提供 before/after git diff 文件清单：新增通知规则、修改条件/文案/接收人/时间、已暴露字段登记、自定义指标、店铺动态扩张均为配置数据变化，核心源码/DB schema 不变，且不需部署；新增未知业务或 resolver/function/channel 的 adapter 源码和 manifest 可变，但 core evaluator/dispatcher/action planner、通用 UI、已有 schema 不应新增特定业务 if/switch。新能力确需通用核心协议升级时，不伪称零改动；须独立 PRP、兼容版本、回归及负责人批准。
最终任务账本列：任务编号、当前状态、owner、依赖任务/commit SHA、批准记录、实际 allowlist、PR URL/head、测试命令与结果、验收 ID 与证据、回滚步骤、剩余阻塞。任何未实现/未批准/未验收 source 或渠道必须标 BLOCKED/NOT RUN，不能计入完成。设计验收不等于运行验收。复核 38 个 Axx 覆盖 T01–T12，B01–B24 与 T11.01–24 一一对应；完成时 owner 审批适用业务集合，不能用未确定范围偷换“全部完成”。
业务准入顺序：T05.02 最先批准 B01 的少量字段及真实隔离 read model；其余 Bxx 可并行调查，按数据源门禁逐个批准；任意 source 不准用生产验证替代隔离测试。真实发送/部署仍另授权。

## 9. 未来人事/绩效扩展及现有前端保护专项门禁（A37–A38）
负责人确认：未来人事、绩效仍走统一接入标准，不要求本期实现两块业务。现有通知规则页面有可用交互，禁止整体视觉重做。新增验收只扩充 T01.04、T10、T12.01/02/05，不增加72项实施任务总数；合计38项验收。以下全部 NOT RUN。
| ID | 任务归属与隔离验收步骤 | 必须通过 |
|---|---|---|
| A37 未来人事/绩效无专项改动 | T12.01/05；在核心开发完成后新增两个从未登记的合成 provider：hr.employee_contract（员工/合同/试用期、到期日、部门、主管）、performance.monthly_review（员工+考核周期、目标/完成值、评分、审批人）；以合成数据配置到期7/30天、待审批超时、完成率和跨已批准销售/利润指标、动态员工/部门/主管；验证员工离职、身份变更、跨部门、敏感评分/工资字段、群授权缺失/过期；记录 before/after diff、schema 和实际运行/preview 证据 | 通用目录和编辑器动态发现字段/事件/角色，规则仅配置；新增 provider/manifest/合同测试外，核心 evaluator/dispatcher/action planner、通用 UI、自动化表 schema 无人事/绩效专项改动；独立字段/行/接收权限，未获批敏感数据、群或跨部门聚合不泄露；不创建真实人事/绩效业务模块或业务表，不读取真实员工敏感信息；新数据/新通用能力需另行批准标准适配 |
| A38 现有前端视觉与交互保护 | T01.04 固定基线 main 的 NotificationRulesPanel.tsx/.css、BusinessConfigPage.tsx、notificationRulesApi.ts；在隔离环境以固定 fixture/浏览器 viewport 记录旧规则列表、1050px 编辑 Modal、各 Tab、条件组/分支、接收对象、发送策略、模板、模拟验证、版本及人员映射；T10 接入后用相同 viewport/fixture 截图对照与 Playwright 操作回归，并核对源码 diff；T12.02/05 复验 | 保留现有入口、列表、Modal 形式和宽度、标签页、滚动、字体/间距/颜色、控件和既有操作路径；必要新控件延续原风格，不改其他业务配置或共享主题；涉及明显布局/流程变化须有负责人明确批准；现有交互回归通过、新真实 preview/渠道功能通过，截图差异和批准记录可审计；不以静态 demo 替代实际 E2E |
无截图或 Playwright 未执行时标 NOT RUN，不声称视觉无变化。前端工作仅在对应任务的后端契约稳定后开展；T02–T09 不得顺手修改现有 UI。任务完成与勾选规则见总体 PRP §17。
