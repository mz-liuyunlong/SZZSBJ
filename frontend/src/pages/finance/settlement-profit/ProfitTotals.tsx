// 合计取筛选范围的接口结果。缺数、混合汇率和不可合并的分类不能按零展示。
import type { ReactNode } from "react";
import { ProfitTip } from "./ProfitTip";
import { ProfitReason } from "./ProfitReason";
import { FinMoney } from "../FinanceBoardFrame";
import type { Currency } from "./profitCurrency";
import { adFields, amounts, nativeFields } from "./profitSort";
import { isGap, type ApiSummary } from "./settlementProfitApi";

export default function profitTotals(data: ApiSummary, cur: Currency) {
  const { totals, bill_fx_rate, bill_fx_status, items } = data;
  if (!totals || data.period_pending?.length || !data.total) return undefined;
  const rate = bill_fx_status === "final" && Number(bill_fx_rate) > 0 ? Number(bill_fx_rate) : null;
  const money = (value: string | number, native = false) => {
    if (native || cur === "USD") return <FinMoney value={Number(value)} cur={cur} />;
    if (bill_fx_status === "mixed") return <ProfitReason kind="mixed" />;
    if (bill_fx_status === "legacy" || data.income_legacy_rows) return <ProfitReason kind="legacy" />;
    return rate ? <FinMoney value={Number(value) * rate} cur={cur} /> : <ProfitReason kind="fx" />;
  };
  const partial = (content: ReactNode, note: string) => <ProfitTip title="部分合计" note={note}><span>{content} *</span></ProfitTip>;
  const margin = (key: string) => {
    if (totals.sales_revenue_usd == null) return <ProfitReason kind="margin" />;
    if (Number(totals.sales_revenue_usd) === 0) return "—";
    return totals[key] == null || items.some(r => r.settlement_profit_usd == null) ? <ProfitReason kind="gap" /> : (Number(totals[key]) * 100).toFixed(2) + "%";
  };
  const count = (keys: (string | null)[]) => new Set(keys.filter(Boolean)).size.toLocaleString("zh-CN");
  const result: Record<string, ReactNode> = {
    store: <strong className="sp-total-label">合计（共 {data.total.toLocaleString("zh-CN")} 行）</strong>,
    item: `${count(items.map(r => r.item_id))} 个 ItemID`, sku: `${count(items.map(r => r.sku))} 个 SKU`,
    quantity: totals.quantity == null ? "—" : Number(totals.quantity).toLocaleString("zh-CN"),
    margin: margin("profit_margin"), net_margin: margin("net_profit_margin"),
  };
  for (const [key, field] of Object.entries(amounts)) {
    const value = totals[field];
    if (key === "sem" && items.some(r => isGap(r, field))) result[key] = <ProfitReason kind="gap" />;
    else if (value == null) result[key] = <ProfitReason kind={key === "revenue" || key === "income" ? "income" : key === "subsidy" ? "subsidy" : "detail"} />;
    else if (key === "platform" && (data.platform_fee_issues?.length || items.some(r => r[field] == null))) result[key] = partial(money(value), "只统计已匹配的费用，未确认项目不计入。");
    else result[key] = money(value);
  }
  const adGap = adFields.some(field => totals[field] == null || items.some(r => isGap(r, field) || r[field] == null));
  result.offsite = adGap ? <ProfitReason kind="gap" /> : money(adFields.reduce((sum, k) => sum + Math.round(Number(totals[k]) * 10000), 0) / 10000);
  for (const [key, field] of Object.entries(nativeFields(cur))) {
    const value = totals[field];
    const missing = items.filter(r => r[field] == null).length;
    if (value == null || missing === items.length) result[key] = <ProfitReason kind="missing" />;
    else if (key === "cost_usd" && Number(totals.cost_incomplete_lines) > 0) result[key] = partial(money(value, true), "部分订单缺少成本，合计仅包含已入账金额。");
    else if (missing) result[key] = partial(money(value, true), `${missing} 行缺少该币种金额，合计仅包含已知数。`);
    else result[key] = money(value, true);
  }
  return result;
}
