// 排序和合计共用页面列到金额字段的映射，双币快照列直接读对应币种。
import { convert, type Currency } from "./profitCurrency";
import { isGap, type ApiProfitRow } from "./settlementProfitApi";

export const amounts = {
  sales: "sales_usd", revenue: "sales_revenue_usd", income: "other_income_usd", refund: "refund_usd",
  promotion: "promotion_usd", subsidy: "platform_subsidy_usd", commission: "commission_usd",
  wfs_fee: "wfs_fulfillment_fee_usd", return_fee: "return_fee_usd", tax: "tax_withheld_usd", mcf: "mcf_fee_usd",
  storage: "storage_fee_usd", transfer: "transfer_fee_usd", review: "review_accelerator_usd",
  other_wfs: "other_wfs_service_usd", disposal: "disposal_loss_usd", sem: "sem_usd", platform: "other_platform_fees_usd",
} as const satisfies Record<string, keyof ApiProfitRow>;
export const adFields = ["ad_sp_usd", "ad_sb_usd", "ad_sv_usd"] as const;
export const nativeFields = (cur: Currency) => cur === "USD" ? {
  cost_usd: "cost_total_usd", company: "company_cost_usd", net: "net_profit_usd", profit_usd: "settlement_profit_usd",
} as const : {
  cost_usd: "cost_total_cny", company: "company_cost_cny", net: "net_profit_cny", profit_usd: "settlement_profit_cny",
} as const;
export type ProfitSort = { key: string; order: "ascend" | "descend" } | null;
const collator = new Intl.Collator("zh-CN", { numeric: true });
const number = (v: unknown) => v == null || v === "" || !Number.isFinite(Number(v)) ? null : Number(v);

export function sortProducts(rows: ApiProfitRow[], sort: ProfitSort, cur: Currency) {
  if (!sort) return rows;
  const { key, order } = sort;
  const native = nativeFields(cur);
  const value = (r: ApiProfitRow) => {
    if (key === "store") return r.store_name ?? r.store_id;
    if (key === "item") return r.item_id ?? r.msku;
    if (key === "sku") return r.sku;
    if (key === "quantity") return number(r.quantity);
    if (key === "margin" || key === "net_margin") return r.sales_revenue_usd == null ? null : number(key === "margin" ? r.profit_margin : r.net_profit_margin);
    if (key in native) return number(r[native[key as keyof typeof native]]);
    if (key === "offsite") {
      const known = adFields.flatMap(k => isGap(r, k) || number(r[k]) == null ? [] : [Math.round(Number(r[k]) * 10000)]);
      return known.length ? convert(known.reduce((a, b) => a + b, 0) / 10000, r, cur) : null;
    }
    const field = amounts[key as keyof typeof amounts];
    return !field || isGap(r, field) || (key === "subsidy" && !r.fee_parts) ? null : convert(number(r[field]), r, cur);
  };
  return rows.map(row => ({ row, v: value(row) })).sort(({ v: a }, { v: b }) => {
    if (a == null || b == null) return Number(a == null) - Number(b == null);
    const delta = typeof a === "number" && typeof b === "number" ? a - b : collator.compare(String(a), String(b));
    return order === "ascend" ? delta : -delta;
  }).map(x => x.row);
}
