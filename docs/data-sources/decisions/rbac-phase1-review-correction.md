# 日记账历史初审纠正 · 数据源决策

2026-12-24 · 基线 48d23754 · [需求](../../../PRPs/rbac-phase1-review-correction-initial.md) · [既有 IAM 决策](iam-rbac-phase1-decision.md)

**READY_FOR_PRP。** 负责人已选方案 B，限定原 75 笔，380 笔已终审不动。本文确定设计数据来源，不批准开发或执行。本轮无线上访问。

|对象|权威来源|使用边界|
|---|---|---|
|流水、有效性、账户与月份|std_finance_cashflow_lines、dim_finance_cash_accounts|只读。稳定键 line_uid，按 account_key 与 business_date 分组，不按店铺映射|
|上传人|std_finance_cashflow_line_occurrences、landing_finance_cashflow_imports、流水首末批次|只读。沿用 check_review 取有效出现批次及首末批次并集，保留全部上传人|
|经办与审核证据|evt_finance_cash_line_reviews|读全量事件，按现有有效审核轮次判定。仅给目标流水追加工具专用纠正或经批准的补偿事件。不得修改旧行|
|当前审核状态|manual_finance_cash_line_state|仅目标记录按版本更新审核字段，其他列逐项相等。无状态行则阻断，不补造|
|权限与核验|现有 IAM 有效会话、权限、角色、个人范围与拒绝|只读，沿用一期实际解析逻辑。不得改变用户、角色或授权|
|批次审计|iam_audit_events 及受控发布凭据|专用事件类型及批次命名空间，仅追加脱敏摘要，完整逐笔证据留在财务域。先验证现有审计访问边界及容量，不满足则暂停补充评审|

现有表、字段及 JSONB 承载内部事件，业务 API 的通用事件提交禁止这类事件。遵循[数据库分层](../database-layering-standard.md)和[字段标准](../field-standardization-standard.md)。不读取旧系统，不将生产清单、用户标识、账号明细或完整凭据放入仓库。实际执行前需在另行授权的只读窗口获取精确清单并归档批准证据，不能用汇总数字推导流水 ID。
