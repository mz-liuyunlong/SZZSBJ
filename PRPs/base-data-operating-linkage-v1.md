# PRP：基础数据自动联动与历史经营重算 V1（待批准）

## 1. Goal

十项基础数据真实发生变化后，可靠地将受影响的当前投影及全部历史经营数据更新到正确值。无任意历史窗口；不改锁定财务结果。先实现基础设施与可验证的合成链路，再逐来源接入，最后经单独授权执行真实回填。

## 2. Why

目前阶段性本地回归 252 项通过。同步成功不代表下游已刷新；现有 after_sku_run 是提交后辅助回调，失败存在漏算风险；佣金手动重算不是自动持久化联动；重复 WFS 快照和结算日归属已在历史生产只读日志中证实。不能把合成测试当作生产闭环验收。

## 3. Scope

In scope：十项数据源、变更捕获、持久化意图、受影响日期展开、日期级执行、重试与租约、任务中心进度、全历史初始种子及对账。Out of scope：重写财务实际/锁定月结，外部 API 新请求，重算广告原始费用、自动改 SKU 绑定、自动清货/归档审批、改变权限策略或队列路由。当前阶段仅批准后在 DEV 实现基础设施；实际 WFS 发布等待第6节证据；生产回填和部署另行批准。保留现有 DEV 分支及未提交文件，不创建其他工作树。最终提交范围和前后端拆分需按负责人另行决定。

## 4. Navigation / Page

复用数据中心 > 任务中心。状态 planned，不新增独立页面。建议内部接口键 baseDataOperatingRecalc（待检查是否冲突），按真实 source_account_ref 注册；不得用全局伪账号绕过数据权限。

## 5. Permissions

复用任务中心现有页面、执行、重试及数据范围权限；在实现前核查实际 permissionKey、路由和账号范围映射，不发明键。系统内部任务只处理已持久化、已授权来源账号，不接受任意 SQL 或外部输入表名。日志仅安全错误码、账号范围、计数和日期，不记录密钥或原始员工资料。真实回填、迁移、部署须单独授权。

## 6. Data Source

决策文件 docs/data-sources/decisions/base-data-operating-linkage-decision.md。总体 BLOCKED_BY_OWNER_DECISION，含 WFS 费用组成未决事项；本 PRP 待负责人批准。基础设施可按明确批准的独立范围先开发（不启用实际 WFS）。短/长期均依赖现有新 PostgreSQL，旧库不接入。财务、成本、利润、广告来源属于高风险域。不得把未决项标记已批准。明确版本化规则与业务日：采购/头程/人员等当前事实可回算历史经营利润，汇率按历史业务月，配置规则按生效期。锁定财务永不进入该重算链路。

## 7. API Contract

无新增公网 API。现有任务中心内部执行注册、配置、run/event/work-item 和权限校验复用；实现前列出准确的路由及数据范围契约。业务数据来源和 calc version/lineage 必须持久化。安全错误码拟定 BASE_LINKAGE_SCOPE_INVALID、BASE_LINKAGE_LEASE_LOST、BASE_LINKAGE_SOURCE_INCOMPLETE、BASE_LINKAGE_RECONCILIATION_FAILED；不得返回内部连接配置或未脱敏异常。

## 8. UI Requirements

使用现有任务中心列表与详情：来源账号、触发类型、待处理意图、受影响日期数、完成/失败/待重试、最新进度及安全失败原因；完成不等于只投递任务。无新独立前端。如果现有 UI 无法展示必需信息，单独审批前端修改。

## 9. SOP / API Docs

复用现有任务中心操作文档和帮助入口；补充内部任务注册、暂停/恢复、失败重试、回填范围、验证与回滚 SOP；若修改 API 契约须同步 Markdown API/OpenAPI。CODEX_HANDOFF 待更新。

## 10. Implementation Plan

### A. 持久化基础设施（建议方案，审批后实现）

沿用 PostgreSQL + Celery + IntegrationSync task center，不使用财务 settlement_recalc_queue。建议治理层两类记录：变更意图（account, source_kind, source_event_key 唯一，old/new scope, generation, status, timestamps）与重算工作（account, target_kind, scope_key 唯一，generation, claimed_generation, claim_token, heartbeat_at, attempts, not_before, safe_error_code）。scope_key 对利润为 LA ISO 日期；Listing/产品当前投影为账号或明确身份集合。采用明确结构化作用域而非任意 JSON SQL；确定真实模型名、索引、migration revision 后再创建。以主线实际 Alembic head 为准，不按文件日期或数字大小推断。不得运行真实数据库 Alembic upgrade。

生产者在同一事务中写入实际变更与意图，不在网络同步事务内进行大范围历史计算。由内部消费者分批展开意图为工作项并与游标同事务提交；唯一键幂等、generation 递增，运行中收到变化在完成后重新排队。入队不需要 Celery 投递成功才能持久化。账户和目标键有序；避免生产者持有源数据锁时反向获取 MART 锁。

消费者复用现有任务中心 lease/dispatch/回收；领取用 FOR UPDATE SKIP LOCKED、token、generation 和租约；独立连接续心跳。结果写入和 token 检查、完成状态必须同一事务，失去租约则回滚结果。失败按有界指数退避（建议 1/5/15 分钟三次，待实现配置），超限显式 failed，保留失败键、支持人工重试；不得删除或假装成功。重启后回收过期任务；Beat/任务中心现有排期兜底。每次仅处理有限工作项，下一批续跑，不限制历史总范围。

### B. 变更接入与影响范围

1. SKU详情 publication：比较当前有效快照而非所有 RAW；采购、头程、尺寸、人员、标签变化及老 profile 版本需要重投；旧/新别名并集，包含删除/清空/0。避免仅在整个 run succeeded 后入队，已成功提交的部分也必须触发。
2. SKU身份写入方：确认、改绑、失活、恢复、产品 SKU 改名均捕获旧/新关联。检查所有写入方，禁止只在读取函数加补丁。冲突不分配错误成本；Listing、清货、新品人员和标签需要统一身份与未确认语义。
3. WFS集合：完成可信集合时记录受影响订单键，匹配销售日，跨窗口去重及失效重算；覆盖/附加费证据未达标不得启用实际费用。当前 DEV 已有读取及混合成本代码，必须先核实 PostgreSQL 实际查询、同窗口有效集合和跨窗口矛盾处理，不能直接部署。
4. 汇率：每个币种+月份的真实增删改触发该月全部受影响业务日；使用 my_rate；不使用今日汇率。历史规则与当前展示的时间口径分别验证。
5. 费用配置：仓储/WFS标准和佣金的发布、替换、停用触发新旧有效范围并集，包含不同店铺/商品/价格区间受影响旧规则；不只从新规则起始日期推导；保留旧规则版本。
6. 日期展开从现有原始销售、广告、送样、退款、已存在 MART 等所有相关事实/经营日期取并集；非销量日期不得漏算。SKU/店铺影响用于挑选日期，实际利润回放按账号+日保持现有汇总一致性；必要时扩大到整个账号历史，不能任意截断。变更日期的新出现也必须由正常同步或追加意图覆盖。记录来源覆盖证据，禁止扫描后无声跳过错误日期。

### C. 计算与发布

统一现有 V4 DataPagesRealSyncRunner，保持历史 SEM 口径及历史回放核验；新增公共账号级事务锁，要求所有相关 MART 写入方遵循同一锁协议，覆盖正常同步、SEM-only、佣金、联动回算与历史脚本；验证锁顺序及避免死锁，不能只给新任务单独加锁。V3 的广告身份修复和 V4 回放可能有事实副作用，成本联动必须验证不会修改无关源事实；必要时抽取已有纯投影入口而不是复制公式。每账号日分别事务提交；运行前/后核对身份、行数、金额、SEM余额、订单利润聚合、版本及差异，失败只回滚本日。保留现有历史广告保护和只读验收，不重写 finance settlement 表。

当前投影：标签刷新复用 refresh_listing_product_tags，人员与别名同一来源；头程旧 profile 从已有 current snapshot 受控重建（无需再请求领星），不伪造原始观察；产品定价缓存的公式版本必须进入输入指纹。核对现有动态/持久化定价差异、日期有效规则与 WFS 实际费用字段血缘。对新品、清货、Listing 等级的影响只刷新应刷数据，业务审批及状态动作沿用原授权。

### D. 历史初始种子与验收

批准后先只读列出全历史起止日期、账号、受影响日期/行数、无法匹配SKU、未验证WFS及锁定范围，生成可核对计划。先在独立合成 PostgreSQL 测试数据库验证；DEV 当前连真实业务库时绝不运行迁移/写入测试。生产回填须另行批准，先保留可回滚的相关经营行及审计版本，再分批执行，按账号日期跟踪覆盖。全历史无任意天数上限，允许限并发和分页。失败日期保留并继续其他日期，最终失败清单必须为空或已明确隔离、经负责人接受；不把“已入队”当“已重算”。

## 11. Validation Gates

- 合成单元测试：0/null、币种、历史月边界、别名冲突、标签空/未知、WFS去重及覆盖、佣金旧/新范围。
- 独立 PostgreSQL：事务回滚不留意图、并发领取、重复事件、处理中 generation 变化、lease 失效、重启恢复、失败重试、每日期独立提交、无数据日期、账号隔离、旧/新 SKU、缺失源证据及 SEM/财务不可变。
- 全部写入路径与真实数据库集成测试清单；只读生产样本须单独授权，真实 WFS 高/低价和部分覆盖对账必须通过。
- 既有 252 项回归，新增专项测试，ruff check/format、mypy（按项目 CI）、Alembic 单 head、独立测试库迁移往返、相关 CI 和前端 build/E2E（如修改 UI）。严禁用真实业务库执行写入测试。CI 绿不等于生产业务验收。

## 12. Forbidden Actions

不动旧系统、密钥、生产配置、生产数据库、真实外部 API；不提交/合并/部署；不改财务已结算结果、notifications/ai-keyword 队列或清 Redis；不新增第二套任务系统。未经批准不执行迁移，不创建 PR，不擅自启动历史重算。

## 13. Rollback Plan

新任务先以可暂停的现有配置控制，未批准不得激活；暂停停止新领取，已领取日期安全完成或回滚。保留意图、失败、版本及审计记录，不清队列。代码回退前确认当前迁移兼容，禁止为回退直接删除队列数据。历史计算回滚使用经批准的受影响经营投影备份与版本，不能覆盖之后的正常同步或锁定账单。备份、恢复、真实回填另行审批。

## 14. Acceptance Checklist

- [ ] 决策及本 PRP 获批准，WFS实际口径证据通过或明确阶段隔离
- [ ] 现有任务中心注册、权限、账号范围与暂停/恢复验收
- [ ] 各来源事务内持久化入队，旧新影响范围可证明
- [ ] generation/lease/重试/失败恢复和并发校验通过
- [ ] 所有历史受影响日期有完成或经批准的异常处置记录
- [ ] 产品、Listing、清货、新品、每日销售、订单利润与WFS一致性核验
- [ ] SEM/财务实际及锁定结算不变；真实 WFS 不重复且覆盖证据完整
- [ ] 测试、CI、迁移、SOP、交接、回滚方案验收


## 15. 最新阶段审批与实现范围（2026-12-14）

状态：APPROVED_FOR_FOUNDATION_ONLY。负责人明确回复「批准」，允许第十六批基础设施实现。完整 WFS 实际费用采用仍受原数据源决策门禁约束；真实迁移、生产回填及部署未授权。

本批：治理层 gov_base_data_change_intents、gov_base_data_recalc_work；迁移 20261226_0154_base_data_linkage（父 20261225_0132_alert_script_state）。两表仅记录内部事件、结构化旧新范围、任务代次与进度，不存原始敏感业务数据、不新增公网 API。事件唯一键为账号+来源类型+稳定事件引用；同键异内容报错；作用域日期为洛杉矶自然日，截止日期不含当日。工作唯一键为账号+目标+日期或 current；新事件增加 generation。消费者事务边界为领取后提交、独立心跳、业务结果与 finish 同事务提交；过期或 token 不符抛错回滚。首次失败后三次重试 1/5/15 分钟，租约 10 分钟；过期租约可重新领取，耗尽保留失败记录。显式人工重试不清理意图和进度。当前来源枚举不包含 wfs_actual。

当前只实现队列原语和迁移文件，不注册 Celery/任务中心、不挂接来源写入、不执行经营计算。SQLite 内存状态测试与 PostgreSQL SQL 编译不等于真实并发事务验收。后续批次必须补充原子入队、完整影响范围、互斥写入、重试/续跑、任务中心权限、独立 PostgreSQL 并发与迁移往返测试。现有 DEV 中的实际费用计算代码仍须在部署前通过门禁或明确禁用；本批不改变其运行行为。

字段治理：id/claim_token 为内部 UUID；source_account_ref、source_kind、source_event_key、target_kind、scope_key 为治理键；旧新范围仅支持明确的 SKU/身份/店铺/商品/日期，不含 SQL；payload_hash 为稳定内容指纹；generation/claimed_generation/attempts 为整数；status 为 queued/running/done/failed；not_before/lease_until/heartbeat_at/requested_at/updated_at/finished_at 为 UTC 时间戳；cursor_date 为 LA 业务日期；last_error_code 为安全枚举。无金额或币种字段。业务字段映射与源血缘仍由各来源写入方保证；事件引用不得使用原始敏感内容。降级仅在两表完全空时允许，禁止丢弃已持久化任务和审计证据。


## 16. 第十七批：事务内来源变更捕获（待独立 PostgreSQL 验收）

实现候选：0157 迁移安装七个默认禁用的 AFTER ROW 触发器，覆盖 ORM 与 SQL 写入路径。只将账号、旧新 SKU/身份/店铺/商品及有效期记录至 0154 的治理层变更意图表，不保存金额、人员姓名、原始数据或密钥。来源事务回滚时意图一起回滚；无相关字段变化的 UPDATE 不记录。全局 USD my_rate 按受影响月份及可见历史账号展开，配置变动保守纳入账号全历史。定价规则同时记录 storage 和 wfs_standard，佣金保留旧新有效区间。后续消费者必须按账号隔离，按旧新范围并集展开并合并工作项，不能把 account_wide 解释为跨账号，也不能忽略日期边界。

本迁移默认禁用捕获；启用前必须完成：独立 PostgreSQL 事务、触发器语法、并发、批量写入负载、权限、字段覆盖、失活/删除、汇率全局范围验收；消费者、实际 WFS 运行时门禁及任务中心接入；初始全历史补算方案及单独上线授权。离线 SQL 输出和静态断言不是数据库运行验证。不执行实际 WFS 采集触发，不修改任何财务、库存、归档或广告事实。既有基础设施审批不等于真实数据启用审批。


## 17. 第十八批：任务中心适配（暂不启用）

复用 integration_sync 的运行记录、工作项、账号权限、定时调度和租约，不新增 Celery 队列。提供账号级 disabled 注册方法，重复登记不覆盖配置；不在导入时注册。批次轮流领取意图与计算工作，提交结果和领取权校验及进度写入同一事务。分批扩展必须持久化推进游标，释放后续跑；重试失败回滚后记状态。运行成功只代表当前批次，不代表历史清空。任务消费者尚未接入，执行入口返回 BASE_LINKAGE_CONSUMER_NOT_READY，不能标记成功。真实注册、全量重算、触发器启用及 WFS 实际费用继续保持单独验收门禁。


## 19A — 全历史日期展开与消费者适配（阶段性实现）

- 以账号为隔离单位，合并销售、广告、送样、每日销售及订单利润已有业务日期；采用游标分页，无历史天数上限。旧/新影响范围按半开日期区间并集处理。SKU/店铺变更暂采用账号范围保守失效，可能多算但不以不完整映射排除历史日期。
- 每页生成任务与游标同一事务；初次种子具有稳定计划键。只生成种子函数，未执行真实种子。
- V4 日经营重算适配、Listing 标签刷新适配、三个工作类型的注入式调度已实现。产品档案重建及定价缓存处理尚未实现，不允许空处理器返回成功。
- 生产消费者入口保持关闭；源捕获仍不启用。WFS 实际费用门禁、未来生效配置补算、全量日期覆盖对账（含 SEM 独有日期）、正常同步与重算共用锁、非成本字段不变检查及独立 PostgreSQL 验收仍需完成。既有 V2 实际费用路径必须另核查，不能把队列门禁当作全系统实际费用开关。
- 不修改财务结算表、审批状态、外部 API 或真实数据库。未批准生产历史回填。


## 19B — 产品基础档案及定价缓存重建（阶段性实现）

- 使用当前领星 SKU 详情及其原始快照关联；校验账号、identity、快照、来源运行和计算字段。复用 calculate_sku_profile v2，保留源快照及来源运行，头程金额不再除以装箱数，零有效。无变化的档案不重复写入。
- 账号内按 identity UUID 游标每页 64 行读取并锁定 identity。该工作项仍在一个事务内完成，由外层租约 fence 决定提交；本阶段不是每页独立提交，后续应验证耗时及拆分工作粒度。
- 有有效配置、确认绑定及当前详情时复用 ProductManagementService._recalculate_one，新增真实的定价重算审计记录。内部显式计算输入使用当前 LA 业务月的领星 my_rate；缺失时保留不可计算状态，不改配置的汇率。无配置且无缓存时不虚构规则或缓存；已失效的绑定/规则但有旧缓存时失败并保留待处理记录，不擅自删除或覆盖旧值。
- 只增加内部 calculation_rule_override 参数；原手工入口不变。定价缓存沿用既有配置化计算公式（与实时展示的 WFS/佣金公式一致性、失效缓存处置及当前月汇率口径仍须后续核对）；不修改 Listing 等级、财务实际费用或审批记录。
- staged_processor 已接入产品重建适配；ready_processor 仍返回 None。真实数据库、运行时并发、逐 SKU 失败隔离、WFS 实际费门禁、SEM 独有日期、未来规则生效、全部下游人员/标签读口及历史重算验收仍待完成。不得生产启用。


## 19C — 经营重算保护（阶段性实现）

- 复用既有 SEM 账号级 PostgreSQL 事务锁，扩展至所有账号/历史日期。V2、V3及旧 runner 入口与 SEM-only 发布均使用相同键；正式 V4 继承 V3。真实数据库并发锁、脚本外直接 SQL 与长任务租约仍须隔离测试。
- 经营重算前后逐平台交易键校验销量、送样、退款、广告、SEM及既有实际费用；允许 SKU 重新分组和成本预估变化。订单利润逐 SKU 复核可加金额及 NULL 利润传播。任何差异整项回滚，不自动修复原事实或既有数据缺口。
- 官方 SEM ODS 独有日期纳入候选发现，要求下载记录、日期范围和行证据。候选并非发布凭证；正式 SEM 口径依旧由 V4 验证。旧镜像仅已发布 MART 日期覆盖，未发布旧 SEM 独有日期仍待专项核对。
- 实验性实际 WFS 读取必须保持禁用。若本地实际费用补丁无法安全隔离，输出代码锚点供后续核对，禁止发布。本阶段不改变正式实际费用口径，不授权回填或启用任务。
- 当前消费者运行入口保持关闭；真实 PostgreSQL、旧账面差异处理、产品缓存异常隔离、完整任务中心操作及其他页面数据链路仍待最终验收。


## 19C WFS release contract clarification

- The sales-date actual fee algorithm remains disabled. The experimental branches must not aggregate raw fee snapshots. The fallback is verified against the reviewed main implementation.
- The legacy raw SUM may count repeated settlement snapshots. This is an unresolved release blocker, not proof of WFS financial correctness. No production activation is authorized.


### 20B1 - Runtime monthly FX alignment (DEV only)

Product Management list, summary, options, detail, pricing breakdown and manual
pricing recalculation use the Lingxing business-month FX reader. Missing FX
never falls back to the configured fixed rate; the current read path hides the
zero sentinel and the persisted calculation records the actual month and FX
source. Existing historical daily-sales monthly conversion is retained.

This slice does not authorize a WFS actual-cost release, capture trigger
activation, migration execution or consumer activation. People/SKU alias
unification, other downstream reads, and PostgreSQL runtime evidence remain
open.


## 20E5 — Main 对齐（2026-12-28）

- 保留 main #454：WFS 实际费门禁关闭时不读取结算日实际费用，使用标准费用及独立低价附加费。此前 legacy SUM 的说明属于旧基线。
- 从主线 `20261225_0132_alert_script_state` 接入，按顺序执行 `20261226_0154_base_data_linkage` → `20261226_0155_wfs_operating_rates` → `20261226_0156_wfs_order_unit` → `20261226_0157_base_data_capture`。0156 为单向迁移，0157 默认禁用七个触发器。
- 保留实际费用及联动消费者双门禁关闭；不授权生产操作。
