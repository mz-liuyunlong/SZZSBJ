/**
 * Calendar helpers for the LA business-date contract.
 *
 * The backend requires one complete period per request:
 * - day: start == end
 * - week: Saturday through Friday
 * - month: first through last day of a natural month
 * The previous period is derived by the backend; the UI only computes the
 * requested complete window from the selected anchor date.
 */
import dayjs from "dayjs";
import type { PerformanceReportPeriod } from "@/pages/sales/performance-report/performanceReportTypes";

export const LA_TIME_ZONE = "America/Los_Angeles";

export interface PerformanceReportRange {
  startDate: string;
  endDate: string;
}

export const periodLabel = (period: PerformanceReportPeriod): string => (
  period === "day" ? "日报" : period === "week" ? "周报" : "月报"
);

/** Returns today's calendar date in America/Los_Angeles as YYYY-MM-DD. */
export function todayInLosAngeles(now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: LA_TIME_ZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const pick = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)?.value ?? "";
  return `${pick("year")}-${pick("month")}-${pick("day")}`;
}

/** Saturday-through-Friday window containing the given calendar date. */
export function weekRangeForDate(dateYmd: string): PerformanceReportRange {
  const anchor = dayjs(dateYmd);
  const daysSinceSaturday = (anchor.day() + 1) % 7;
  const start = anchor.subtract(daysSinceSaturday, "day");
  return {
    startDate: start.format("YYYY-MM-DD"),
    endDate: start.add(6, "day").format("YYYY-MM-DD"),
  };
}

/** First-through-last day of the natural month containing dateYmd. */
export function monthRangeForDate(dateYmd: string): PerformanceReportRange {
  const anchor = dayjs(dateYmd);
  return {
    startDate: anchor.startOf("month").format("YYYY-MM-DD"),
    endDate: anchor.endOf("month").format("YYYY-MM-DD"),
  };
}

export function performanceRangeForAnchor(
  period: PerformanceReportPeriod,
  anchorDate: string,
): PerformanceReportRange {
  if (period === "day") return { startDate: anchorDate, endDate: anchorDate };
  if (period === "week") return weekRangeForDate(anchorDate);
  return monthRangeForDate(anchorDate);
}

/**
 * Default anchor selects the most recent complete period:
 * - day: yesterday in LA
 * - week: Friday that closed the latest complete Saturday-Friday week
 * - month: first day of the previous natural month
 */
export function defaultAnchorDate(
  period: PerformanceReportPeriod,
  todayLa: string = todayInLosAngeles(),
): string {
  if (period === "day") {
    return dayjs(todayLa).subtract(1, "day").format("YYYY-MM-DD");
  }
  if (period === "week") {
    const today = dayjs(todayLa);
    const friday = 5;
    const diff = (today.day() - friday + 7) % 7;
    const daysBack = diff === 0 ? 7 : diff;
    return today.subtract(daysBack, "day").format("YYYY-MM-DD");
  }
  return dayjs(todayLa).subtract(1, "month").startOf("month").format("YYYY-MM-DD");
}

export function describePerformanceRange(
  period: PerformanceReportPeriod,
  range: PerformanceReportRange,
): string {
  if (period === "day") return `${range.startDate}（单日）`;
  if (period === "week") return `${range.startDate} ~ ${range.endDate}（周六至周五）`;
  return `${range.startDate} ~ ${range.endDate}（自然月）`;
}
