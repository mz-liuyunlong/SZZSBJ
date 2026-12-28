/**
 * Contract types for GET /api/sales/performance-report.
 *
 * Source: ALERT-03A backend contract (docs/delivery/alert-03a-api.md and
 * app/modules/alert_scripts/report_schemas.py). Amounts and percentages are
 * Decimal strings; keep them as strings until formatting so display does not
 * lose backend precision. Dates are America/Los_Angeles business dates.
 */
export type PerformanceReportPeriod = "day" | "week" | "month";

export interface PerformanceReportTotals {
  rows: number;
  sales: string | null;
  order_profit: string | null;
  margin_pct: string | null;
  ads: string | null;
  sem: string | null;
  ads_including_sem: string | null;
  missing: Record<string, number>;
  warnings: string[];
}

export interface PerformanceReportChangePct {
  sales: string | null;
  order_profit: string | null;
  ads_including_sem: string | null;
}

export interface PerformanceReportRankRow {
  rank: number;
  key: string | null;
  totals: PerformanceReportTotals;
}

export interface PerformanceReportTrendPoint {
  date_la: string;
  totals: PerformanceReportTotals;
}

export interface PerformanceReportCurrency {
  /** ALERT-03A currently returns only "USD"; kept as string for display helpers. */
  currency_code: string | null;
  current: PerformanceReportTotals | null;
  previous: PerformanceReportTotals | null;
  change_pct: PerformanceReportChangePct;
  trend: PerformanceReportTrendPoint[];
  stores: PerformanceReportRankRow[];
  owners: PerformanceReportRankRow[];
}

export interface PerformanceReportStoreOption {
  store_id: string;
  store_name: string | null;
}

export interface PerformanceReportOptions {
  stores: PerformanceReportStoreOption[];
  owners: string[];
}

export interface PerformanceReportData {
  period: PerformanceReportPeriod;
  start_date_la: string;
  end_date_la: string;
  previous_start_date_la: string;
  previous_end_date_la: string;
  can_view_all: boolean;
  can_view_profit: boolean;
  can_view_margin: boolean;
  options: PerformanceReportOptions;
  /**
   * Report-level currency anomaly warnings (e.g. non-USD rows excluded from
   * USD-only totals). Must be shown even when currencies is empty.
   */
  warnings: string[];
  currencies: PerformanceReportCurrency[];
}

export interface PerformanceReportQuery {
  period: PerformanceReportPeriod;
  startDateLa: string;
  endDateLa: string;
  storeId?: string;
  ownerRef?: string;
}

export const PERFORMANCE_REPORT_PERIODS: { label: string; value: PerformanceReportPeriod }[] = [
  { label: "日报", value: "day" },
  { label: "周报", value: "week" },
  { label: "月报", value: "month" },
];
