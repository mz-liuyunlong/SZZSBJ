# 业务数据源统一注册协议及数据源决策草案（AUTO-PRP-03）
> Status: Draft / Owner Approval Required / Implementation: NOT AUTHORIZED
> Baseline: e67984b600c71723b44ff2dc1039aa1a969cdd36 (main, PR #377); 2026-12-01。
> 本文件只用于方案验收，不是实现、迁移、外发或部署许可。五份文件须作为同一设计包审查，冲突时以 AGENTS.md 和已批准的数据契约为准。

关联 [总 PRP](../../../PRPs/automation-engine.md)、[DB](../../../PRPs/automation-engine/database-design.md)、[执行](../../../PRPs/automation-engine/rule-execution.md)、[验收](../../../PRPs/automation-engine/onboarding-acceptance.md)。
- 调查日期：2026-12-01；调查人：AI Architect（只读 GitHub）；目标：自动化 catalog、preview、internal event、runtime reads；method/path 见总 PRP。
- 接口总体状态：BLOCKED_BY_OWNER_DECISION；contains NEED_OWNER_DECISION: yes；负责人批准：待确认。现有已批准业务决策不自动授权新通知用途。当前仅设计文档可验收，后端接口实施门禁未通过。
- 旧系统：未读 old-system、未读 legacy MySQL，在线使用不适用；不调用外部 API、不连接生产库。短/长期均从新系统获批 read model 和标准事件读取，不建立旧库 fallback。遗留退出条件不适用。

## 1. 前置证据与数据集决策
现有源码 registry：backend/app/modules/data_pages/registry.py、backend/app/modules/pmc_purchase/registry.py、backend/app/modules/pmc_domestic/registry.py（存在，具体契约待复核）。既有 [销售/Listing/利润决策](data-pages-daily-sales-listing-order-profit-decision.md) READY_FOR_PRP；[PMC采购决策](pmc-purchase-board-decision.md) READY_FOR_PRP（收货单已重评，但无生产授权）；[国内批次/入库决策](pmc-domestic-board-identity-decision.md)、[入库](pmc-domestic-inbound-board-decision.md) 作为候选证据，未逐字段复核。旧页面/旧 API/脚本/人工写库：不适用（不采用旧系统；本轮无生产调查）；新系统写入方以既有决策及 provider 审核为准。外部平台重新获取：不适用通知引擎（由已有同步负责）；少量配置数据：nr2_ 草稿一次性迁移需单批批准。下表为候选来源，不是开放清单：
| 数据集 | 现有候选权威/写入方证据 | 分类 | 短期→长期 / 退出条件 | 待确认 |
|---|---|---|---|---|
| 自动化配置、版本、事件和运行记录 | 新引擎，AUTO-PRP-02 | NEW_SYSTEM_OWNED | 本域写入、审计 | schema/保留/权限 |
| 旧规则 nr2_ | 0059 biz_notification_templates，notification_rules/router.py | MIGRATE_ONCE | 预览映射核对、旧行保留，切换后新规则单一写入 | 迁移授权与映射 |
| Listing | mart_listing_management_current；data_pages registry；integration_sync/DIM/FACT/MART 血缘 | NEED_OWNER_DECISION | 批准后复用新 MART，不重复同步 | 字段/数据新鲜度/权限/owner/事件 |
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
