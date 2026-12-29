import type { ApiProfitRow } from "./settlementProfitApi";

export type Currency = "USD" | "CNY";
export function convert(amount: number | null, row: ApiProfitRow, cur: Currency, from: Currency = "USD") {
  if (amount == null || cur === from) return amount;
  const rate = Number(row.display_fx_rate);
  if (row.income_status !== "current" || !(rate > 0)) return null;
  return cur === "CNY" ? amount * rate : amount / rate;
}
