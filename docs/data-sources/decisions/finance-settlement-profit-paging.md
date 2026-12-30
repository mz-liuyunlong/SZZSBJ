# 结算利润服务端分页数据源决策

READY_FOR_PRP。沿用 finance-settlement-profit-v3-decision.md 和现有查询，不改变聚合定义。基准 9edc822f。只读本地代码核查。

| 数据集 | 分类及证据 | 约束 |
|---|---|---|
| 月商品、账期及费用 | 复用新系统 L9 月报 SettlementProfitItemMonth、period_items_v1 和现有 L8 费用来源，store_month/service.py 的 summary、_display_page 与 fee_parts.py | 原重算任务写入，查询只读，沿用原有效性、审核、快照及缺失检查 |
| 排序、展示值、完整性和去重数 | 复用新系统 L9 结果派生，对照 profitSort.ts、profitCurrency.ts、ProfitTotals.tsx、profitChecks.ts | 在同一授权筛选集合计算，不新增持久层或权威来源 |

字段字典沿用 store_month/schemas.py 中 ProfitRow 和 summary 现有字段。新增展示投影、计数、缺失标识为待确认的响应派生字段，仅供显示。十二步映射按顺序为原快照证据、同名复用、金额 Decimal 与整数计数、空值保留、无文本清洗、沿用枚举、原单位、原币种与汇率来源及日期、原账单月和账期无时区转换、店铺与商品原键、逐项零差异校验、沿用原重算批次和查询条件追溯。不得合并同名商品。无新采集、回填或外部依赖。权限、失效与回退见对应 PRP。
