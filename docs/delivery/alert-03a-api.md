# ALERT-03A 运营业绩报表只读契约

GET /api/sales/performance-report，沿用登录认证。必传 period=day|week|month、start_date_la、end_date_la（YYYY-MM-DD，America/Los_Angeles 闭区间，同日、完整周六至周五、完整自然月）。上一期自动取前一天、前一周、前一自然月。可选 store_id（1–128 字符）、owner_ref（1–255 字符，仅全部权限可传），均为单值精确匹配，未选省略，拒绝重复键、未知键、首尾空白。仅复用订单利润已有 USD，调用方不传币种，任何币种参数均返回 422。无账号或身份覆盖参数。

必须同时有 page:sales:performance-report:view 和 page:sales:order-profit:view。action:sales:performance-report:view-all 独立控制查看全部运营业绩，仍受账号和店铺交集限制。本人模式不传 owner_ref。field:sales:order-profit:gross-profit 控制利润、广告及有关缺项和提示，利润率还需 field:sales:order-profit:profit-margin。系统超级管理员沿用旁路。

成功空集示例

```json
{"success":true,"data":{"period":"week","start_date_la":"2026-12-12","end_date_la":"2026-12-18","previous_start_date_la":"2026-12-05","previous_end_date_la":"2026-12-11","can_view_all":false,"can_view_profit":false,"can_view_margin":false,"options":{"stores":[],"owners":[]},"warnings":[],"currencies":[]},"error":null,"meta":null,"request_id":"example"}
```

options.stores 为 {store_id:string,store_name:string|null}[]，owners 为 string[]。取两期授权且有可见 USD 指标的行筛选前并集，排除空键，本人模式 owners 固定 []。data.warnings 为 string[]，按当期和上期提示筛选范围内有异常币种的可见行数，空集也需展示。currencies 为 [] 或仅一项 USD，每项如下（Totals 结构见下）。

```ts
type Totals = {
  rows: number
  sales: string|null
  order_profit: string|null
  margin_pct: string|null
  ads: string|null
  sem: string|null
  ads_including_sem: string|null
  missing: Record<string,number>
  warnings: string[]
}
type Currency = {
  currency_code: "USD"
  current: Totals|null
  previous: Totals|null
  change_pct: {sales:string|null,order_profit:string|null,ads_including_sem:string|null}
  trend: {date_la:string,totals:Totals}[]
  stores: {rank:number,key:string|null,totals:Totals}[]
  owners: {rank:number,key:string|null,totals:Totals}[]
}
```

金额和百分数均 Decimal 字符串，百分数已乘 100，展示两位。环比为差额除以上期绝对值乘 100，上期为零、任一期无值或隐藏时 null。趋势仅当期有行日升序。排名仅当期按销售降序，平手按键升序，序号从 1 起，key 分别为店铺 ID、负责人标签，null 为未归属。本人排名仅含本人授权行。无行期为 null，缺币种时金额及比率为 null。无利润权限相关值 null，相关 missing 键和提示省略。missing 可含 sales_amount、currency、gross_profit_amount、ad_spend_amount、sem_ad_spend_amount、incomplete_cost、currency_mismatch。已知同币缺利润按页面贡献零，不能视为数据完整。warnings 为可直接展示的中文提示，含缺利润、成本不完整、未归属等。广告含 SEM 合计不重复扣减。

## 美元可比性

汇总、趋势、店铺及负责人排名都按指标所属币种统计。仅计入 USD，其他币种和未知单位的金额不做换汇，不计入缺项，无适用美元指标时对应金额为 null。整行无可见 USD 时仅计入 data.warnings，不进入排名、趋势及选项。混币行在汇总中另保留 currency_mismatch 提示。销售为 null 的组排在有销售金额的组之后。同一组有多行时仅汇总本币适用金额，利润率要求组内每行销售与利润均属本币且销售无缺项。

同币利润缺失仍按订单利润页面贡献零并提示，全部缺失时即使汇总显示零，也没有可比值。环比逐指标判断，任一期没有该币种的实际金额时返回 null，含 SEM 广告至少有一项本币输入才有可比值。真实零保留，上期非零正值降到零为 −100%，上期零为 null。

401 UNAUTHORIZED，403 FORBIDDEN 缺页面，403 DATA_SCOPE_DENIED 范围不足、本人映射不可用或传负责人，422 VALIDATION_ERROR 参数无效，500 INTERNAL_ERROR。无匹配行返回空数组。错误示例

```json
{"success":false,"data":null,"error":{"code":"DATA_SCOPE_DENIED","message":"数据范围不允许","details":{}},"meta":null,"request_id":"example"}
```
