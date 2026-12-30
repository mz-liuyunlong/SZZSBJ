# 手工流水账户更正数据源决策

READY_FOR_PRP。复用 [手工编辑决策](journal-manual-edit.md)，已核对分层和字段标准。全部为 NEW_SYSTEM_OWNED，无外部来源。

- 流水当前账户和业务日来自 std_finance_cashflow_lines。有效目标、币种来自 dim_finance_cash_accounts，服务端校验两边 cash_account 授权。绝不由客户端单独重定义账户币种。
- 核实唯一手工虚拟文件及来源，保持批次、流水号、创建事件不变。同步虚拟文件账户归属及 occurrence 排序，避免权限和余额不一致。
- 状态、版本及事件沿用 manual_finance_cash_line_state 和 evt_finance_cash_line_reviews。更改前后记录账户、币种、金额、日期和原因。审计和幂等按原有接口处理，拒绝覆盖历史记录。
