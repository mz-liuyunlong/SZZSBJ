# 业务数据源统一注册协议及数据源决策草案（AUTO-PRP-03）
> Status: D03 24 源接入开发范围获批准；每源的权威字段、粒度、关联、权限及通知用途仍须逐项确认，未确认源不得上线

> B01 专项决定（2026-12-02）：负责人批准 Listing 首批只读字段用于隔离内部试算；本文件其余 Bxx、真实通知及生产运行仍按未批准处理。
> Baseline: e67984b600c71723b44ff2dc1039aa1a969cdd36 (main, PR #377); 2026-12-01。
> 本文件只用于方案验收，不是实现、迁移、外发或部署许可。五份文件须作为同一设计包审查，冲突时以 AGENTS.md 和已批准的数据契约为准。

关联 [总 PRP](../../../PRPs/automation-engine.md)、[DB](../../../PRPs/automation-engine/database-design.md)、[执行](../../../PRPs/automation-engine/rule-execution.md)、[验收](../../../PRPs/automation-engine/onboarding-acceptance.md)。
- 调查日期：2026-12-01；调查人：AI Architect（只读 GitHub）；目标：自动化 catalog、preview、internal event、runtime reads；method/path 见总 PRP。
- 接口总体状态：PARTIAL_OWNER_APPROVAL；contains NEED_OWNER_DECISION: yes；负责人批准 24 源的接入开发范围，**未批准具体字段、敏感通知用途或群聊数据权限**。现有已批准业务决策不自动授权新通知用途；真实业务 adapter 必须逐源过字段与权限门禁。
- 旧系统：未读 old-system、未读 legacy MySQL，在线使用不适用；不调用外部 API、不连接生产库。短/长期均从新系统获批 read model 和标准事件读取，不建立旧库 fallback。遗留退出条件不适用。

## 1. 前置证据与数据集决策
现有源码 registry：backend/app/modules/data_pages/registry.py、backend/app/modules/pmc_purchase/registry.py、backend/app/modules/pmc_domestic/registry.py（存在，具体契约待复核）。既有 [销售/Listing/利润决策](data-pages-daily-sales-listing-order-profit-decision.md) READY_FOR_PRP；[PMC采购决策](pmc-purchase-board-decision.md) READY_FOR_PRP（收货单已重评，但无生产授权）；[国内批次/入库决策](pmc-domestic-board-identity-decision.md)、[入库](pmc-domestic-inbound-board-decision.md) 作为候选证据，未逐字段复核。旧页面/旧 API/脚本/人工写库：不适用（不采用旧系统；本轮无生产调查）；新系统写入方以既有决策及 provider 审核为准。外部平台重新获取：不适用通知引擎（由已有同步负责）；少量配置数据：nr2_ 草稿一次性迁移需单批批准。下表为候选来源，不是开放清单：
| 数据集 | 现有候选权威/写入方证据 | 分类 | 短期→长期 / 退出条件 | 待确认 |
|---|---|---|---|---|
| 自动化配置、版本、事件和运行记录 | 新引擎，AUTO-PRP-02 | NEW_SYSTEM_OWNED | 本域写入、审计 | schema/保留/权限 |
| 旧规则 nr2_ | 0059 biz_notification_templates，notification_rules/router.py | MIGRATE_ONCE | 预览映射核对、旧行保留，切换后新规则单一写入 | 迁移授权与映射 |
| Listing | mart_listing_management_current；data_pages registry；integration_sync/DIM/FACT/MART 血缘 | APPROVED_FOR_ISOLATED_READ（仅 §11 四组字段） | 复用新 MART，不重复同步；不开放通知 | 字段之外的来源、时效 SLA、owner/事件、群发仍待决定 |
| 每日销售 | mart_daily_sales_item_day，refund facts 由原口径处理；data_pages registry | NEED_OWNER_DECISION | 同上，原指标公式不变 | 日期、币种、粒度、已结算/缺成本 |
| 订单利润 | mart_order_profit_sku_day；data_pages registry | NEED_OWNER_DECISION | 同上 | 金额币种、成本缺失、权限/群 |
| PMC 采购 | dws_purchase_board、dws_purchase_sku_cycle、dwd_purchase_plan；pmc_purchase registry/决策；DWD/DWS 刷新 | NEED_OWNER_DECISION | 原 read model；不发起领星调用 | 采购键、计划/单/明细粒度、负责人、到货语义 |
| PMC 国内、打包、仓库、补货 | pmc_domestic、pmc_replenishment 模块存在 | NEED_OWNER_DECISION | 各自 approved source adapter | 实际字段、刷新、权威与状态 |
| 新品、广告、库存、财务、独立站、任务中心 | 各业务正式数据契约 | NEED_OWNER_DECISION | 按 source 分批评审 | 逐源核实，不能凭页面名称推断 |
| 员工、群、渠道映射 | IAM/FeishuDirectoryService；钉钉/站内待查 | NEED_OWNER_DECISION | 内部 employee_id + approved app-scoped identity；复用授权配置 | 敏感数据、群授权、变动、失败策略 |
| RAW、legacy、历史备份 | 不读取 | ARCHIVE_ONLY | 永不作为线上自动化默认来源 | 无 |

现有数据源决策给出的 REBUILD_SYNC 仍由原业务负责，不新增同步；不为复用现有 MART 而错误声明本引擎拥有外部数据。需 owner 批准按字段组补足血缘表后，单源才可标记 READY_FOR_PRP；未批准源不可发布规则或供真实预览。无混合权威/默认双写。

## 2. 统一 manifest 协议 v1
业务接口 registry、指标字典及 Source Decision 为权威；自动化 catalog 是对已批准字段的能力投影（稳定引用 + 能力声明），不是另造业务口径。支持三类 provider：approved_read_model（固定只读 adapter）、approved_view（已审核视图 + 固定列映射）、registered_event（固定 JSON schema）。禁止页面输入 SQL、表名、动态 import、URL、凭据或任意 JOIN；开发者按规范注册 approved adapter_key（代码 allowlist），配置只能选择已允许 adapter/字段/关系。新增字段如果 provider 已暴露且契约批准，可配置登记而无需改引擎；新 adapter 由业务 owner 实现，不得修改 evaluator 核心。
必填 manifest：
| 属性 | 语义 |
|---|---|
| source_key/version/schema_version/contract_ref/authority_ref/owner_ref | 稳定小写域名编码、递增版、权威/证据、责任人 |
| provider_kind/adapter_key/capabilities | scan/get_by_keys/history/event/change_cursor/aggregate/relations 支持集；未声明即拒绝 |
| grain/identity/scope_fields | 对象粒度、复合主键、source_account_ref/store/warehouse 等权限隔离键；nullable key 禁止参与确定性关联 |
| source_revision/as_of/freshness | 提交版本、观察时间、最大年龄、缺失/迟到/删除语义、业务时区 |
| fields | 稳定 field_id、中文 label、dictionary_ref、物理映射由 adapter 控制、类型、精度、单位/币种、null 语义、enum 版本、时区、source lineage、owner、operators、可筛选/可聚合/可发送、sensitivity、field_permission |
| relationships | relation_key、目标 source/version、双方键、cardinality、scope equality、方向、聚合规则、ambiguity policy |
| recipient_roles | 动态角色 key、resolver_key、返回内部 employee IDs、缺失/多值策略、权限边界 |
| events | event_key/version、payload_schema、producer、事件 ID、幂等/乱序/重放规则 |
| limits | max_page/max_scan/timeout/history window/max_join_fanout；支持 pagination/cursor |
| lifecycle | candidate/approved/deprecated/blocked，approval_ref、compatibility、replacement_key |
发布必须验证 registry/dictionary_ref 存在、证据有效、adapter 在 allowlist、类型/关系/权限一致。owner 和管理员各自审核；schema 校验不等于批准。持久化 source version immutable，启动和发布时加载 catalog，运行期间缓存可失效且按版本访问；禁止任意反射整个数据库。

## 3. 业务接口（逻辑契约）
`describe() -> manifest`；`scan(scope, selection, predicate, as_of, cursor, limit) -> Page[Record]`；`get_by_keys(scope, keys, selection, as_of) -> Records`；`changes(scope, committed_cursor, limit) -> ChangePage`（仅声明可重放时）；`history(scope, keys, time_window, grain, selection) -> Page`；`resolve_recipients(scope, role_key, object_keys, as_of) -> scoped employee IDs`。调用签名均类型化，不允许字符串 SQL；adapter 根据批准契约应用参数化查询、row scope、field filtering、稳定排序、取消/超时；缺能力返回 UNSUPPORTED_CAPABILITY，不退化为全表扫。Record 包含 object_key、scope_key、source_version、revision、as_of、values、quality（VALID/MISSING/STALE/INVALID）、tombstone。读取同一 run 固定 as_of/发布版本；不能一致快照时标记 incomplete/unknown。跨源批量取键，不能 N+1 请求；历史窗口从已有事实或已批准历史 provider 获得，不能伪造历史。
Event envelope：producer_key, producer_event_id（稳定重试键）, event_key, schema_version, source_key/version, object_key, scope_key, occurred_at, observed_at, committed_revision, changed_fields, payload（最小化可审计字段）。生产者事务内 outbox，或明确 commit 后可靠桥接与补偿；拒绝未提交/无权限/版本不明。重复 key + 相同 hash 幂等；不同 hash 隔离冲突。事件无顺序保证，以来源 revision 比较；瞬时事件不可仅靠定时扫描补回，source 无可靠 outbox 不开放相应状态变化触发。

## 4. 示例 manifest（非真实字段映射，不可直接发布）
~~~json
{
  "schema_version": 1,
  "source_key": "pmc.purchase",
  "version": 1,
  "lifecycle": "candidate",
  "contract_ref": "docs/data-sources/decisions/pmc-purchase-board-decision.md",
  "authority_ref": "pending-source-owner",
  "owner_ref": "pending",
  "provider_kind": "approved_read_model",
  "adapter_key": "pmc.purchase.board",
  "capabilities": ["scan", "get_by_keys"],
  "grain": "purchase_line_candidate",
  "identity": ["account_ref", "purchase_line_id"],
  "scope_fields": ["account_ref", "store_id"],
  "fields": [
    {"field_id":"purchase_qty","label":"采购数量","type":"integer","unit":"item","nullable":false,"dictionary_ref":"pending","operators":["eq","gt","lt"],"can_send":true,"sensitivity":"internal","field_permission":"pending"},
    {"field_id":"received_qty","label":"到货数量","type":"integer","unit":"item","nullable":true,"dictionary_ref":"pending","operators":["eq","gt","lt"],"can_send":true,"sensitivity":"internal","field_permission":"pending"}
  ],
  "relationships": [],
  "recipient_roles": [{"role_key":"purchase_owner","resolver_key":"pending","missing":"block"}],
  "events": [],
  "freshness": {"max_age_seconds":86400,"timezone":"pending"},
  "limits": {"max_page":500,"timeout_seconds":30}
}
~~~
以上 key、粒度、字段、阈值是设计示例（不代表实际 PMC schema），发布 validator 必须拒绝所有 pending 项与未批准契约。实际 PMC 到货率须复用业务口径或明确定义为仅通知衍生指标。

## 5. 跨业务关系与字段血缘
关系必须记录双方粒度/复合键/账户与店铺等隔离键、映射表证据、有效期、基数 1:1/1:N/N:1/N:M、null/冲突/缺映射。默认只允许 1:1/N:1；1:N/N:M 必须显式聚合至目标 grain 或 EXISTS/ALL 语义、去重及 fan-out cap，禁止隐式多对多放大金额/销量。商品 SKU 不可替代 Listing key；Listing 已有证据 source_account_ref+store_id+item_id，其他数据按自己的 grain 映射。供应商、仓库、采购计划 ID 不可凭名称匹配。跨平台、币种、时区必须有获批映射；不跨越数据 scope，未匹配=UNKNOWN。
正式字段血缘登记模板（发布前每字段必填）：
| 稳定字段 | 原始来源/标准字段 | 转换与业务定义 | 粒度/主键 | UTC/业务日/币种 | 新鲜度/写入方 | 权限/证据 |
|---|---|---|---|---|---|---|
| Listing 购物车状态（候选） | mart_listing_management_current，具体列待核对 | 原业务状态口径 | source_account_ref/store_id/item_id | 状态观察时点待核 | 原同步/发布，SLA待核 | owner批准及字段证据缺失 |
| 每日销量/利润（候选） | mart_daily_sales_item_day，列待核 | 不重算正式指标；退款/送样口径复用 | LA business day + listing，额外 result_type 按原契约 | America/Los_Angeles，USD 或源币种 | 原 MART 刷新，SLA待核 | 费用/成本敏感 owner批准 |
| PMC 数量/到货（候选） | dws_purchase_board 等，列待核 | 原计划/采购/收货语义 | 采购明细粒度待核 | 源时区待核 | DWD/DWS，SLA待核 | owner批准 |
本表是未完成调查清单，不是批准字段字典。实际字段不可由名字推断；每个新 source 单独形成数据源决策并关联 Data Interface Registry、source lineage、field dictionary、任务 registry。

## 6. 版本兼容与安全
label 改名不影响 stable ID；添加 optional 字段为兼容候选，发布新版本；删除、类型/单位/粒度/权限/公式变化为 breaking，受影响规则显示依赖，必须重新预览/发布或暂停；禁止暗中回退到旧字段。发布绑定明确 source/metric/template version；只有经审核兼容映射才可升级，历史运行保留版本。所有字段默认 deny，can_send 单独授权；敏感信息不得出现在日志、群、模拟结果或导出中。目录同步和 group/member 权限不可证实时阻断发送；用户名字只用于展示和人工验证，内部 ID 唯一匹配。数据新鲜度缺失时，正常规则 UNKNOWN，数据质量规则可单独通知授权管理员；不把缺失当0。

## 7. 决策与批准门禁
本轮无真实 source adapter 测试、旧库调查、数据库连接或外发。建议负责人批准统一契约设计，但保留 source-by-source gate：实际字段、角色、权限、时区、币种、关联和 SLA 完整证据后再逐个签字。负责人决定栏：待确认（批准设计不授权写代码/迁移/真实 API）；接口总体状态继续 BLOCKED_BY_OWNER_DECISION 直至解决上述待决项。后续正式实施 PRP 必须引用批准的 source decision、分类和证据，未获批源不得纳入运行。

## 8. 全量业务接入工作包（B01–B24；对应 T11.01–T11.24）
下面是仓库模块/决策文件的只读证据与候选字段，不是已经开放的数据目录。此次树检查确认列出的后端模块目录存在；未逐字段、写入方、事件或生产数据核实。B01 作为首个最小可用真实源由 T05.02 批准后提前实施；每项独立 Source Decision（可引用本表已有决策并补通知用途）、字段血缘、权限和真实隔离数据验收。默认全部 NEED_OWNER_DECISION / BLOCKED，未知的业务源不能为赶进度用 mock 代替。业务 owner 与自动化 owner 对接，后者不修改业务公式。

| 编号/业务 | 源码候选归属（backend/app/modules/） | 候选能力/粒度/触发/角色（待核） | 既有证据或调查入口 |
|---|---|---|---|
| B01 Listing | data_pages, listing_rule_config, walmart_monitor | Listing 账户+店铺+Item ID；购物车、上下架、评分、评论、跟卖、售价、等级/生命周期；监控发布/定时；Listing负责人 | data-pages-daily-sales-listing-order-profit-decision.md、walmart-monitor-listing-projection-decision.md |
| B02 新品测评 | new_products | listing/测评对象；首售、观察期、等级、风险、测评结果；评分/确认事件；运营负责人 | 新品 module、现有评估规则/registry 待查 |
| B03 新品采购审批 | new_products, approvals | 申请/审批实例；申请、批准、驳回、待审批时长、采购数量；审批状态变化；当前审批人/申请人 | sku-progress-listing-purchase-0103-decision.md |
| B04 每日销售 | data_pages | LA business day + listing；销量、销售额、订单、环比；MART 发布；店铺/商品负责人 | data-pages-daily-sales-listing-order-profit-decision.md |
| B05 订单利润 | data_pages, settlement_profit | 正式利润粒度、成本完整性/退款/利润率；重算发布；授权财务/运营 | 同上；成本、送样等口径必须复用 |
| B06 广告 | data_pages, keyword_planning, integration_sync | 广告日事实/活动/关键词（实际粒度待查）；ACOS/ROAS/点击/转化/花费；同步发布；广告负责人 | 销售数据源决策含广告日事实，具体 source/字段待核 |
| B07 产品主数据 | product_management, products, sku_detail | 产品/SKU 主键；标签、采购价、头程、负责人；变更；产品负责人 | product-management-product-detail-sync-decision.md、products-basic-information-query-decision.md |
| B08 库存/WFS | warehouse_wfs, integration_sync | 仓库+商品/Listing 及平台账户；可售/在途/库存周转/缺货；库存更新/时间；仓库/运营 | warehouse-wfs-inventory-claim-decision.md |
| B09 独立站 | woocommerce_products, woocommerce_config | 站点+商品/Listing 映射；上架状态、售价、链接；目录同步/发布；运营 | woocommerce-products-catalog-rules-decision.md |
| B10 回款对账 | finance_cashflow, walmart_bills | 店铺/账单周期；账单失败、未回款、差异；账单同步/确认；授权财务 | finance-walmart-recon-payout-decision.md、finance-cashflow-statement-import-decision.md |
| B11 结算利润 | settlement_profit, walmart_bills | 结算周期/订单；差异、重算状态、成本缺失；计算完成；授权财务 | finance-settlement-profit-v3-decision.md、finance-walmart-settlement-sync-decision.md |
| B12 同步与任务中心 | integration_sync | 任务运行/账号/店铺；失败、超时、长期未更新、重试；任务终态/时间；任务owner | Task Registry、integration module 实际 run schema |
| B13 PMC 补货 | pmc_replenishment | 补货对象；建议量、预测售罄、已申请；计算发布/时间；PMC负责人 | calculations.py；可用 read model/权威待确认，不假设已接线 |
| B14 PMC 采购计划 | pmc_purchase | 采购计划/明细；待采购、审批、超时、数量；状态/时间；采购/审批人 | pmc-purchase-board-decision.md、dwd_purchase_plan |
| B15 PMC 采购单与到货 | pmc_purchase | 单/明细；交期、采购数量、收货、进度、逾期；刷新/时间；采购负责人 | 同上，dws_purchase_board、dws_purchase_sku_cycle |
| B16 PMC 国内批次 | pmc_domestic | 国内批次/明细；批次归属、进度；刷新；批次负责人 | pmc-domestic-board-identity-decision.md |
| B17 PMC 国内入库 | pmc_domestic | 入库单/明细；待处理、实收、差异、到货时间；发布/时间；仓库负责人 | pmc-domestic-inbound-board-decision.md |
| B18 PMC 打包审批 | pmc_domestic, approvals | 打包单/审批；申请、状态、等待；变更/时间；审批人 | pmc-domestic-packing-approval-decision.md、pmc-domestic-packing-approval-m2-decision.md |
| B19 PMC 打包/仓库 | pmc_domestic | 打包明细/仓库库存；计划/实包、分配、异常；发布；仓库负责人 | pmc-packing-warehouse-decision.md、pmc-packing-approval-allocation-arrival-decision.md |
| B20 PMC 发货/物流/海外到仓 | pmc_domestic, warehouse_wfs, integration_sync（候选） | 货件/跟踪/仓库；计划发货、轨迹、到仓差异；事件/时间；物流/PMC | 实际货件、物流 provider 及权限待查；无已批准统一数据源则 BLOCKED |
| B21 售后 | after_sales | 售后/订单；退款、退货、异常跟进；状态/时间；授权售后 | module/既有 Source Decision 待核 |
| B22 WFS 费用与异常 | wfs_fees, warehouse_wfs | 费用异常/Case；状态、金额、追回、待处理；状态/时间；授权财务/仓库 | module/正式费用与 Case 数据决策待核 |
| B23 清货及运营计划 | clearance, operation_plans, operation_logs | 商品/计划/任务；清货状态、计划期限、跟进；发布/时间；运营 | module/正式计划及清货决策待核 |
| B24 跨模块审批/AI 任务 | approvals, ai_runtime | 审批实例/AI task；待办、终态、超时；事件/时间；申请人/审批人/任务 owner | module/实际权限、任务记录及数据决策待核 |

每个 Bxx 交付顺序：①调查真实 router/service/repository/models/registry/同步发布者、当前 main 和现有决策；②确认唯一权威、粒度/复合键、每字段类型/单位/公式/时间/缺失、来源和角色、权限/字段敏感性，明确事件或可重放 cursor；③owner 签署 READY_FOR_PRP；④提交 provider manifest/contract test（不改引擎核心）；⑤隔离真实 read model 与页面正式口径比对，至少一条规则 dry-run；⑥如获单独授权再启用事件/发送；⑦证据回填 Data Interface/Task Registry。若不适用，owner 书面排除，不标完成。B20 等未证实源可先提供调查结论并 BLOCKED；不可捏造字段。T11 每项以本编号为粒度拆审批、适配、验收子步骤；先批准 B01 最小字段，其他源可并行调查。

## 9. 扩展能力注册契约与跨源反向影响
catalog 提供统一 ExtensionDescriptor：kind、key、version、schema_version、owner_ref、approval_ref、config_schema、input/output_contract、capabilities、permission_refs、limits、compatibility、implementation_ref、lifecycle。kind ∈ source/field_projection/relation/metric/function/trigger/recipient_resolver/action/channel/template_component；field_projection/metric/relation/模板参数可以配置化（仅已批准 provider/primitive），可执行 plugin 由部署的 allowlisted factory 提供，不允许动态执行页面代码。新 plugin 增加本域/业务 adapter 和注册声明，核心 evaluator/router/UI 无业务枚举或 switch；启动/发布验证重复 key/version、缺实现、版本、依赖环；未批准、缺 provider、停用时返回 CAPABILITY_NOT_READY，配置仅可保存草稿。模板组件声明渲染输入、支持渠道、长度/转义规则；前端通用 schema 控件，不为 PMC 写专属编辑器。自定义函数必须确定性、无 IO、类型/单位/资源有界，动作必须经过授权、幂等、可审计、明确失败/未知恢复策略；未来业务写动作必须独立高危 PRP，不属于第一期。

编译器从 rule AST/指标/模板/收件人/关系/触发器提取 transitive dependency closure，包含所有 source/version/field、关系路径、time/history、权限与身份，持久化 automation_rule_dependencies。事件以 source+changed fields 定位候选规则；关系声明 forward lookup 与 reverse locator（输入 changed target keys/old+new key、scope、revision，输出 root keys + completeness + cursor），聚合分组变化同时重算旧、新 group。反向定位仅走批准映射和 scope；多跳受限；无法准确定位时标 incomplete，执行有界分片重扫或暂停，而非无限扫/漏算；没有可靠旧键的删除/归属变更不允许声称完整增量。例：PMC 收货变更→经采购明细到批准产品/Listing 映射→定位受影响账户/店铺/Item ID→对引用 PMC 的 Listing 根规则增量重算。缓存键包含权限、source/contract、as_of、selection；禁止跨租户共享未过滤结果。T05.04/T06.03/T07.03 联合验证 A30。
版本升级支持 provider compare_revision(a,b) 及 stable change cursor；不能比较时使用事件 ID + 已批准 snapshot semantics，禁止字符串大小排序。时间触发依赖 scheduler slot/as_of，即使 source_revision 不变也重新计算。源提供事件能力需声明可靠性（transactional_outbox/replayable_bridge/snapshot_only）；snapshot_only 不能声称捕获瞬时变化。

## 10. 2026-12-01 源码复核增量（T01.03，调查中）
在本 PR 分支合入 main `d05eb64536763cd2c3ddc23dca721ab0b0239b59` 后，仅检查新系统源码；以下是候选能力证据，不改变本决策的 `BLOCKED_BY_OWNER_DECISION` 状态，也不批准通知用途或真实数据读取。

| 候选范围 | 已核对的源码事实 | 尚未满足的发布门禁 |
|---|---|---|
| B01 Listing | `backend/app/modules/data_pages/models.py` 的 `ListingManagementCurrentMart` 以 `source_account_ref + store_id + item_id` 设唯一约束，含 `calculated_at`、`owner_ref` 和 `source_lineage_json`；`backend/app/modules/data_pages/registry.py` 将其登记为 Listing 只读 MART，页面权限为 `products:read`。 | 必须逐字段确认可通知字段、owner 的内部身份映射、行与字段权限、刷新 SLA、事件可靠性；现有页面读权限不等于群发权限。 |
| B04 每日销售、B05 订单利润 | 同一 registry 指向 `mart_daily_sales_item_day` 和 `mart_order_profit_sku_day`，声明 LA business day、source account scope 和缺成本状态；模型见同一 `models.py`。 | 成本/利润字段敏感；通知用途、币种、日期闭合性、退款重算和历史版本仍须 owner 审核。 |
| B06 广告 | 最新 main 新增 `backend/app/modules/sem_ads/{models,router,service,sync}.py` 及 `backend/alembic/versions/20261201_0106_walmart_sem_ads.py`；原有 Data Pages 广告事实仍是独立口径。 | 不得将新增 SEM 模块自动视为 B06 的唯一权威；需比对粒度、字段、权限和同步完成语义。 |
| B12 同步与任务中心 | `backend/app/modules/integration_sync/models.py` 存在 `IntegrationSyncRun`、`IntegrationSyncRunEvent` 等治理表。 | 只读事件候选已存在，但通知用途、可重放事件键、scope、异常语义和任务 owner 仍未批准。 |
| B02 新品测评、B03 新品采购审批 | `backend/app/modules/new_products/models.py` 中 `NewProductRegistry` 以 `source_account_ref + store_id + item_id` 唯一；`NewProductPerformanceCurrent` 经 registry_id 保存窗口、分数、数据状态与 `calculated_at`；`PurchaseApplication` 保存申请版本、状态、申请人和审核时间，`ActionEvent` 为独立事件记录。 | 这些是候选持久化事实，不能把测评分数或申请事件直接外发。需核对已发布/试算区分、审核权限、可重放事件键、含个人信息字段的用途和完整性。 |
| B07 产品主数据 | `backend/app/modules/products/models.py` 的 `products` 以 SKU 唯一并有软删除时间；`product_platform_listings` 独立保存平台关联；`product_management/models.py` 另有价格当前表和人工标签；`sku_detail/models.py` 有 SKU 身份、当前资料与图片。 | 不能以 SKU 代替 Listing 业务键，也不能凭多个模型并存推定通知权威；需产品 owner 确认主数据与价格/标签的字段来源、账户范围、敏感价格权限及发布版本。 |
| B08 库存/WFS | `backend/app/modules/warehouse_wfs/models.py` 可确认 WFS 费用事实、结算采集和费用异常 case；`inventory_flow_models.py` 是库存估值流水 ODS。 | 这些模型本身不能证明实时 WFS 可售库存完整，更不能推导零库存；需找到库存权威快照、账号日采集完成证据、粒度/刷新 SLA 后再确定可通知字段。 |
| B09 独立站 | `backend/app/modules/woocommerce_products/models.py` 定义 `raw_woocommerce_products`、`dim_woocommerce_products` 与 `map_woocommerce_listing`，映射含源账号/店铺/Item ID 和目标站点/商品 ID。文件注释明确外部同步与导出尚未注册。 | 不得把模型存在当成同步已上线；需核对源身份授权、映射确认、站点范围、发布时间及实际同步可用性，未证实前不能做在线规则源。 |
| B10 回款对账 | `backend/app/modules/walmart_bills/models.py` 有账单行 ODS、账单周期 MART；`payout_models.py` 有账户配置、人工配对、复核事件和跟进记录；`finance_cashflow/models.py` 另有现金流水、账户和审核状态。 | 不得混用账单周期、回款配对和现金日记账三种粒度；确认财务字段权限、账户隔离、已确认/待确认状态及是否允许通知到个人或群。 |
| B11 结算利润 | `backend/app/modules/settlement_profit/models.py` 有订单行事实、店铺月事实、商品月 MART、月结锁定及人工调整等独立模型。 | 利润、成本和人工调整高度敏感；需确认闭账/重算版本与受众、月度及订单粒度、币种、缺失成本语义和敏感字段外发策略。 |
| B13 PMC 补货 | `backend/app/modules/pmc_replenishment/calculations.py` 是按 Item ID 计算的纯函数，`ItemInput` 从 DWD/DWS 组装；该目录没有独立已核实的补货 read model。 | 不能把纯计算函数或页面输入当成可订阅事实；须确认计算结果的持久化、发布版本、负责人和可回放事件。 |
| B14 PMC 采购计划、B15 采购单/到货 | `backend/app/modules/pmc_purchase/registry.py` 将只读看板映射到 `dws_purchase_board`、`dws_purchase_sku_cycle`、`dwd_purchase_plan` 等；`gate3_models.py` 另定义采购单行和人工交期修正。 | 必须分别锁定计划、订单、明细、到货的 grain 和稳定键；人工修正不能误当上游原始事实；当前 `pmc:purchase:read` 权限不自动授予通知或群发。 |
| B16 PMC 国内批次 | `backend/app/modules/pmc_domestic/registry.py` 明确批次只读 API 来自 `dwd_domestic_receipt_batch` 及 link 表，权限 `pmc:domestic-batch:read`。 | 批次与入库/打包不能混用主键；来源是否完整、账户/仓库隔离和新通知用途均待批准。 |
| B17 PMC 国内入库 | `backend/app/modules/pmc_domestic/inbound_models.py` 有仓库对账 ODS、发布治理表及 `mart_domestic_inbound_batch_board`。 | 只有发布后的 MART 可作为候选；需验证版本、差异定义、权限及缺失/未发布语义，不直接读 ODS。 |
| B18 PMC 打包审批 | `backend/app/modules/pmc_domestic/packing_models.py` 有手工申请、待编辑、打包单和不可变打包事件；`backend/app/modules/approvals/service.py` 另访问通用 `app_approval_requests`。 | 两套审批对象不能凭状态文本合并；待确认权威审批入口、当前审批人、个人信息边界、已提交事件的可靠性。 |
| B19 PMC 打包及仓库 | `backend/app/modules/pmc_domestic/warehouse_models.py` 有箱组/箱行、备注、差异 case 及专用 notification outbox；`packing_models.py` 有分配；`packing_stock_models.py` 有额外分配。 | 现有 outbox 不等于通用通知引擎可复用的授权渠道；库存余额、分配和异常需由该业务 owner 确认同一版本和 grain。 |
| B20 PMC 发货、物流、海外到仓 | 对 `pmc_domestic` 现有模型与路由的只读检索未找到可直接证明三段物流状态的统一 read model；目录含到货备注类别，但不能代表完成海外到仓事实。 | 标记无已证实权威源；负责人提供实际货件/物流/海外到仓接口与血缘前保持 BLOCKED，不创建推测性 adapter。 |
| B21 售后 | `backend/app/modules/after_sales/repository.py` 当前按账号受限查询退货/退款事实，并以 Daily Sales 取负责人映射；该模块没有独立 ORM 模型。 | 必须确认实际退款事实表/发布者及客户/订单敏感字段许可；页面聚合 SQL 不是自动化可直接复用的 source contract。 |
| B22 WFS 费用与异常 | `backend/app/modules/wfs_fees/models.py` 有费用文件 RAW、费用行事实、人工调整和检查 MART；`warehouse_wfs/models.py` 有另一个费用事实与异常 case/检测证据。 | 存在不同口径与阶段，需明确权威 case 和金额、币种/理赔状态、账号范围及客户/商品字段发送权限。 |
| B23 清货及运营计划 | `backend/app/modules/operation_plans/models.py` 有计划周期、商品计划、导入批次及事件；`clearance/local_store_v28.py` 说明本地测试写入隔离路径，不能把此本地路径视为生产权威。 | 清货与运营计划需分开核对正式 read model、发布者、权限和计划/实际版本；不得连接本地诊断存储作为引擎 source。 |
| B24 跨模块审批/AI 任务 | `backend/app/modules/approvals/service.py` 访问 `app_approval_requests` 与事件表；`ai_runtime/tasks.py` 是 Celery 任务实现，不等于已证明的统一 AI 任务事实表。 | 要先确认各审批类型的数据/动作权限和 AI 任务的持久化读模型、owner、敏感 payload 禁发策略；不能把 Celery 注册任务直接当事件源。 |
| 人员、部门和旧通知 | `backend/app/modules/iam/feishu_directory_service.py` 声明员工、部门等目录字段；`backend/app/modules/notification_rules/engine.py` 的旧规则字段集合按事件类型固定。 | 目录字段不等于已授权群聊或有效收件人；通用引擎不直接复用旧硬编码事件字段作为动态 catalog。 |

B01–B24 现有源码候选证据如上，但仍未完成逐字段血缘、实际写入方、权限、通知用途和隔离数据验证；B13、B20、B23、B24 的权威读取模型尤其不明。全部不得标为已接入。下一步按 Bxx 单独记录 source decision 与字段字典证据，由 owner 逐项签收后再实现真实 provider。

## 11. B01 Listing 首批字段决策表（已批准隔离只读试算）

候选读取层为 L9 `mart_listing_management_current`，一行代表一个 `source_account_ref + store_id + item_id` Listing；该组合在 `data_pages/models.py` 有唯一约束。`integration_sync/data_pages_real_sync.py` 的 `_listing_mart_refresh_sql()` 从 `dim_walmart_listings` 读取状态和 WFS 库存并 upsert 到该 MART；`calculated_at` 是 MART 计算时点，不是平台事件时点。`data_pages/registry.py` 登记页面读取权限 `products:read` 和账户范围，但这**不**授权自动化群发。MART 属于可重建读模型，权威仍在既有 DIM/事实及其原同步链；本引擎不得直接调外部 API 或把刷新时间冒充事件版本。

| 字段组 | 已批准的首批用途 | 只读源码证据 | 后续正式通知仍需批准/校验 |
|---|---|---|---|
| `source_account_ref, store_id, item_id` | 仅内部复合身份和 IAM 账户过滤；不进入消息正文 | `ListingManagementCurrentMart` 唯一约束；页面 registry 的账号 scope | 店铺 scope 与 Item ID 的前端/通知展示权限；跨账号绝不合并 |
| `listing_status` | 站内安全试算的状态条件，保留 NULL=UNKNOWN；不外发 | `data_pages_real_sync._listing_mart_refresh_sql()` 写 `l.standard_status` | 原始到标准状态的映射版本、迟到及缺失行为，业务 owner 批准条件语义 |
| `wfs_available_quantity` | 站内安全试算的 WFS 数量条件，NULL=UNKNOWN、0 才是明确零 | 同一 SQL 写 `l.wfs_available_quantity`；模型为 `numeric(18,4)` | 库存采集完整性、单位/时效、是否允许数字进入消息正文 |
| `calculated_at` | 仅展示或校验 MART 新鲜度，不作为来源事件或业务时间 | 同一 upsert 写计算时间；registry 明示 freshness | 正式 SLA、旧快照处理与定时扫描间隔 |

首批**明确不纳入**：`title`、SKU/MSKU、URL、价格、利润/广告、`owner_ref`、标签、GPT 链接、`source_lineage_json`、`listing_start_at_utc`、购物车/跟卖/评级/生命周期及监控派生值。这些字段涉及另一条来源、人工字段、敏感内容或不同业务语义，必须逐字段血缘和用途批准。负责人在本任务中明确批准上述四组字段**仅用于现有账号权限内的隔离只读试算**；不批准生产数据读取、真实通知、群聊或其他字段。初期声明为 `snapshot_only`，只能做有界快照试算；不能声称捕获瞬时状态变化，不能生成真实通知或外部发送。状态为 `APPROVED_FOR_ISOLATED_READ`，其余用途仍是 `NEED_OWNER_DECISION`。D04 群聊字段范围和 D06 正式生产参数另行集中签收。

本地适配验证：`backend/app/modules/automation/listing_adapter.py` 在通用 `ProviderReader` 的只读事务与 IAM 复核后，按稳定业务键读取以上四组字段。为满足快照合同，它在内存中对这些字段计算 `snapshot_revision` SHA-256；这是技术指纹，不是额外业务字段、源事件版本或可重放游标，不批准基于它发送状态变更通知。分页游标引用 MART UUID，仅供本次受权限保护的读取，不作为 Listing 业务键。当前仅以合成 catalog 批准器在隔离数据库测试，真实 manifest/运行注册仍未获准。
