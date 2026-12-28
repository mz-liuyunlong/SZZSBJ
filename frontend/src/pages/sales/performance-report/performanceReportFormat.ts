/**
 * Display formatting for the performance report.
 *
 * The backend returns Decimal strings (amounts and percentages already scaled
 * by 100). Formatting below is string-based so two-decimal display never goes
 * through IEEE-754 Number conversion and never drops card history precision.
 * Integer counts (rows, missing counts) are rendered with the shared integer
 * formatter and are never forced to decimals.
 */
import { formatInteger } from "@/shared/formatters/number";
import type {
  PerformanceReportCurrency,
  PerformanceReportTotals,
} from "@/pages/sales/performance-report/performanceReportTypes";

export const EMPTY_VALUE = "—";

const DECIMAL_PATTERN = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/;

const incrementDigits = (digits: string): string => {
  const output = digits.split("");
  let carry = 1;
  for (let index = output.length - 1; index >= 0 && carry > 0; index -= 1) {
    const next = output[index].charCodeAt(0) - 48 + carry;
    output[index] = String(next % 10);
    carry = Math.floor(next / 10);
  }
  if (carry > 0) output.unshift(String(carry));
  return output.join("");
};

/**
 * Formats a Decimal string to exactly two fraction digits using half-up
 * rounding on the absolute value while preserving the original string input.
 */
export function formatDecimalFixed2(value: string | null | undefined): string {
  if (value == null) return EMPTY_VALUE;
  const text = String(value).trim();
  if (!DECIMAL_PATTERN.test(text)) return EMPTY_VALUE;

  let unsigned = text;
  let negative = false;
  if (unsigned.startsWith("-")) {
    negative = true;
    unsigned = unsigned.slice(1);
  } else if (unsigned.startsWith("+")) {
    unsigned = unsigned.slice(1);
  }

  const [rawInteger = "0", rawFraction = ""] = unsigned.split(".");
  const integerPart = (rawInteger || "0").replace(/^0+(?=\d)/, "");
  const fraction = rawFraction;
  let scaledDigits = `${integerPart}${(fraction + "00").slice(0, 2)}`;

  if (fraction.length > 2 && fraction[2] >= "5") {
    scaledDigits = incrementDigits(scaledDigits);
  }

  const allZero = /^0+$/.test(scaledDigits);
  const padded = scaledDigits.padStart(3, "0");
  const integerOut = padded.slice(0, -2).replace(/^0+(?=\d)/, "") || "0";
  const fractionOut = padded.slice(-2);
  const grouped = integerOut.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const sign = negative && !allZero ? "-" : "";
  return `${sign}${grouped}.${fractionOut}`;
}

export function formatPercentFixed2(
  value: string | null | undefined,
  options: { signed?: boolean } = {},
): string {
  const formatted = formatDecimalFixed2(value);
  if (formatted === EMPTY_VALUE) return EMPTY_VALUE;
  if (options.signed && formatted !== "0.00" && !formatted.startsWith("-")) {
    return `+${formatted}%`;
  }
  return `${formatted}%`;
}

const CURRENCY_SYMBOLS: Readonly<Record<string, string>> = {
  USD: "$",
  CNY: "¥",
  JPY: "¥",
};

export function currencyDisplayName(currencyCode: string | null | undefined): string {
  const trimmed = currencyCode?.trim();
  return trimmed ? trimmed : "未识别币种";
}

export function currencyKeyOf(currencyCode: string | null | undefined): string {
  return currencyCode == null ? "__unassigned_currency__" : currencyCode;
}

export function formatMoneyFixed2(
  value: string | null | undefined,
  currencyCode: string | null | undefined,
): string {
  const formatted = formatDecimalFixed2(value);
  if (formatted === EMPTY_VALUE) return EMPTY_VALUE;

  const code = currencyCode?.trim();
  const symbol = code ? CURRENCY_SYMBOLS[code] : undefined;
  if (symbol) {
    return formatted.startsWith("-")
      ? `-${symbol}${formatted.slice(1)}`
      : `${symbol}${formatted}`;
  }
  if (code) return `${code} ${formatted}`;
  return formatted;
}

export function formatCount(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return EMPTY_VALUE;
  return formatInteger(value, { emptyText: EMPTY_VALUE });
}

/** Prefer a familiar settlement currency, then any non-null, then null group. */
export function preferredCurrency(
  currencies: readonly PerformanceReportCurrency[],
): PerformanceReportCurrency | null {
  if (currencies.length === 0) return null;
  const byCode = (code: string) => currencies.find((item) => item.currency_code === code);
  return byCode("USD") ?? byCode("CNY") ?? currencies.find((item) => item.currency_code != null) ?? currencies[0];
}

export const KNOWN_MISSING_FIELD_ORDER = [
  "sales_amount",
  "gross_profit_amount",
  "ad_spend_amount",
  "sem_ad_spend_amount",
  "incomplete_cost",
  "currency",
  "currency_mismatch",
] as const;

export const MISSING_FIELD_LABELS: Readonly<Record<string, string>> = {
  sales_amount: "销售额缺失",
  gross_profit_amount: "利润缺失",
  ad_spend_amount: "广告费缺失",
  sem_ad_spend_amount: "SEM 广告费缺失",
  incomplete_cost: "成本不完整",
  currency: "币种缺失",
  currency_mismatch: "币种不一致",
};

export function missingFieldLabel(key: string): string {
  return MISSING_FIELD_LABELS[key] ?? key;
}

export interface MissingCountItem {
  key: string;
  label: string;
  count: number;
  known: boolean;
}

const missingKeyRank = (key: string): number => {
  const index = (KNOWN_MISSING_FIELD_ORDER as readonly string[]).indexOf(key);
  return index >= 0 ? index : KNOWN_MISSING_FIELD_ORDER.length;
};

export function missingCountItems(
  missing: Record<string, number> | null | undefined,
): MissingCountItem[] {
  return Object.entries(missing ?? {})
    .map(([key, count]) => ({
      key,
      label: missingFieldLabel(key),
      count: Number.isFinite(Number(count)) ? Number(count) : 0,
      known: key in MISSING_FIELD_LABELS,
    }))
    .filter((item) => item.count > 0)
    .sort((left, right) => (
      missingKeyRank(left.key) - missingKeyRank(right.key)
      || left.key.localeCompare(right.key)
    ));
}

export interface MissingComparisonRow {
  key: string;
  label: string;
  known: boolean;
  current: number;
  previous: number;
}

export function missingComparisonRows(
  current: PerformanceReportTotals | null | undefined,
  previous: PerformanceReportTotals | null | undefined,
): MissingComparisonRow[] {
  const currentMap = new Map(missingCountItems(current?.missing).map((item) => [item.key, item.count]));
  const previousMap = new Map(missingCountItems(previous?.missing).map((item) => [item.key, item.count]));
  const keys = new Set([...currentMap.keys(), ...previousMap.keys()]);
  return Array.from(keys)
    .map((key) => ({
      key,
      label: missingFieldLabel(key),
      known: key in MISSING_FIELD_LABELS,
      current: currentMap.get(key) ?? 0,
      previous: previousMap.get(key) ?? 0,
    }))
    .sort((left, right) => (
      missingKeyRank(left.key) - missingKeyRank(right.key)
      || left.key.localeCompare(right.key)
    ));
}

export function normalizeWarningList(warnings: unknown): string[] {
  if (!Array.isArray(warnings)) return [];
  return warnings
    .filter((warning): warning is string => typeof warning === "string")
    .map((warning) => warning.trim())
    .filter(Boolean);
}

export function warningList(totals: PerformanceReportTotals | null | undefined): string[] {
  return normalizeWarningList(totals?.warnings);
}

export function missingSummaryText(missing: Record<string, number> | null | undefined): string {
  return missingCountItems(missing)
    .map((item) => `${item.label} ${formatCount(item.count)}`)
    .join("、");
}
