/** 订单审核页面的纯显示逻辑（不调接口），单独放出来便于测试。 */
import { SOURCE_KIND_TEXT, periodValue, type ApiCostSource, type ApiPeriod } from "./orderReviewApi";

/** 店铺名：只用期列表里的店铺名（后端从店铺维表取）；维表没有这家店时显示店铺 ID */
export const storeLabel = (p: Pick<ApiPeriod, "store_id" | "store_name">): string => p.store_name || `${p.store_id}（店铺维表无此店）`;

/**
 * 期的下拉（Rocky 2026-12-02）：每项「回款日 · 店铺名」，不显示后面的结算周期；
 * 回款日从新到旧、同一天按店铺名；选了店铺时只列这些店的期；最新回款日的标「最新」。
 */
export function periodOptionsOf(periods: ApiPeriod[], storeIds: string[], latestDate?: string): { value: string; label: string }[] {
  const picked = new Set(storeIds);
  return periods
    .filter((p) => !picked.size || picked.has(p.store_id))
    .map((p) => ({ p, name: storeLabel(p) }))
    .sort((a, b) => (a.p.report_date === b.p.report_date ? a.name.localeCompare(b.name, "zh-CN") : b.p.report_date.localeCompare(a.p.report_date)))
    .map(({ p, name }) => ({ value: periodValue(p.store_id, p.period_key), label: `${p.report_date} · ${name}${p.report_date === latestDate ? "（最新）" : ""}` }));
}

export interface SourcePart { kind: string; kindText: string; ref: string; quantity: number | null }

/**
 * 成本来源拆成「来源类型」「单据号」两列：同一类型 + 同一单据的段合并成一项、件数相加
 * （例：同一发货单拆 6 段，各 ×6 → 一项 ×36）。单据号取录入范围里的单号（去掉前缀）。
 */
export function sourceParts(sources: ApiCostSource[]): SourcePart[] {
  const merged = new Map<string, SourcePart>();
  for (const s of sources) {
    const ref = s.scope_ref?.split(":", 2)[1] ?? "";
    const key = `${s.kind}|${ref}`;
    const quantity = s.quantity == null || s.quantity === "" ? null : Number(s.quantity);
    const current = merged.get(key);
    if (current) {
      current.quantity = current.quantity == null || quantity == null ? current.quantity ?? quantity : current.quantity + quantity;
    } else {
      merged.set(key, { kind: s.kind, kindText: SOURCE_KIND_TEXT[s.kind] ?? s.kind, ref, quantity });
    }
  }
  return Array.from(merged.values());
}
