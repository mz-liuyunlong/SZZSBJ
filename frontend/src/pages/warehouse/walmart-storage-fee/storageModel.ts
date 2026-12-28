/** Official WFS_STORAGE_FEE v1: every one of the 20 source fields, in source units. */
export const STORAGE_FIELDS = [
  { key: "gtin", title: "GTIN", source: "GTIN", width: 155, kind: "text" },
  { key: "sku", title: "Walmart SKU", source: "SKU", width: 145, kind: "text" },
  {
    key: "item_id",
    title: "Item ID",
    source: "Item ID",
    width: 130,
    kind: "text",
  },
  {
    key: "item_name",
    title: "商品名称",
    source: "Item Name",
    width: 300,
    kind: "text",
  },
  {
    key: "length_in",
    title: "长度(in)",
    source: "Length (in)",
    width: 100,
    kind: "decimal",
  },
  {
    key: "width_in",
    title: "宽度(in)",
    source: "Width (in)",
    width: 100,
    kind: "decimal",
  },
  {
    key: "height_in",
    title: "高度(in)",
    source: "Height (in)",
    width: 100,
    kind: "decimal",
  },
  {
    key: "weight_lb",
    title: "重量(lb)",
    source: "Weight (lb)",
    width: 100,
    kind: "decimal",
  },
  {
    key: "standard_daily_fee",
    title: "标准日仓储费率($/件)",
    source: "Standard: daily storage fee per unit",
    width: 170,
    kind: "rate",
  },
  {
    key: "peak_daily_fee",
    title: "旺季日仓储费率($/件)",
    source: "Peak: daily storage fee per unit",
    width: 170,
    kind: "rate",
  },
  {
    key: "long_term_366_450_daily_fee",
    title: "366–450天日费率($/件)",
    source: "Long-term (366-450 days): daily storage fee per unit",
    width: 180,
    kind: "rate",
  },
  {
    key: "long_term_450_plus_daily_fee",
    title: "450天以上日费率($/件)",
    source: "Long-term (450+ days): daily storage fee per unit",
    width: 180,
    kind: "rate",
  },
  {
    key: "standard_avg_units",
    title: "标准日均库存",
    source: "Standard: average daily units available",
    width: 135,
    kind: "decimal",
  },
  {
    key: "peak_avg_units",
    title: "旺季日均库存",
    source: "Peak: average daily units available",
    width: 135,
    kind: "decimal",
  },
  {
    key: "long_term_366_450_avg_units",
    title: "366–450天日均库存",
    source: "Long-term (366-450 days): average daily units available",
    width: 160,
    kind: "decimal",
  },
  {
    key: "long_term_450_plus_avg_units",
    title: "450天以上日均库存",
    source: "Long-term (450+ days): average daily units available",
    width: 160,
    kind: "decimal",
  },
  {
    key: "days_in_period",
    title: "统计天数",
    source: "Days in report period",
    width: 100,
    kind: "decimal",
  },
  {
    key: "original_amount",
    title: "优惠前仓储费($)",
    source: "Original Amount",
    width: 155,
    kind: "money",
  },
  {
    key: "discount_savings",
    title: "优惠金额($)",
    source: "Discount Savings",
    width: 135,
    kind: "money",
  },
  {
    key: "final_storage_fee",
    title: "实际仓储费($)",
    source: "Final storage fee",
    width: 155,
    kind: "money",
  },
] as const;
export type StorageField = (typeof STORAGE_FIELDS)[number]["key"];
export type StorageRow = Record<StorageField, string> & {
  row_id: string;
  store: string;
  month: string;
  period_start: string;
  period_end: string;
};
export interface StorageSnapshot {
  rows: StorageRow[];
  reports: { store: string; month: string; rows: number }[];
  rejected: { store: string; month: string }[];
  stores: string[];
  source: "finance_storage_periods";
}
// Fixed point at 100 decimal places avoids rounding each source row or IEEE-754 loss.
const SCALE = 100;
const UNIT = 10n ** BigInt(SCALE);
export function decimalUnits(s: string): bigint {
  const m = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(s);
  if (!m || (m[3]?.length ?? 0) > SCALE)
    throw new Error("Invalid source decimal");
  return (
    (m[1] === "-" ? -1n : 1n) *
    (BigInt(m[2]) * UNIT + BigInt((m[3] ?? "").padEnd(SCALE, "0")))
  );
}
export function sumAmount(
  rows: StorageRow[],
  key: "original_amount" | "discount_savings" | "final_storage_fee",
): bigint {
  return rows.reduce(
    (total, row) => (row[key] ? total + decimalUnits(row[key]) : total),
    0n,
  );
}
export function money(units: bigint): string {
  const scale = UNIT / 100n;
  const absolute = units < 0n ? -units : units;
  const cents = (absolute + scale / 2n) / scale;
  const integer = (cents / 100n)
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${units < 0n && cents !== 0n ? "-" : ""}$${integer}.${(cents % 100n).toString().padStart(2, "0")}`;
}
export function compareValue(a: string, b: string, numeric: boolean): number {
  if (!a || !b) return a ? -1 : b ? 1 : 0;
  if (!numeric) return a.localeCompare(b);
  const aa = decimalUnits(a),
    bb = decimalUnits(b);
  return aa < bb ? -1 : aa > bb ? 1 : 0;
}
