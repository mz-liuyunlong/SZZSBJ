# 日记账手工编辑数据源决策

READY_FOR_PRP，仅供方案审批。沿用 finance-cashflow-statement-import-decision.md 和 journal-review-permissions.md。已检查分层与字段标准。以下均为 NEW_SYSTEM_OWNED，无旧库、平台或同步依赖。

- manual_lines.py 生成的虚拟文件、流水关联及 manual_create 事件共同确认来源。银行账户也可手录，不能以账户类型、编号前缀或客户端标记判定。缺证、作废、混合来源拒绝。
- std_finance_cashflow_lines 提供原币、账户和业务日，manual_finance_cash_line_state 提供有效覆盖值、审核和版本。读取时汇总余额，保留原始凭据。编辑事务追加 evt_finance_cash_line_reviews，含前后值、原因、操作者、请求号与版本。更正通过追加记录追溯。
- Principal、cash_account 及账户月锁沿用现有服务。FinanceCashCategory 只读校验，不变更类别。风险为跨月、并发审核和派生金额失效，按 PRP 拦截并测试。
