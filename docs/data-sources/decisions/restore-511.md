# #511 恢复专项 · 接口数据源决策

**READY_FOR_PRP** · 存量系统自有数据 NEW_SYSTEM_OWNED，未决来源 NEED_OWNER_DECISION 为 0。依据 [IAM](iam-rbac-phase1-decision.md)、[WFS、ADS、通知](rbac-phase1-m1-m8.md)、[资金账户与审核证据](rbac-phase1-n1-n12.md)、[决策门禁](../../delivery/backend-data-source-decision-gate.md)、[分层](../database-layering-standard.md)、[字段规范](../field-standardization-standard.md)。仅决定权威来源，方案、普通用户授权和发布仍待分别确认。

|领域与粒度|权威数据、血缘与更新时点|失败及恢复|
|---|---|---|
|身份、用户 × 角色 × 权限 × 范围|有效会话和 app_users、app_user_roles、app_roles、app_permissions、app_role_permissions、app_role_data_scopes、app_user_data_scopes、app_user_data_scope_denials。每次请求及异步执行时复算，iam_audit_events 留痕|会话失效或主体不唯一拒绝。不能从用户名、角色名称、客户端字段推导超管。以批次差集撤销授权|
|资金账户 × 业务月 × 流水|dim_finance_cash_accounts、std_finance_cashflow_lines、manual_finance_cash_line_state、evt_finance_cash_line_reviews。原币和业务日取流水，当前状态和版本取状态表，历史取事件。作废按 landing_finance_cashflow_imports 与 std_finance_cashflow_line_occurrences 核对共享流水|交易中锁定受影响记录，更新前复验状态和锁月。版本过期拒绝，禁止改写原件或删除事件。按已有事件追溯和追加补偿|
|WFS 费用行 × 账期 × 版本|fact_walmart_wfs_fee_lines、manual_wfs_amount_versions、manual_walmart_wfs_fee_adjustments、mart_walmart_wfs_fee_checks、cfg_wfs_period_review、audit_wfs_period_actions。以现有金额版本和账期快照判定，沿用既有重算路径|检查锁账、旧版本、依赖和快照。撤销记录新事件，禁止删除历史版本或改外部原单|
|ADS 来源 × 店铺 × 账单|沿用 ads_billing/reconciliation.py 现有发票、广告证据和 dim_lingxing_stores 映射。WFS 同步沿用现有来源登记与任务状态|不能凭名称推测映射。普通角色先过滤再聚合或导出。未映射项按原有业务规则单独列示|
|规则版本 × 对象 × 接收人 × 投递尝试|ops_notice_heads、ops_notice_versions、ops_notice_states、ops_notice_outbox、studio_sources.py、现有渠道绑定及负责人关系。发送时回读有效规则与数据，按接收人当前权限渲染。投递记录用原回执与状态|引用失效或渠道不可信时记录原因。无明文回填、无旧队列重播、无真实试发。不可恢复的旧脱敏字段如实标明|
|商品、任务、采集、集成|原 data_pages、clearance、integration_sync、walmart_remote、business_connectors、decodo 模块的同一实体 ID、查询服务及已有审计。仅改变可访问性与入口，不改计算、状态机或外部请求协议|接口不可用显示错误，不以静态数据替代。后续如需新增数据集，在该分片编码前重新决策|

短期与长期均使用现有 PostgreSQL 和模块服务。界面缓存、Redis、前端快照不作授权或账务权威；任务消息只传受控引用。无需旧库、双写或临时采集，退出条件不适用。资金账户、店铺、来源分别按 account_key、store_id、source_account_ref 识别，空集合不代表全部。金额 numeric(18,4) 携带 currency_code，沿用 fx_rate、fx_date、fx_source 和原业务日。时间 UTC 留痕，台北展示，Walmart 业务日沿用洛杉矶口径。敏感域含账户、利润、员工身份与消息，日志仅留必要摘要。若新增表、回执、字段来源或补偿机制，先补充粒度、保留期、字段字典及回退决策，禁止默认改用其他数据源。
