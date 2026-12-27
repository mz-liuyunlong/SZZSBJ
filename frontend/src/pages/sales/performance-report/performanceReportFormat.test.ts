import { describe, expect, it } from "vitest";
import {
  EMPTY_VALUE,
  currencyDisplayName,
  currencyKeyOf,
  formatCount,
  formatDecimalFixed2,
  formatMoneyFixed2,
  formatPercentFixed2,
  missingComparisonRows,
  missingCountItems,
  missingSummaryText,
  preferredCurrency,
  warningList,
} from "@/pages/sales/performance-report/performanceReportFormat";
import type {
  PerformanceReportCurrency,
  PerformanceReportTotals,
} from "@/pages/sales/performance-report/performanceReportTypes";

const totals = (patch: Partial<PerformanceReportTotals> = {}): PerformanceReportTotals => ({
  rows: 4,
  sales: "10.00",
  order_profit: "2.00",
  margin_pct: "20.00",
  ads: "1.00",
  sem: "0.50",
  ads_including_sem: "1.50",
  missing: {},
  warnings: [],
  ...patch,
});

const currency = (code: string | null): PerformanceReportCurrency => ({
  currency_code: code,
  current: totals(),
  previous: null,
  change_pct: { sales: null, order_profit: null, ads_including_sem: null },
  trend: [],
  stores: [],
  owners: [],
});

describe("formatDecimalFixed2", () => {
  it("formats decimal strings to two decimals with grouping and half-up rounding", () => {
    expect(formatDecimalFixed2("1234.5")).toBe("1,234.50");
    expect(formatDecimalFixed2("0.005")).toBe("0.01");
    expect(formatDecimalFixed2("0.004")).toBe("0.00");
    expect(formatDecimalFixed2("999.995")).toBe("1,000.00");
    expect(formatDecimalFixed2("-4.999993750007812490234387207")).toBe("-5.00");
    expect(formatDecimalFixed2("-0.004")).toBe("0.00");
    expect(formatDecimalFixed2("12")).toBe("12.00");
  });

  it("keeps precision beyond IEEE-754 safe integer range", () => {
    expect(formatDecimalFixed2("12345678901234567890.125"))
      .toBe("12,345,678,901,234,567,890.13");
  });

  it("returns a dash for null or invalid values instead of zero", () => {
    expect(formatDecimalFixed2(null)).toBe(EMPTY_VALUE);
    expect(formatDecimalFixed2(undefined)).toBe(EMPTY_VALUE);
    expect(formatDecimalFixed2("")).toBe(EMPTY_VALUE);
    expect(formatDecimalFixed2("not-a-number")).toBe(EMPTY_VALUE);
  });
});

describe("money, percent and count formatting", () => {
  it("formats money with the currency symbol or code", () => {
    expect(formatMoneyFixed2("1234.5", "USD")).toBe("$1,234.50");
    expect(formatMoneyFixed2("-1234.5", "CNY")).toBe("-¥1,234.50");
    expect(formatMoneyFixed2("10", "EUR")).toBe("EUR 10.00");
    expect(formatMoneyFixed2("10", null)).toBe("10.00");
    expect(formatMoneyFixed2(null, "USD")).toBe(EMPTY_VALUE);
  });

  it("formats percentages with two decimals and optional change sign", () => {
    expect(formatPercentFixed2("12.3456")).toBe("12.35%");
    expect(formatPercentFixed2("12.3456", { signed: true })).toBe("+12.35%");
    expect(formatPercentFixed2("-3.2", { signed: true })).toBe("-3.20%");
    expect(formatPercentFixed2("-100", { signed: true })).toBe("-100.00%");
    expect(formatPercentFixed2("0.000", { signed: true })).toBe("0.00%");
    expect(formatPercentFixed2("0.004", { signed: true })).toBe("0.00%");
    expect(formatPercentFixed2(null)).toBe(EMPTY_VALUE);
  });

  it("keeps integer counts as integers", () => {
    expect(formatCount(1234)).toBe("1,234");
    expect(formatCount(0)).toBe("0");
    expect(formatCount(null)).toBe(EMPTY_VALUE);
  });

  it("names and keys currencies including the null group", () => {
    expect(currencyDisplayName("USD")).toBe("USD");
    expect(currencyDisplayName(null)).toBe("未识别币种");
    expect(currencyKeyOf(null)).toBe("__unassigned_currency__");
    expect(currencyKeyOf("USD")).toBe("USD");
  });
});

describe("missing warnings and counts", () => {
  it("lists all missing keys in stable order including unknown keys", () => {
    const items = missingCountItems({
      currency_mismatch: 2,
      sales_amount: 1,
      gross_profit_amount: 3,
      unknown_field: 4,
      sem_ad_spend_amount: 0,
    });
    expect(items.map((item) => item.key)).toEqual([
      "sales_amount",
      "gross_profit_amount",
      "currency_mismatch",
      "unknown_field",
    ]);
    expect(items.find((item) => item.key === "unknown_field")).toMatchObject({
      label: "unknown_field",
      known: false,
      count: 4,
    });
    expect(missingSummaryText({ gross_profit_amount: 2, incomplete_cost: 1 }))
      .toBe("利润缺失 2、成本不完整 1");
  });

  it("builds a complete current/previous comparison without dropping keys", () => {
    const rows = missingComparisonRows(
      totals({ missing: { sales_amount: 1, unknown_key: 2 } }),
      totals({ missing: { gross_profit_amount: 3, unknown_key: 1 } }),
    );
    expect(rows.map((row) => [row.key, row.current, row.previous])).toEqual([
      ["sales_amount", 1, 0],
      ["gross_profit_amount", 0, 3],
      ["unknown_key", 2, 1],
    ]);
  });

  it("preserves all non-empty warnings in order", () => {
    expect(warningList(totals({ warnings: ["缺少利润", " ", "未归属店铺"] })))
      .toEqual(["缺少利润", "未归属店铺"]);
    expect(warningList(null)).toEqual([]);
  });
});

describe("preferredCurrency", () => {
  it("prefers USD then CNY then other non-null currencies then the null group", () => {
    expect(preferredCurrency([currency(null), currency("JPY"), currency("USD")])?.currency_code)
      .toBe("USD");
    expect(preferredCurrency([currency(null), currency("JPY"), currency("CNY")])?.currency_code)
      .toBe("CNY");
    expect(preferredCurrency([currency(null), currency("JPY")])?.currency_code).toBe("JPY");
    expect(preferredCurrency([currency(null)])?.currency_code).toBeNull();
    expect(preferredCurrency([])).toBeNull();
  });
});
