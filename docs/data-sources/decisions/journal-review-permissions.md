# 日记账在线审核数据源决策

负责人已确认按动作授权。沿用 [日记账导入决策](finance-cashflow-statement-import-decision.md)，已核对数据库分层和字段标准。仅调整现有流水事件接口的授权依据，无新字段或数据源。

- 当前会话的 Principal、角色动作与 cash_account 决定可操作范围，个人拒绝仍优先。请求体不能声明审核人。
- std_finance_cashflow_lines 提供账户与业务日期，manual_finance_cash_line_state 提供阶段、关联及版本。沿用账户月锁。evt_finance_cash_line_reviews 追加真实操作人和请求号。
- 历史导入人和经办链仅用于追溯，不再决定在线审核资格。保留原始文件、服务标识、历史审核与专用核验工具。无回填、迁移或外部调用。
