# #511 M1–M8 · 接口数据源决策

[需求](../../../PRPs/rbac-phase1-m1-m8-initial.md) · [门禁](../../delivery/backend-data-source-decision-gate.md) · [分层](../database-layering-standard.md) · [字段规范](../field-standardization-standard.md)

**READY_FOR_PRP**。基线 70fc69ae，结论均为 NEW_SYSTEM_OWNED。依据仓库模型、路由和既有数据源决策，只改变访问控制与通知披露边界。实际角色成员、授权店铺、来源账号、待发数量未查询，属执行输入，不能推定。旧库、历史迁移采集、双写、外部实时批量查询及临时数据源退出计划均不适用。

|对象、粒度|权威来源及更新时机|读写、限制与失败处理|
|---|---|---|
|IAM 用户 × 权限键 × 范围类型|[IAM](../../../backend/app/modules/iam/rbac_repository.py) 当前有效用户、角色、权限目录、角色绑定、app_role_data_scopes、个人覆盖和 app_user_data_scope_denials。G4、L12|请求、任务执行、实际发送和批次事务内重新解析。角色范围并集，按类型用个人指定替换，显式拒绝优先。不得把登录缓存、旧通知快照当授权。只写批准的增量与 iam_audit_events|
|WFS 来源 × 店铺 × 账期 × 行|[WFS 模型](../../../backend/app/modules/wfs_fees/models.py) 的 fact_walmart_wfs_fee_lines、mart_walmart_wfs_fee_checks、manual_wfs_amount_versions、manual_walmart_wfs_fee_adjustments、cfg_wfs_period_review、audit_wfs_period_actions、ops_walmart_wfs_report_jobs。L8–L12|使用现有发布版本及最新状态。引用导入文件和任务必须反查全部所属店铺，关联不完整阻断。原始文件 L2 仅作证据，不向页面直接提供。沿用既有金额与审核写服务，权限修复不改事实或审定规则|
|广告来源 × 店铺 × 发票版本|[账单](../../../backend/app/modules/ads_billing/router.py) 的 fact_ads_billing_invoices 和发票行，[对账](../../../backend/app/modules/ads_billing/reconciliation.py) 现有 dim_lingxing_stores 及账单、扣款和广告证据。L6–L9|仅当前可用版本，使用已批准来源与唯一店铺映射。授权范围先于汇总、分页及证据查询。缺映射、重名或跨来源冲突拒绝，不能用显示名称推测。保留原对账算法|
|规则版本 × 对象 × 接收人 × 尝试|[数据源适配器](../../../backend/app/modules/notification_rules/studio_sources.py)、[运行时](../../../backend/app/modules/notification_rules/studio_runtime.py) 的 ops_notice_heads、ops_notice_versions、ops_notice_states、ops_notice_outbox、有效用户与负责人映射。L6、L9、L11、L12|版本和命中对象作证据，当前 IAM 决定披露。源数据超时按 maxAge 停止。队列只持有受控引用及投递必要信息，旧明文不能作为新投递授权。发送失败不切换到范围更大的渠道|
|发布批次 × 角色 × 差异|[补权](../../../backend/app/modules/iam/phase1_batch.py) 的原授权快照、外部批准清单、批次审计与[纠正记录](rbac-phase1-review-correction.md)。G4、G5、L12|清单仅限定允许新增的上界。现有状态由实际数据库决定。缺快照或有漂移时停止，历史审计只追加|

字段遵循 G3/G6。来源键 source_account_ref、店铺 store_id、资金账户 account_key 分域，ID 保留字符串及前导零，禁止用名称拼接作为权限键。空集合不表示全部。金额沿用原精度和 currency_code，汇率、账期、原业务日及计算规则不变。UTC 留痕，台北展示。新增映射必须登记源列、类型、空值语义、敏感等级、权限键、范围维度和测试样例，未知默认拒绝。仅保留必要审计摘要，沿用原归档策略。若必须增加新权威来源、永久存储明文或改变业务粒度，先更新决策并复审。
