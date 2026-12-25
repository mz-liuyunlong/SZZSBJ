# #511 存量整改数据源决策

**READY_FOR_PRP**　[需求](../../../PRPs/rbac-phase1-n1-n12-initial.md)。沿用 [IAM](iam-rbac-phase1-decision.md)、[历史审核](rbac-phase1-review-correction.md)、[WFS、ADS 与通知](rbac-phase1-m1-m8.md) 的数据分层和字段定义。本次仅拟变更现有工具和校验，无新接口、表或数据同步。依据上轮脱敏结果设计，未重新访问生产。

|核对对象|权威依据|拒绝条件|
|---|---|---|
|账户与月锁|dim_finance_cash_accounts、std_finance_cashflow_lines、既有 month_guard|账户集合变化、业务月不一致或锁月不符|
|经办身份|流水 line_uid → 有效 occurrence 和首末导入批次并集 → landing_finance_cashflow_imports 原上传标识、可信导入审计与 IAM 稳定身份|缺链、多义、账号复用、只凭字符串推断。11 笔尚未证实，禁止直接转为有效身份|
|审核和保护|manual_finance_cash_line_state、evt_finance_cash_line_reviews 加逐笔受控原始摘要|事件不完整、受保护原清单缺失或差异|
|授权|IAM 实际成员、角色、个人允许及拒绝、权限注册与有效范围。以 phase1_snapshot 及运行时解析交叉核对|仅有角色名称、漏计停用成员、角色并集与用户有效值不同且未解释|
|店铺与来源|WFS 和 ADS 既有店铺、来源登记及发票映射。业务记录只辅助确定候选范围|无唯一映射、以同步开关代替授权、来源与店铺任意组合|
|通知|现行规则、渠道绑定、本地身份、原页面权限及出站状态|无法验证接收人或内容权限|

受控清单只能约束目标，不能替代原始事实。禁止将原始标识、流水、用户、密钥或审批材料入库到 Git。若需新建身份映射存储、修改导入事实或新 API，先另补数据源决策与 PRP，当前批次保持阻断。

## G1、G5 负责人确认后的补充

原始文件以 raw_finance_cashflow_files、landing_finance_cashflow_imports 及原上传人的 IAM 记录为准。经办认定以负责人指定的 admin、补录前归档的文件摘要与 11 个稳定键、单一补录批次及双人批准的纠正审计为准。禁止从上传标识推测用户。认定与补偿使用原批次 iam_audit_events，无新表。财务八店以 app_role_data_scopes 单独的 finance_store 类型保存。用户拒绝优先，既有指定店铺只可缩小范围。通用 store、来源、PMC 及 WooCommerce 继续使用现有解析。角色与用户范围查询仅增加只读类别。

## 简化范围

沿用有效会话关联 app_users.is_super_admin 的身份判定。角色名、用户名、客户端参数和账号范围不构成超级管理员证明。历史账本仅供只读比对。补权无纠正前置，不从旧流水推断经办人。保留数据与审批日志。
