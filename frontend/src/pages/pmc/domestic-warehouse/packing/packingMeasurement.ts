import { formatNumber } from "@/shared/formatters/number";

export function formatMeasurement(value: number | string | null | undefined) {
  return formatNumber(value, { minimumFractionDigits: 2, maximumFractionDigits: 2, useGrouping: false, emptyText: "—" });
}
