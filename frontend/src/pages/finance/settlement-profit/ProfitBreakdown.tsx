import { Typography } from "antd";
import { ProfitTip } from "./ProfitTip";
import type { ReactNode } from "react";
import { FinMoney } from "../FinanceBoardFrame";
import { isGap, type ApiProfitRow } from "./settlementProfitApi";

import { convert, type Currency } from "./profitCurrency";

type Part = [string, number | null];
function Breakdown({ entries, title, cur, children, incomplete }: {
  entries: Part[]; title: string; cur: "USD" | "CNY"; children: ReactNode; incomplete: boolean;
}) {
  const total = entries.reduce((sum, [, amount]) => sum + Math.abs(amount ?? 0), 0);
  return <ProfitTip title={title} note={incomplete ? "数据不全，暂不计算占比" : undefined} detail={
    entries.map(([label, amount]) => <div key={label}>
      <span>{label}</span><span>{amount == null ? "暂无金额" : <FinMoney value={amount} cur={cur} />}</span>
      <span>{!incomplete && total && amount != null ? (100 * Math.abs(amount) / total).toFixed(2) + "%" : "—"}</span>
    </div>)}><span>{children}</span></ProfitTip>;
}

const value = (amount?: string | null) => amount == null || !amount.trim() || !Number.isFinite(Number(amount)) ? null : Number(amount);

export function CostDetails({ row, cur, children }: { cur: Currency; row: ApiProfitRow; children: ReactNode }) {
  const entries: Part[] = [["采购价", value(row.purchase_cny)], ["头程", value(row.head_cny)], ["尾程", value(row.last_leg_cny)]];
  const converted = entries.map<Part>(([name, amount]) => [name, convert(amount, row, cur, "CNY")]);
  if (row.cost_total_usd != null && cur === "USD" && converted.every(([, n]) => n != null)
      && Math.abs(converted.reduce((sum, [, n]) => sum + (n ?? 0), 0) - Number(row.cost_total_usd)) >= 0.005) {
    return <ProfitTip title="货本有差异" note="原美元货本与账单月换算金额不一致，请核对汇率。"><span>{children}</span></ProfitTip>;
  }
  return <Breakdown title="货本构成" entries={converted} cur={cur}
    incomplete={!!row.cost_incomplete_lines || converted.some(([, amount]) => amount == null)}>{children}</Breakdown>;
}

export function OffsiteSpend({ row, cur }: { cur: Currency; row: ApiProfitRow }) {
  const entries: Part[] = (["ad_sp_usd", "ad_sb_usd", "ad_sv_usd"] as const).map(field =>
    [field.slice(3, 5).toUpperCase(), isGap(row, field) ? null : value(row[field])]);
  const known = entries.flatMap(([, amount]) => amount == null ? [] : [amount]);
  const incomplete = known.length < entries.length;
  const converted = entries.map<Part>(([name, amount]) => [name, convert(amount, row, cur)]);
  const sum = known.reduce((cents, amount) => cents + Math.round(amount * 10000), 0) / 10000;
  return <Breakdown title="站外广告" entries={converted} cur={cur} incomplete={incomplete || converted.some(([, n]) => n == null)}>
    {!!known.length && (convert(sum, row, cur) == null ? (row.income_status === "legacy" ? "未换算" : "缺汇率") : <FinMoney value={convert(sum, row, cur)} cur={cur} />)}
    {incomplete && <Typography.Text type="secondary">{known.length ? "（部分缺数）" : "缺数据"}</Typography.Text>}
  </Breakdown>;
}

const profitNames: Record<string, string> = {
  sales_usd: "原销售额", promotion_usd: "原促销合计", refund_usd: "退款", commission_usd: "佣金",
  return_fee_usd: "退货费用", tax_withheld_usd: "代扣税", wfs_fulfillment_fee_usd: "WFS 配送费",
  mcf_fee_usd: "多渠道配送费", storage_fee_usd: "仓储费", transfer_fee_usd: "ITS调拨费",
  review_accelerator_usd: "评价加速器", other_wfs_service_usd: "其他 WFS 服务费",
  disposal_loss_usd: "弃置/移除费用", other_platform_fees_usd: "其他平台费用",
  offsite: "站外广告", sem_usd: "站内 SEM", cost: "货本",
};

export function ProfitDetails({ row, cur, net = false }: { row: ApiProfitRow; cur: Currency; net?: boolean }) {
  const cny = cur === "CNY";
  const profit = value(cny ? row.settlement_profit_cny : row.settlement_profit_usd);
  const amount = net ? value(cny ? row.net_profit_cny : row.net_profit_usd) : profit;
  if (amount == null) return <Typography.Text type="secondary">缺金额</Typography.Text>;
  const money = <FinMoney value={amount} cur={cur} />;
  const parts = row.fee_parts?.[cny ? "settlement_profit_cny" : "settlement_profit_usd"];
  if (!net && !parts) return <ProfitTip title="结算利润" note="缺少可核对的利润分项，显示原结算利润。"><span>{money}</span></ProfitTip>;
  const company = value(cny ? row.company_cost_cny : row.company_cost_usd);
  const entries: Part[] = net
    ? [["结算利润", profit], ["公司分摊费用", company == null ? null : -company]]
    : Object.entries(parts ?? {}).map(([key, n]) => [profitNames[key] ?? key, value(n)]);
  if (!entries.length) return money;
  return <Breakdown title={net ? "纯利构成" : "结算利润构成（原核算）"} entries={entries}
    cur={cur} incomplete={entries.some(([, n]) => n == null)}>{money}</Breakdown>;
}

const feeNames: Record<string, string> = {
  "Walmart Sales Rewards": "销售奖励",
  "Sale / Shipping": "买家运费",
  "Sale / Extra Discount": "额外折扣",
  "Business initiated discrete partner credit": "平台商家补贴",
  "Walmart Customer Care Refund Reversal": "客服退款冲回",
  "Walmart Return Center Refund Reversal": "退货中心退款冲回",
  "Sale / Promo Code": "促销码折扣",
  "Sale / Total Walmart Funded Savings": "沃尔玛承担的优惠",
  "Sale / Extra Savings": "额外优惠",
  "Sale / Commission on Product": "商品佣金",
  "Refund / Commission on Product": "商品佣金退款",
  "Refund / Product Price": "商品退款",
  "Refund / ExcessRefundAdjustment": "超额退款调整",
  "Walmart Return Shipping Charge": "退货运费",
  "Walmart Failed Return Delivery Processing Charge": "退货未签收处理费",
  "Customer Return Reversal": "退货退款冲回",
  "CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED": "丢失后送达退款冲回",
  "Refund / Promo Code": "促销折扣退款",
  "Refund / Extra Savings": "额外优惠退款",
  "Refund / Total Walmart Funded Savings": "平台补贴退款调整",
  InventoryRemovalOrder: "移除操作费",
  InventoryDisposalOrder: "弃置操作费",
  ReturnProcessingFee: "退货处理费",
  FoundInventory: "库存找回冲回",
  LostInventory: "库存丢失赔付",
  Refund: "WFS 费用返还",
  Charge: "WFS 其他扣费",
  DamageInWarehouse: "仓内损坏赔付",
  PrepServiceFee: "发货包装处理费",
  WFSWalmartFaultReturnRestockedFee: "平台责任退货重上架费",
};

export function FeeDetails({ parts, children, row, cur, title }: { row: ApiProfitRow; cur: Currency; title: string; parts: Record<string, string>; children: ReactNode }) {
  const entries = Object.entries(parts).map<Part>(([k, v]) => [feeNames[k] ?? k, convert(value(v), row, cur)]);
  return <Breakdown title={title} entries={entries} cur={cur}
    incomplete={entries.some(([, amount]) => amount == null)}>{children}</Breakdown>;
}
