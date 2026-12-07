/** 订单审核页面的纯显示逻辑（不调接口），单独放出来便于测试。 */
import { SOURCE_KIND_TEXT, periodValue, type ApiCostSource, type ApiLine, type ApiPeriod, type ReviewDecision, type ReviewStage, type ReviewStatus } from "./orderReviewApi";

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

const STAGE_TEXT: Record<ReviewStage, string> = { first: "初审", final: "终审" };
const DECISION_TEXT: Record<ReviewDecision, string> = { pass: "通过", reject: "退回", revert: "撤销" };

/** 审核动作的中文：初审通过 / 终审退回 / 撤销初审 …… */
export const actionText = (stage: ReviewStage, decision: ReviewDecision): string =>
  decision === "revert" ? `撤销${STAGE_TEXT[stage]}` : `${STAGE_TEXT[stage]}${DECISION_TEXT[decision]}`;

/** 后端时间（UTC）按本机时区显示到分钟：2026-12-03 09:05 */
export function localTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return iso;
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

/**
 * 行上能撤销哪一道（同后端规则）：已终审 → 撤销终审（要终审权限）；
 * 已初审、已退回 → 撤销初审（要初审权限）；其余状态或没权限 → 不显示。
 */
export function revertStage(status: ReviewStatus, can: { review1: boolean; review2: boolean }): ReviewStage | undefined {
  if (status === "final_passed") return can.review2 ? "final" : undefined;
  if (status === "first_passed" || status === "rejected") return can.review1 ? "first" : undefined;
  return undefined;
}

/** 录成本的范围：MSKU × 发货单 / 出库单 / 平台订单号（录成本抽屉和批量录成本共用） */
export interface Scope { msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null; label: string; source: ApiCostSource }

const SCOPE_LABEL: Record<string, string> = { shipping: "发货单", outbound: "出库单", order: "平台订单" };

export function scopesOf(line: ApiLine): Scope[] {
  const out: Scope[] = [];
  const seen = new Set<string>();
  for (const source of line.cost_sources) {
    const msku = source.msku ?? line.msku;
    const scope = source.scope_ref ?? "";
    if (!msku || !scope) continue;
    const [prefix, ref] = scope.split(":", 2);
    if (!ref || !SCOPE_LABEL[prefix]) continue;
    // 自发货订单各段共用一个范围（MSKU × 平台订单号），只列一次
    if (seen.has(`${msku}|${scope}`)) continue;
    seen.add(`${msku}|${scope}`);
    const base = { msku, label: `${msku} × ${SCOPE_LABEL[prefix]} ${ref}（${SOURCE_KIND_TEXT[source.kind] ?? source.kind}）`, source };
    if (prefix === "shipping") out.push({ ...base, shipping_list_code: ref });
    else if (prefix === "outbound") out.push({ ...base, outbound_order_no: ref });
    else out.push({ ...base, platform_order_no: ref });
  }
  return out;
}

// --------------------------------------------------------------------------- 第三批：批量 / 导入录成本

/** 请求编号：这次要提交的内容（签名）和上次一样就沿用上次的编号，网络超时后再点后端能认出是重试；
 * 内容变了才换新编号（#399 复审）。录成本抽屉、批量弹窗、导入抽屉共用；slot 用 useRef 存。 */
export interface RequestKeySlot { current: { content: string; key: string } | null }
export function requestKeyFor(slot: RequestKeySlot, content: string): string {
  const previous = slot.current;
  const key = previous && previous.content === content ? previous.key : crypto.randomUUID();
  slot.current = { content, key };
  return key;
}

/** 范围的单据键：类型 + 单号（同后端 scope_ref）。发货单号和出库单号刚好一样也是两张单据，不能合并 */
export function scopeRefOf(s: { shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null }): string {
  if (s.shipping_list_code) return `shipping:${s.shipping_list_code}`;
  if (s.outbound_order_no) return `outbound:${s.outbound_order_no}`;
  return `order:${s.platform_order_no ?? ""}`;
}

export interface BatchScope { store_id: string; msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null; label: string; seller: boolean; rows: number }

/**
 * 勾选多行批量录成本（Rocky 2026-12-03：只允许同一本地 SKU）：
 * 所有行的本地 SKU 必须相同且不为空；范围按 店铺 × MSKU × 单据 去重（同一发货单的多行只录一条）；
 * 退款冲回 / 取消退款行没有可录范围，直接跳过。返回错误文案或可录范围清单。
 */
export function batchScopesOf<R extends { store_id: string; sku: string | null; fulfillment_type: "wfs" | "seller" }>(
  rows: R[],
  scopesOfRow: (row: R) => { msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null; label: string }[],
): { error: string } | { sku: string; scopes: BatchScope[]; skipped: number } {
  if (!rows.length) return { error: "先勾选订单行" };
  const skus = new Set(rows.map((r) => r.sku ?? ""));
  if (skus.has("")) return { error: "有订单行没有本地 SKU，不能批量录成本" };
  if (skus.size > 1) return { error: `勾选的行有 ${skus.size} 个不同的本地 SKU，只允许同一本地 SKU 批量录成本` };
  const merged = new Map<string, BatchScope>();
  let skipped = 0;
  for (const row of rows) {
    const scopes = scopesOfRow(row);
    if (!scopes.length) { skipped += 1; continue; }
    for (const s of scopes) {
      const key = `${row.store_id}|${s.msku}|${scopeRefOf(s)}`;
      const current = merged.get(key);
      if (current) { current.rows += 1; current.seller = current.seller || row.fulfillment_type === "seller"; continue; }
      merged.set(key, { store_id: row.store_id, msku: s.msku, shipping_list_code: s.shipping_list_code ?? null, outbound_order_no: s.outbound_order_no ?? null, platform_order_no: s.platform_order_no ?? null, label: s.label, seller: row.fulfillment_type === "seller", rows: 1 });
    }
  }
  if (!merged.size) return { error: "勾选的行都没有可录入的范围（退款冲回 / 取消退款行不用录成本）" };
  return { sku: [...skus][0], scopes: Array.from(merged.values()), skipped };
}

/** 导入模板的列（第一行表头，顺序固定；店铺填店铺名或店铺编号；三个单号三选一） */
export const IMPORT_HEADERS = ["店铺", "MSKU", "发货单号", "出库单号", "平台订单号", "采购价", "头程", "尾程", "原因"] as const;
export type ImportRowInput = Record<(typeof IMPORT_HEADERS)[number], string> & { __rowNum__?: number };
export interface ImportRow {
  row: number; store: string; store_id: string | null; msku: string; ref: string; purchase: string; head: string; lastLeg: string; reason: string;
  error: string | null;
  item: { store_id: string; scope: { msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null }; purchase_cny: string | null; head_cny: string | null; last_leg_cny: string | null; reason: string | null } | null;
}

const text = (v: unknown) => (v == null ? "" : String(v).trim());
const money = (v: string): string | null | undefined => {
  if (v === "") return null;
  const n = Number(v.replace(/[,，¥￥\s]/g, ""));
  if (!Number.isFinite(n) || n < 0) return undefined;
  return n.toFixed(4);
};

/**
 * 把上传表格的行变成可提交的条目：店铺按店铺名或店铺编号找；三个单号必须且只能填一个；
 * 金额至少填一项、都 ≥ 0；原因可留空（用整批的原因）。每行各管各的，错误写在 error 里，不拦其他行。
 * 行号用表格里的真实行号（xlsx 给的 __rowNum__，0 起算；中间有空行时不会偏），没有才按顺序算。
 */
export function parseImportRows(rows: Partial<ImportRowInput>[], storeIdOf: (nameOrId: string) => string | null): ImportRow[] {
  return rows.map((raw, index) => {
    const store = text(raw["店铺"]);
    const msku = text(raw["MSKU"]);
    const shipping = text(raw["发货单号"]);
    const outbound = text(raw["出库单号"]);
    const order = text(raw["平台订单号"]);
    const purchase = text(raw["采购价"]);
    const head = text(raw["头程"]);
    const lastLeg = text(raw["尾程"]);
    const reason = text(raw["原因"]);
    const refs = [shipping, outbound, order].filter(Boolean);
    const store_id = store ? storeIdOf(store) : null;
    const amounts = { purchase_cny: money(purchase), head_cny: money(head), last_leg_cny: money(lastLeg) };
    let error: string | null = null;
    if (!store) error = "店铺没填";
    else if (!store_id) error = "找不到这个店铺（填店铺名或店铺编号）";
    else if (!msku) error = "MSKU 没填";
    else if (refs.length !== 1) error = "发货单号 / 出库单号 / 平台订单号要填一个、只能填一个";
    else if (Object.values(amounts).some((v) => v === undefined)) error = "金额要是不小于 0 的数字";
    else if (Object.values(amounts).every((v) => v === null)) error = "采购价 / 头程 / 尾程至少填一项";
    const row = typeof raw.__rowNum__ === "number" ? raw.__rowNum__ + 1 : index + 2;
    const base = { row, store, store_id, msku, ref: refs[0] ?? "", purchase, head, lastLeg, reason };
    if (error) return { ...base, error, item: null };
    return {
      ...base, error: null,
      item: {
        store_id: store_id as string,
        scope: { msku, shipping_list_code: shipping || null, outbound_order_no: outbound || null, platform_order_no: order || null },
        purchase_cny: amounts.purchase_cny ?? null, head_cny: amounts.head_cny ?? null, last_leg_cny: amounts.last_leg_cny ?? null,
        reason: reason || null,
      },
    };
  });
}
