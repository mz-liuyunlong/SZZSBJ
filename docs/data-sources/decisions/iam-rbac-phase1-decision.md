# 权限整改一期 · 既有接口授权数据源决策

调查日期 2026-12-24，架构师，基线 5218145c。关联[需求](../../../PRPs/rbac-phase1-initial.md)及[一期评审稿](../../../PRPs/rbac-phase1.md)。本决策限定于既有接口授权，不覆盖新增业务数据接入。

|范围|接口总体状态|是否包含 NEED_OWNER_DECISION|负责人状态|
|---|---|---|---|
|既有 IAM 授权关系及 A01–A07 校验，业务字段来源不变|READY_FOR_PRP|否|负责人已确认一期 PRP|
|J01 资金账户授权、跨账户审批可见性和经办身份|READY_FOR_PRP|否|D1、D2 已确认，历史证据缺失必须拒绝|

**接口总体状态为 READY_FOR_PRP。** 负责人已确定唯一授权来源，J01 先用合成数据验证，不推断线上历史完整性。 A01–A07 可按各自范围独立评审。阶段评审稿不替代单接口的审批。若增加接口、业务字段、回填或改变取数责任，先补对应决策。

## 1. 接口与范围

- A01–A02 筛选、导出及评级跟进，GET/POST /api/listings/walmart/*、PATCH /api/listings/evaluation-followups/{task_id}。参照[数据页决策](data-pages-daily-sales-listing-order-profit-decision.md)和[评级预览](listing-evaluation-preview-decision.md)。
- A03 POST /api/clearance/applications 及撤销、重算等动作，沿用[清货中心](clearance-center-20261106.md)。
- A04–A05 GET/POST /api/integrations/walmart-remote/*、PATCH /api/integrations/sync-anomalies/{anomaly_id}。
- A06 GET /api/business-rules 下 connectors、notification-rules、decodo 的业务读取。A07 PATCH /api/settings/rbac/roles/{role_key} 及兼容入口。
- J01 GET/POST /api/finance/cashflow 下现有日记账操作。沿用[流水导入决策](finance-cashflow-statement-import-decision.md)及原日记账 PRP。原有数据授权不能推导出对普通角色的全账户授权。

## 2. 数据集、粒度与血缘

|数据集及粒度|权威来源、原始字段与用途|分类|写入、读取、新鲜度和退出条件|
|---|---|---|---|
|主体、权限目录及一条角色授权|app_users、app_user_roles、app_roles、app_role_permissions、app_permissions 的用户、角色、permission_key、启用状态和版本。按现有 IAM 解析|NEW_SYSTEM_OWNED|用户与角色管理维护，鉴权读取，变更提交后下次请求重验。长期保留同源|
|每用户或角色每类范围|app_role_data_scopes、app_user_data_scopes、app_user_data_scope_denials 的 scope_type 与范围值。按当前继承、覆盖与拒绝规则解析|NEW_SYSTEM_OWNED|IAM 配置写入，仓储层每次操作取有效范围。无数据或无法解析时拒绝，不从前端取授权|
|对象归属，一条任务、申请或业务记录|原模块按对象 ID 查询其已存账号、店铺、申请人和当前状态。已有业务数据继续按原决策读取，分类仅指本系统维护的授权关联|NEW_SYSTEM_OWNED|由业务服务维护，写入事务复读。不得改变业务来源或把请求传入的范围当授权|
|资金账户主数据与本地审批动作|dim_finance_cash_accounts.account_key、evt_finance_cash_line_reviews 的 line_uid、actor 与事件，manual_finance_cash_line_state 的当前状态|NEW_SYSTEM_OWNED|账户管理及事件服务写入，日记账服务按业务对象读取。原记录不重写|
|资金账户范围与审批单关联可见性|std_finance_cashflow_lines.account_key → 账户主键。std_finance_feishu_approvals 的可见归属、无关联审批、跨账户导入及全局同步需确定授权规则|NEW_SYSTEM_OWNED|D1 按独立 cash_account 授权。审批单自身无资金账户主键，须按流水状态 refs 和拆分关联反查所有相关账户，逐一核权。未关联、全局任务仅显式全部范围可操作。无法证明归属则拒绝|
|每笔审核轮次的经办和初审身份|导入、手工录入及变更操作者与事件链需形成可验证关系，现有 actor 不能证明所有历史经办身份|NEW_SYSTEM_OWNED|D2 按流水 first_import_id、last_import_id 及有效 occurrence.import_id 关联 landing_finance_cashflow_imports.uploader，手工录入同源。结合本轮事件 actor 与有效初审人核验。证据缺失、歧义或不可识别均拒绝审核，人工核验，不回填|

本次只判定权限，不新增业务输出字段、金额公式或聚合。标准字段保持 permission_key、account_key、line_uid、actor 等现有语义。权限判定没有币种换算。流水沿用业务日期和原 currency_code、numeric(18,4) 精度。审计 UTC 存储，Asia/Taipei 展示。拒绝事件按请求记录，不能记录原文件、原始审批正文、完整账户或联系方式。

## 3. 分层、风险及决定

IAM 属 G4 权限治理。账户 L7、标准流水与审批 L3、人工状态 L10、事件 L11、审计 L12。G3 兼容既有请求，G5 版本控制，G6 字段保持原意。短期和长期均沿用 PostgreSQL。无旧库、外部实时批量查询、RAW 在线授权来源、双写、迁移或新缓存。敏感领域为财务、员工、店铺及集成信息。本次未连接数据库或调用外部服务。

证据见 backend/app/modules/iam/{repository,rbac_repository,rbac_schemas}.py、backend/app/core/{permissions,permission_policy_v2}.py、backend/app/modules/finance_cashflow/{models,router,journal}.py。按[决策门禁](../../delivery/backend-data-source-decision-gate.md)执行。

- [x] 授权数据和原业务数据分开，既有字段与写入责任不变。
- [x] D1 已确认。models.py 中账户和关联键、service.py 中审核状态及 manual_lines.py 中 uploader 为仓库证据。
- [x] D2 已确认。历史身份不明只读。
- [x] J01 接口实施前运行合成样本验证，多账户、未知身份、跨轮次及初审撤销均需覆盖。
- [x] 2026-12-24 项目负责人确认 D1、D2 和一期开发。限制同 PRP，不授予任何实际账号。

负责人决定按 D1、D2 执行。任何批准均不自动授予生产访问、真实执行、回填或部署权限。

## 负责人补充决定 · 账户月结

按标准流水的 account_key 和 business_date 归月，排除已作废流水。左连接事件对应的人工当前状态。缺状态按未终审，不能因为缺行而锁定整月。在台北时间上月及以前，有有效流水且全为 ok2 时返回 month_closed=true。锁定规则由请求时状态决定，无定时任务，不读取结算利润的店铺关账数据。写操作按账户编号顺序加事务锁，重新核对目标月份，冲突返回 CASHFLOW_MONTH_CLOSED。采集可用性派生字段 recovery_ready 同时检查已有通道与回收开关，角色校验独立执行。

## #511 S01–S08 一次性授权工具（已批准）
按专项 PRP 第 6 节使用现有 IAM 角色、范围、用户、有效会话和 JSONB 审计。角色与用户稳定标识及指定账户由受控输入绑定。资金账户、审核事件、导入来源及流水仅用于只读核验。使用同库审计作为事务提交证据，无新表、外部接口或业务数据写入。
