# 接口数据源决策 · 财务 WFS 账期审核

对应[需求](../../../PRPs/finance-wfs-period-review.initial.md)。主责架构师。状态 **READY_FOR_PRP**，仅表示数据来源及用途明确，负责人已选择现有结算账单与 WFS 明细对账、编辑原行平账、按期审批和利润准入规则。技术设计待 PRP 评审，不授权实施、接库或回填。

## 前置调查

| 调查项 | 证据和结论 |
|---|---|
| 旧页面、旧 API、文件 | 仅据 [V1 PRP](../../../PRPs/finance-wfs-fees-v1.md) 记载，历史仓储及入库导入涉及 aiFinanceRoutes.ts、pmcFeeDetailRoutes.ts。未核验旧页面路由或接口，未访问旧系统，本期无需依赖 |
| 现页面和 API | [WFS API](../../api/finance-wfs-fees.md)、[订单审核 API](../../api/finance-order-review.md)。订单审核仅作交互参照，其订单覆盖范围不能决定 WFS 账期 |
| 读取表与写入方 | 见下表。[账单模型](../../../backend/app/modules/walmart_bills/models.py)、[费用模型](../../../backend/app/modules/wfs_fees/models.py)、[核对服务](../../../backend/app/modules/wfs_fees/service.py) |
| 定时、脚本、外部重取 | 复用领星账单同步、WFS 报表任务和入库运输导入。缺报表走现有流程，不在页面查询时重拉，无新增定时或脚本 |
| 人工写入 | 现有 adjust 支持重新分摊、公司承担，verify 标记核实。现有调整表 kind 受限，不能当作金额覆盖使用。金额版本和审批记录由受控服务写，禁直接 SQL |
| 少量配置、短长期 | 复用现有分类映射与容差，记录规则版本。配置不能替代财务事实。短长期都读新库，旧库退出条件不适用 |

## 数据集分类与血缘

下表路径相对 backend/app/modules。唯一业务键为来源账号、店铺、report_key、币种。明细再加稳定 line_key，保留 id 和输入批次指针。账单日仅用于筛选。

| 数据集与分类 | 权威源 → 字段与公式 | 层级、写入与读取 | 更新、风险及切换 |
|---|---|---|---|
| 账期 NEW_SYSTEM_OWNED | mart_walmart_bill_periods.report_key、report_date → 账期与账单日 | L9，账单同步维护，WFS 期查询读取 | 同步提交后刷新。附加只有报表的期，未归期单列 |
| 账单 REBUILD_SYNC | 已落库 ods_lingxing_walmart_bill_lines.transaction_description、amount → bill_amount | 现有领星同步标准明细 L3，WfsFeeService.refresh_checks 的过滤和映射 | 复用已建链路，无新同步。排除删除、missing 和配送费，按当前有效行带符号汇总 |
| 原报表 REBUILD_SYNC | fact_walmart_wfs_fee_lines.amount_usd → original_amount | L8，WFS report_sync 或入库人工导入经 WfsFeeService 落表 | 每批成功后更新。排除缺失、被替代、子行。L2 raw_walmart_wfs_fee_files 仅追溯来源批次，不在线读取原件 |
| 人工编辑 NEW_SYSTEM_OWNED | 拟 manual_wfs_amount_versions → effective_amount，取匹配当前原行版本的唯一有效值，无编辑用原额 | L10，拟 WFS 平账服务写，核对与利润适配器读取 | 编辑、撤销后重核。冲突阻断，不跨原始版本套用。原值和历次版本保留 |
| 核对 NEW_SYSTEM_OWNED | mart_walmart_wfs_fee_checks 现存分类结果，拟 L9 期视图聚合两侧，delta = bill_amount − effective_total | WFS 核对服务统一写，列表、分类、审批共享 | 每次来源或编辑变更后重建。现有核对只读原额，切换前须比对，禁直接求分类状态交集 |
| 审批 NEW_SYSTEM_OWNED | 拟 manual_wfs_period_reviews 与 audit_wfs_period_actions → review_status、version、审核快照 | L10 当前结论、L12 追加事件，WFS 审核服务写，利润和月结只读 | 随动作事务更新。与结论绑定的数据版本失效即阻止使用，保留历史 |
| 利润准入 NEW_SYSTEM_OWNED | 审批快照、有效费用归属 → 可计算、可月结 | settlement_profit/store_month/compute.py 当前区分仓储权重、入库、其他服务费，拟在输入层接入 | 单独切片切换，按期与现有账单贡献对比，禁止将平账差额另加一笔成本 |

REBUILD_SYNC 指已完成接入的外部权威数据，短期和长期均只消费既有落库结果。其余为本系统唯一写入，新增版本与视图核验通过后切换，不双写旧库。人工确认、金额权限和店铺范围由后端逐请求检查。

## 候选字段契约 v1 与标准化

遵循[分层](../database-layering-standard.md)和[字段标准](../field-standardization-standard.md)。上表新字段均为 candidate，实施前批准版本契约并登记。金额 numeric(18,4) 以十进制字符串传输，currency_code=USD。单期缺侧金额及差额为 null，非零值缺失不得补零。分类单边缺项记录存在标志，完整期总额按各侧实际行独立汇总。审批枚举见 PRP §7。

1. 捕获原字段、原行、文件或运行编号和采集时间。
2. 按上表 v1 映射字段名，保留来源。
3. ID 保持字符串，金额精确十进制，拒绝溢出或超精度。
4. 缺值、已确认零、尚未加载分别处理。
5. 原始描述保留，人工原因去首尾空白并校验非空。
6. 复用 LX_FEE_NAMES，未知分类保留原名提示，禁止静默丢行。
7. 单位转换 not_applicable，仅按笔计数，不合计异构数量。
8. 校验 USD，不换汇，跨币种阻断。
9. Walmart 业务日 America/Los_Angeles，账单日保留来源日期，事件 UTC 存储、Asia/Taipei 展示。
10. 复用来源账号、店铺、期、行映射。身份冲突或归期不明隔离并提示。
11. 每批记录重复、缺侧、归期、分摊守恒、容差等检查结果、数量、时间、责任服务。绝对差额严格小于 0.015 USD。
12. 关联请求、批次、转换版本、操作者、原因、输入摘要及目标版本。撤销追加事件，重放按幂等键去重。审计历史不随视图重建删除。

## 账期确认与审核分离

沿用整期账单、有效费用、报表覆盖和不可变事件。确认仅针对当前金额及来源快照，不能作为初审、利润准入或终审依据。只承认有人工初审人的审核结果。系统不得写入通过初审的事件。

## 入库运输费归期

在同来源、同店、同货件内，将专报期间内的结算交易原行（包括已替代行）按货件合并。只有一个有效账期、原币金额精确相等且没有汇总金额覆盖时，专报继承结算归期，仅替换对应汇总行。缺失或歧义保留待核。专报截止日不能作为结算账期。月结锁定，历史纠正独立于查询和部署。

## 风险与最终建议

账单晚到须重新归期，核对未追上来源版本时显示更新中并阻止审核。敏感金额和凭证按字段与店铺授权，日志不写凭证内容。大范围查询用期索引和分页，不在线扫描原件。停用新写入口后保留版本与历史，按原批次可复核。

无 NEED_OWNER_DECISION 数据集，无旧库读取、迁移、外部调用或生产操作要求。负责人已确认业务比较对象与审批原则，拟议表结构、编辑生效时点与切换范围随 PRP 待审。
