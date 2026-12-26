# ADS 账单对账 v1

GET `/api/ads/billing/reconciliation?month=2026-11&store_code=CN2501`。页面路径为广告 SEM → ADS账单 → 广告对账或差异明细。使用现有登录凭据。仅查询已入库数据，不触发重算、抓取或核销。

系统超管可核对全部已配置且映射有效的广告店铺，仍按选定店铺和账期查询。普通用户必须同时持有 `page:ads:billing:view`、`page:finance:settlement-profit:view`，来源包含 primary、对应 ads:店铺编码，并持有正式 store ID 范围。通配范围由服务端 RBAC 解析，试点来源和预览用户不参与。请求无权店铺或无交集返回 403。映射冲突或超长账期返回 409（ADS_STORE_MISMATCH、ADS_PERIOD_RANGE）。未登录 401，格式错误 422。

|参数|约束|
|---|---|
|month|必填，2000–2099 年的 YYYY-MM，按交易日选发票，按入账日选流水|
|store_code|可选，仅已授权店铺|
|method|可选 CREDIT_CARD_PANGAEA 或 SELLER_CENTER_DEDUCTION。只筛发票小计，保留完整账期，信用卡筛选下不展示余额流水|
|issue|可选，精确匹配 cycles.issues 中的中文原因或“未关联流水”，其他值空集|
|page / page_size|1–10000 和 1–100，默认 1 和 10，先按店铺编码升序、账期开始日倒序展示账期，再列未关联流水|

响应采用 success、data、error、meta、request_id。data 包含 version、currency_code、checked_at（本次核对 UTC 时间）、stores、totals、cycles、unlinked 和 total。Decimal 以 USD 十进制字符串返回，四位精度比较。total 为差异筛选后分页前的账期与独立流水条数。空集返回 200。

- totals 的 invoices、delivery、credit、tax、due、pending、failed 按交易月和所选支付方式统计，balance 与 card 只含 PAID 的净额加税。observed 为入账月有效负向扣款的绝对额，未见扣款为 null。差异筛选及分页不改变汇总。
- cycles 按正式店铺、广告主和完整账期汇总。spend 为洛杉矶业务日已发布、可归店 SP/SB/SV 消耗，difference 为消耗减完整期投放 delivery。缺失、错账、重叠时返回 null，结合 missing_days 与 issues 展示。SEM 不混入。查询最大跨度 367 天。
- invoices 保留账单、是否属于交易月 in_month、是否计入小计 included、明细收费 charges、含税应付 due、内部核对 balanced、付款状态 payment 和 candidates。payment 可取 credit、pending、failed、candidate、ambiguous、missing。跨月发票仅供参考。活动明细沿用原发票版本端点。
- 仅已付余额按同店、USD、含税应付等于净扣款、交易日前后各 31 日列候选。窗口用于检索，不能作为确认依据。额外读取窗口外相邻发票以检查双向冲突。corroborated 仅表示同一期键、日期、金额有唯一可用的平台扣款周期证据，complete 表示平台账户行完整。扣款日与广告交易日允许不同。原始支付额不与日报直接求差。正向调整、无候选扣款列在 unlinked。缺行、合并拆分和冲突需人工翻查原始流水。
- 同一条流水在冲突发票下可供多次查阅，月实扣观察值只累计一次。不将候选当成已支付凭证，无独立银行流水不确认信用卡实扣。

来源、审计和边界见[数据源决策](../data-sources/decisions/ads-billing-reconciliation-decision.md)。回退本功能代码即可，无新表或权限授予。

金额核对独立于证据覆盖。invoices[].payment_difference 是含税应付加有符号扣款再加唯一正向抵扣返还，仅账内核对通过且已付余额单双向唯一同额匹配时返回十进制零，其他情况 null。该字段与账期消耗差额 difference 分开。candidate 对应“账单关联待确认”。候选 complete 的 true、false、null 分别指平台报表分页完整、不完整、无同步记录。corroborated 单独标记平台扣款周期证据。可按“结算报表分页不全”“结算报表未获取”“缺少唯一平台行”分别过滤。金额对平不自动核销。

### 同日广告抵扣返还

- 对同店、同一 report_key 和入账日，分别读取有效 USD 扣款及 Walmart Product Advertising Credits。两端唯一、金额符号与原始周期一致且平台报表完整时，合并展示一组证据。账单抵扣须等于返还，投放加税须等于原扣款绝对值。无抵扣返还流水时沿用直接匹配。候选冲突或未确认不核销。
- candidates 与 unlinked.debit 保留有符号 amount，新增 settlement_credit（已核实返还正额）、net_debit（净扣款绝对额）、is_credit（未组合返还行）、credit_conflict（证据冲突）。缺证、重复、错期时分列未关联流水。totals.observed 仍为原扣款绝对额，totals.settlement_credit 为入账月已核实返还，observed_net 为该月净扣款，冲突或未见扣款时为 null。金额为 USD 十进制字符串，页面保留两位，比较保留原精度。
- 权限、来源范围、只读审计及审核流程不变。新字段不修改费用规则、结算利润或历史账本。

## #511 账单与对账

账单和活动明细校验 page:ads:billing:view、ads:编码及对应店铺。改发票 ID 无法读取别店。广告对账另需 page:finance:settlement-profit:view 和 primary。先核对授权，再核对店铺代码、广告主和发票来源。仅有账单权限时不显示对账页签。此授权不能发起采集或重算。
