import { periodValue } from "../order-review/orderReviewApi";
import { collapsePeriodValues, dateValue, periodPickerOptions } from "../order-review/orderReviewView";
import type { ApiBillPeriod } from "./wfsFeesApi";

export function periodRange(p: Pick<ApiBillPeriod, "period_start_date" | "period_end_date" | "storage_start_date" | "storage_end_date">) {
  if (p.storage_start_date && p.storage_end_date) return p.storage_start_date + " 至 " + p.storage_end_date;
  return p.period_start_date && p.period_end_date ? "入账 " + p.period_start_date + " 至 " + p.period_end_date : "账期范围待补充";
}

export function wfsPeriodPicker(periods: ApiBillPeriod[], stores: string[], selected: string[]) {
  const options = periods.flatMap((p) =>
    p.report_key && p.report_date && (!stores.length || stores.includes(p.store_id))
      ? [{ ...p, store_name: p.store_name || p.store_code, period_key: p.report_key, report_date: p.report_date }]
      : [],
  );
  const groups = new Map<string, typeof options>();
  const byKey = new Map<string, (typeof options)[number]>();
  for (const p of options) {
    const key = dateValue(p.report_date);
    const group = groups.get(key) ?? [];
    group.push(p);
    groups.set(key, group);
    byKey.set(periodValue(p.store_id, p.period_key), p);
  }
  const latest = options.reduce((date, p) => (p.report_date > date ? p.report_date : date), "");
  const choices = periodPickerOptions(options, stores, latest).flatMap(({ value, label }) => {
    const group = groups.get(value);
    if (!group) {
      const p = byKey.get(value)!;
      return [
        {
          value,
          label:
            "账单日 " +
            p.report_date +
            " ｜ " +
            periodRange(p) +
            " ｜ " +
            p.store_name +
            (p.report_date === latest ? "（最新）" : ""),
        },
      ];
    }
    if (group.length === 1) return [];
    const spans = new Set(group.map(periodRange));
    const range = spans.size === 1 ? periodRange(group[0]) : "各期范围见下方";
    return [{ value, label: "全选 " + label + " ｜ " + range }];
  });
  // 单期日期不展示全选行，勾选状态仍使用实际店铺和账期键。
  const chosen = collapsePeriodValues(selected, options, stores).map((value) => {
    const group = groups.get(value);
    return group?.length === 1 ? periodValue(group[0].store_id, group[0].period_key) : value;
  });
  return { options, choices, chosen };
}
