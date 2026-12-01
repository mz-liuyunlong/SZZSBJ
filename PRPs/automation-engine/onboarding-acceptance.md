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

## 4. 实施阶段准入/退出
| 阶段 | 进入门禁 | 退出证据 |
|---|---|---|
| P0 五份设计 | 当前文档授权 | 负责人逐项批准，明确待决项与实施范围 |
| P1 DB+注册 | 数据源/DB PRP 独立批准 | A01/02/17/18 schema 合同，migration isolated；无外发 |
| P2 编译与预览 | 已批准候选源 | A03/04/06/22，source fixture 与真实隔离 read model 对照 |
| P3 持久化调度 | runtime PRP批准 | A05/07/12/13/15/21；outbox、lease、故障恢复 |
| P4 发送与权限 | IAM/渠道 PRP批准 | A08/09/10/11/14/19/24；真实外发单独批准 |
| P5 UI/版本 | 已通过后端契约 | A16/23 + API docs、SOP、Playwright、共享组件复用 |
| P6 业务接入与负载 | 每个 source decision READY_FOR_PRP | A20/22，真实口径验收；PMC/未知 source 证实核心不变 |
| P7 接入治理 | 负责人审批规则/CI变更 | 新模块检查标准化接入、registry/owner 和证据；禁止扩大权限 |
各阶段可拆多个实施 PR，当前只一个设计 PR。全局/渠道/规则三级开关，逐源/逐渠道发布，先 shadow 再启用，小范围试点；失败立即停外发并保留记录。不要把 PRP merge 当实现批准。

## 5. 性能与运维验收建议（待批准，非现有测量）
隔离环境基准：10/50/200店、100规则、每轮1万对象、并发4 worker；记录 query count、scan rows、p50/p95/p99、DB/CPU/内存、queue lag、业务任务 baseline 对照；建议同源分块复用查询、单查询30s上限、常规 rule preview p95 首屏≤3s（异步给 run ID）、有效事件 p95 入队≤60s、发送不计 provider 网络延迟；系统不可丢事件，超预算可延期并告警，不放宽权限/去重。最终规模、SLA、配额、保留由 owner 评审后锁定；无实际压测不得宣称达标。运行 dashboard 显示 source freshness、due lag、queue backlog、uncertain、failed、quota blocked，异常中心支持精确查因，不通过同一失败规则无限通知。
验证命令：repo root bash scripts/ci-preflight.sh all，适用时 rules/backend/frontend；隔离环境后端 Ruff/pytest/Alembic、PostgreSQL/Redis workflow、前端 lint/typecheck/test/build/E2E；OpenAPI、registry、SOP、secret/old-system scope 检查，具体脚本按当时仓库核实。每项记录 PASS/FAIL/NOT RUN、SHA、证据与限制。只验 docs diff 不等价于功能测试。

## 6. Owner 验收清单
- [ ] 总架构、17表职责、无需修改业务表、稳定数据契约和 JSONB 边界认可。
- [ ] 确认首次启用静默、复用 IAM 和任务中心、跨群敏感字段策略、失败/未知发送处理。
- [ ] 确认数据源 gate 未通过时不能进入业务 API 实施；按源批准，不把现有 READY_FOR_PRP 扩大授权。
- [ ] 确认飞书先用已授权应用；钉钉/站内接口及权限待独立验收。
- [ ] 确认性能/配额/保留期建议与实施阶段。
- [ ] 另行给实施授权（本次仅设计 PR，未改代码/数据/配置，未执行测试）。
验收最终判据：新增合规 PMC/其他业务 adapter 后，核心规则引擎/通用 UI/通知 schema 无专项改动，管理人员可创建和变更业务规则而不部署。若需新事实、新运算能力或新外部渠道，仅标准扩展点另行实现与批准；不承诺任意无数据的规则。所有真实生产操作单独审批。
