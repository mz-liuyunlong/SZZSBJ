# 结算利润补充佣金和税费来源决策

> 只读展示修订。负责人已明确仅新增展示字段。以下早期方案涉及重算、写展示快照、转移待分配金额或变动利润的部分均已取消。当前实现以结算利润接口文档及最新交接为准。

NEED_OWNER_DECISION。仅界定来源，未批准增加入账金额。已比对分层、字段标准、取值表 Sheet2 第 22–37 行、transaction_types.categorize、store_month.bill_types.destination 与当前分类快照。

- 原账单有效美元行以店铺、账期、订单、行号、GTIN 及稳定账单行标识匹配对应商品。已入账商品佣金和三种税费仍用原链路。先判断原有归类、人工分配和退款归属，禁止根据金额相同判重。
- Sale / Commission on Shipping、Adjustment / Commission adjustment (Walmart)、Adjustment / Commission Correction 是待接三种佣金。Refund / Commission on Shipping 只进退款。
- Sale 和 Refund 的 Shipping tax、Shipping tax withheld、Other tax (Fees) withheld 以及交易类型为空的 Other tax (Fees) 尚未进入现有订单税费。买家支付与平台扣税分别汇总，按原符号相加。
- 建议仅转入已证明属于未分配收支且唯一匹配的行，移出等额的店铺待指定金额。无订单、匹配冲突或已有人工指定则维持原归属，保留待核提示。未确认前不修改任何历史快照、订单审核和现有利润。
- 需负责人确认上述迁移范围、无订单时的处理及生效账单月。
