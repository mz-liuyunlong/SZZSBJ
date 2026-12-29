import type { ApiPeriod } from "../order-review/orderReviewApi";
import type { Period } from "../wfs-fees/PeriodBoard";
import type { ApiReconcileRow, ApiStoreOption } from "./settlementProfitApi";

export type Expected = { store: string; name: string; key: string; label: string };
export const keyOf = (store: string, key: string) => JSON.stringify([store, key]);

export function expectedPeriods(options: ApiStoreOption[], stores: string[], period: string): Expected[] {
  return options.filter(s => !stores.length || stores.includes(s.store_id)).flatMap(s =>
    (s.periods ?? []).filter(p => !period || p.value === period).map(p => ({
      store: s.store_id, name: s.store_name || s.store_id, key: p.period_key, label: p.label,
    })),
  );
}

export const stageNames = ["未初审", "未终审", "已审核", "自动通过", "已退回", "审核后有变更", "未启用", "待核实"] as const;
export type Stage = typeof stageNames[number];
export type Counts = Partial<Record<Stage, number>>;

export function orderCounts(row?: ApiPeriod): Counts {
  if (!row?.line_count) return {};
  return {
    未初审: row.pending_count, 未终审: row.first_passed_count, 已审核: row.final_passed_count,
    自动通过: row.auto_count, 已退回: row.rejected_count,
  };
}

export function wfsCounts(row?: Period): Counts {
  if (!row) return {};
  if (row.changed_after_review) return { 审核后有变更: 1 };
  const stages: Record<string, Stage> = {
    pending: "未初审", auto_first: "未初审", first_passed: "未终审",
    final_passed: "已审核", rejected: "已退回", disabled: "未启用",
  };
  return { [stages[row.review_status] ?? "待核实"]: 1 };
}

export function countText(rows: Counts[], unit: string) {
  const totals = stageNames.map(stage => ({
    stage, count: rows.reduce((n, r) => n + (r[stage] ?? 0), 0),
  }));
  const absent = rows.filter(r => !Object.keys(r).length).length;
  if (absent === rows.length) return "暂无记录";
  const parts = totals.filter(t => t.count).map(t => t.stage + " " + t.count + unit);
  if (absent) parts.push("无记录 " + absent + "期");
  return parts.join(" · ");
}

// 只比较已保存的账期快照。合并差额 ad_vs_bill_usd 同时包含 SEM，不能再作为站外差额。
const numeric = (v: unknown) => (typeof v === "number" || (typeof v === "string" && v.trim() !== ""))
  && Number.isFinite(Number(v)) ? Number(v) : null;

export function adCheck(row: Pick<ApiReconcileRow, "detail"> | undefined, sem: boolean) {
  const d = row?.detail;
  if (!d || d.blocked || !Array.isArray(d.ad_period_coverage_gaps)) return null;
  const types = sem ? ["sem"] : ["sp", "sb", "sv"];
  if (types.some(k => (d.ad_period_coverage_gaps as unknown[]).includes(k))) return null;
  for (const map of [d.ad_store_only_usd, sem ? undefined : d.offsite_unmatched_usd]) {
    if (Object.entries(map ?? {}).some(([k, v]) => types.includes(k) && numeric(v) !== 0)) return null;
  }
  const ambiguous = Object.entries((d.ad_ambiguous_usd ?? {}) as Record<string, unknown>);
  if (ambiguous.some(([k, v]) => types.includes(k.split(":").at(-1) ?? "") && numeric(v) !== 0)) return null;
  const bill = numeric(sem ? d.sem_bill_usd : d.offsite_ad_bill_usd);
  if (bill == null) return null;
  let spend = 0;
  if (sem) {
    const amount = numeric(d.sem_spend);
    if (amount == null || !Array.isArray(d.sem_pending_charges) || d.sem_pending_charges.length) return null;
    spend = amount;
  } else {
    if (d.ads !== "observed" || numeric(d.offsite_pending_debits) !== 0 || numeric(d.ad_unresolved_rows) !== 0) return null;
    const byType = d.ad_spend_by_type as Record<string, unknown> | undefined;
    for (const k of types) {
      const amount = numeric(byType?.[k]);
      if (amount == null) return null;
      spend += amount;
    }
  }
  // 原始扣款为负，展示账单扣款减投放花费。按账单的四位精度判断，展示不参与对账。
  return { charge: -bill, spend, difference: Math.round((-bill - spend) * 10000) / 10000 };
}

export const usd = (n: number) => n.toLocaleString("en-US", { style: "currency", currency: "USD" });
export function adText(checks: ReturnType<typeof adCheck>[]) {
  if (!checks.length) return "暂无记录";
  const differences = checks.filter(r => r && r.difference !== 0);
  const gaps = checks.filter(r => !r).length;
  if (!gaps && !differences.length) return "已对平";
  const sum = differences.reduce((n, r) => n + Math.abs(r!.difference), 0);
  return [sum ? "差异 " + (sum < 0.01 ? "不足 $0.01" : usd(sum)) : "", gaps ? "待核对 " + gaps + "期" : ""].filter(Boolean).join(" · ");
}
