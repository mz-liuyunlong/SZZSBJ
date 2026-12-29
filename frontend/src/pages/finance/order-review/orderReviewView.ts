/** 订单审核页面的纯显示逻辑（不调接口），单独放出来便于测试。 */
import { COST_ENTRY_BATCH_MAX, COST_FIELD_KEY, SOURCE_KIND_TEXT, periodValue, type ApiCostSource, type ApiLine, type ApiPeriod, type CostField, type ReviewDecision, type ReviewStage, type ReviewStatus } from "./orderReviewApi";

type PickerPeriod = Pick<ApiPeriod, "store_id" | "store_name" | "period_key" | "report_date">;

/** 店铺名：只用期列表里的店铺名（后端从店铺维表取）；维表没有这家店时显示店铺 ID */
export const storeLabel = (p: Pick<ApiPeriod, "store_id" | "store_name">): string => p.store_name || `${p.store_id}（店铺维表无此店）`;

/**
 * 期的下拉（Rocky 2026-12-02）：每项「回款日 · 店铺名」，不显示后面的结算周期；
 * 回款日从新到旧、同一天按店铺名；选了店铺时只列这些店的期；最新回款日的标「最新」。
 */
export function periodOptionsOf(periods: PickerPeriod[], storeIds: string[], latestDate?: string): { value: string; label: string }[] {
  const picked = new Set(storeIds);
  return periods
    .filter((p) => !picked.size || picked.has(p.store_id))
    .map((p) => ({ p, name: storeLabel(p) }))
    .sort((a, b) => (a.p.report_date === b.p.report_date ? a.name.localeCompare(b.name, "zh-CN") : b.p.report_date.localeCompare(a.p.report_date)))
    .map(({ p, name }) => ({ value: periodValue(p.store_id, p.period_key), label: `${p.report_date} · ${name}${p.report_date === latestDate ? "（最新）" : ""}` }));
}

/** 期下拉里「这个结算日的全部店铺」那一行的值（店铺 ID 是数字，不会和期的值撞） */
const DATE_PREFIX = "date:";
export const dateValue = (reportDate: string) => `${DATE_PREFIX}${reportDate}`;

const visiblePeriods = (periods: PickerPeriod[], storeIds: string[]) => {
  const picked = new Set(storeIds);
  return periods.filter((p) => !picked.size || picked.has(p.store_id));
};

/**
 * 期的下拉（Rocky 2026-12-08）：每个结算日先一行「2026-12-01（4 家店）」一次选这天全部店铺，
 * 下面照旧逐期列「回款日 · 店铺名」可单独勾；选了店铺时只算这些店。
 */
export function periodPickerOptions(periods: PickerPeriod[], storeIds: string[], latestDate?: string): { value: string; label: string }[] {
  const shown = visiblePeriods(periods, storeIds);
  const dateOf = new Map(shown.map((p) => [periodValue(p.store_id, p.period_key), p.report_date]));
  const storesOn = new Map<string, Set<string>>();
  for (const p of shown) storesOn.set(p.report_date, (storesOn.get(p.report_date) ?? new Set<string>()).add(p.store_id));
  const out: { value: string; label: string }[] = [];
  let current: string | undefined;
  for (const option of periodOptionsOf(periods, storeIds, latestDate)) {
    const date = dateOf.get(option.value) ?? "";
    if (date !== current) {
      current = date;
      out.push({ value: dateValue(date), label: `${date}（${storesOn.get(date)?.size ?? 0} 家店${date === latestDate ? " · 最新" : ""}）` });
    }
    out.push(option);
  }
  return out;
}

/** 已选的期 → 下拉里显示的值：某个结算日的期（在所选店铺内）全选了，就显示成那一天的整行 */
export function collapsePeriodValues(selected: string[], periods: PickerPeriod[], storeIds: string[]): string[] {
  const chosen = new Set(selected);
  const byDate = new Map<string, string[]>();
  for (const p of visiblePeriods(periods, storeIds)) byDate.set(p.report_date, [...(byDate.get(p.report_date) ?? []), periodValue(p.store_id, p.period_key)]);
  const dates: string[] = [];
  const covered = new Set<string>();
  for (const [date, values] of byDate) {
    if (!values.every((v) => chosen.has(v))) continue;
    dates.push(dateValue(date));
    values.forEach((v) => covered.add(v));
  }
  return [...dates, ...selected.filter((v) => !covered.has(v))];
}

/** 下拉选中的值 → 要查的期：结算日整行展开成这一天（所选店铺内）的全部期，去重 */
export function expandPeriodValues(values: string[], periods: PickerPeriod[], storeIds: string[]): string[] {
  const out: string[] = [];
  for (const value of values) {
    if (!value.startsWith(DATE_PREFIX)) { out.push(value); continue; }
    const date = value.slice(DATE_PREFIX.length);
    for (const p of visiblePeriods(periods, storeIds)) if (p.report_date === date) out.push(periodValue(p.store_id, p.period_key));
  }
  return Array.from(new Set(out));
}

/** 来源类型一格：只列类型、不带件数，同类型只写一次，多种用顿号连（Rocky 2026-12-08：「发货单 ×2」只显示「发货单」） */
export const sourceKindText = (sources: ApiCostSource[]): string =>
  Array.from(new Set(sources.map((s) => SOURCE_KIND_TEXT[s.kind] ?? s.kind))).join("、");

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

// --------------------------------------------------------------------------- PR-B：按订单录、成本格直接录入

/**
 * 订单范围录入用哪个 MSKU：和后端计算规则同一取法（段的 MSKU，段没有用行的 MSKU、再没有用第一个有 MSKU 的段）。
 * 一行只有一个才返回；没有或不止一个返回 null（后端 422 MSKU_MISSING / MULTI_MSKU）。
 */
export function entryMskuOf(line: Pick<ApiLine, "msku" | "cost_sources">): string | null {
  const sources = line.cost_sources ?? [];
  const fallback = line.msku || sources.find((s) => s.msku)?.msku || null;
  const found = new Set((sources.length ? sources.map((s) => s.msku || fallback) : [line.msku]).filter((m): m is string => !!m));
  return found.size === 1 ? [...found][0] : null;
}

/** 同期卖出又取消：成本段只有「取消退款」，确认无成本，录入也套不上 */
export const onlyCancelled = (line: Pick<ApiLine, "cost_sources">): boolean =>
  line.cost_sources.length > 0 && line.cost_sources.every((s) => s.kind === "cancelled_refund");

/** 批量录成本的范围（PR-B：每行按订单录 = 店铺 + MSKU + 客户订单号）；退款行按原订单冲回、取消的行无成本，不用录 */
export function orderScopesOf(line: ApiLine): { msku: string; platform_order_no: string; label: string }[] {
  const msku = entryMskuOf(line);
  if (line.line_kind === "refund" || onlyCancelled(line) || !msku || !line.platform_order_no) return [];
  return [{ msku, platform_order_no: line.platform_order_no, label: `${msku} × 订单 ${line.platform_order_no}` }];
}

/**
 * 成本格能不能改（Rocky 2026-12-10）：待审 / 自动通过 / 退回可直接改；初审、终审通过的先退回；
 * 尾程只自发货行；退款行按原订单冲回不用录；没有 MSKU / 客户订单号不能按订单录。
 * 返回 null = 不显示铅笔（没权限、WFS 行的尾程）；{ reason } = 铅笔置灰并说明原因；{} = 可改。
 */
export function cellEditState(line: ApiLine, field: CostField, canEdit: boolean): { reason?: string } | null {
  if (!canEdit) return null;
  if (field === "last_leg" && line.fulfillment_type !== "seller") return null;
  if (line.line_kind === "refund") return { reason: "退款行按原订单冲回成本，不用录" };
  if (onlyCancelled(line)) return { reason: "同期卖出又取消，确认无成本，不用录" };
  if (line.review_status === "first_passed" || line.review_status === "final_passed") return { reason: "已审核的行先退回再改" };
  if (!entryMskuOf(line)) return { reason: line.msku ? "这一行有多个 MSKU，不能在成本格里录" : "这一行没有 MSKU，先补 Listing 映射" };
  if (!line.platform_order_no) return { reason: "这一行没有客户订单号，不能按订单录" };
  return {};
}

/** 录入按件，历史建议的整行合计不能直接写进单价框。 */
export function cellPrefill(line: ApiLine, field: CostField): number | null {
  const entryValue = line.cost_entry?.[COST_FIELD_KEY[field]];
  if (entryValue != null) return Number(entryValue);
  const average = line.fixed_value_suggestion?.amounts[field];
  if (average) return average.can_prefill && average.unit ? Number(average.unit.amount) : null;
  if (line.cost_sources.some((s) => s.kind === "fixed_value")) return null;
  const money = field === "purchase" ? line.purchase : field === "head" ? line.head : line.last_leg;
  return money ? Number(money.amount) : null;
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
/** 批量录成本的一组：同一本地 SKU（没有本地 SKU 的按 MSKU）各填各的价格 */
export interface BatchGroup { key: string; title: string; scopes: BatchScope[]; seller: boolean }

/**
 * 勾选多行批量录成本（Rocky 2026-12-08 改：可勾不同本地 SKU，按本地 SKU 分组、每组各填各的价格）：
 * 没有本地 SKU 的行按 MSKU 单独成组；范围按 店铺 × MSKU × 单据 去重（同一发货单的多行只录一条）；
 * 退款冲回 / 取消退款行没有可录范围，直接跳过。返回错误文案或分组清单。
 */
export function batchGroupsOf<R extends { store_id: string; sku: string | null; fulfillment_type: "wfs" | "seller" }>(
  rows: R[],
  scopesOfRow: (row: R) => { msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null; label: string }[],
): { error: string } | { groups: BatchGroup[]; scopes: number; skipped: number } {
  if (!rows.length) return { error: "先勾选订单行" };
  const groups = new Map<string, BatchGroup>();
  const seen = new Map<string, BatchScope>();
  let skipped = 0;
  for (const row of rows) {
    const scopes = scopesOfRow(row);
    if (!scopes.length) { skipped += 1; continue; }
    const seller = row.fulfillment_type === "seller";
    for (const s of scopes) {
      const key = `${row.store_id}|${s.msku}|${scopeRefOf(s)}`;
      const current = seen.get(key);
      if (current) { current.rows += 1; current.seller = current.seller || seller; continue; }
      const groupKey = row.sku ? `sku:${row.sku}` : `msku:${s.msku}`;
      const group = groups.get(groupKey) ?? { key: groupKey, title: row.sku ? `本地 SKU ${row.sku}` : `MSKU ${s.msku}（无本地 SKU）`, scopes: [], seller: false };
      const scope = { store_id: row.store_id, msku: s.msku, shipping_list_code: s.shipping_list_code ?? null, outbound_order_no: s.outbound_order_no ?? null, platform_order_no: s.platform_order_no ?? null, label: s.label, seller, rows: 1 };
      seen.set(key, scope);
      group.scopes.push(scope);
      groups.set(groupKey, group);
    }
  }
  if (!seen.size) return { error: "勾选的行都没有可录入的范围（退款冲回 / 取消退款行不用录成本）" };
  if (seen.size > COST_ENTRY_BATCH_MAX) return { error: `一次最多录 ${COST_ENTRY_BATCH_MAX} 个范围，勾选的行有 ${seen.size} 个，请分开录` };
  const list = Array.from(groups.values());
  for (const group of list) group.seller = group.scopes.some((s) => s.seller);
  return { groups: list, scopes: seen.size, skipped };
}

/**
 * 导入模板的列（PR-B：只按订单录，单号只留「订单号」，客户订单号或采购订单号都行，采购订单号后端换成客户订单号）。
 * 模板表头带「（必填）」等说明（表格库免费版不能设字体颜色，用文字标明）；读的时候去掉括号里的说明再对列。
 */
export const IMPORT_HEADERS = ["店铺", "MSKU", "订单号", "采购价", "头程", "尾程", "原因"] as const;
export const IMPORT_TEMPLATE_HEADERS: Record<(typeof IMPORT_HEADERS)[number], string> = {
  店铺: "店铺（必填）", MSKU: "MSKU（必填）", 订单号: "订单号（必填）", 采购价: "采购价", 头程: "头程", 尾程: "尾程", 原因: "原因",
};
/** 订单号只能是字母、数字、短横线：长数字被 Excel 改成科学计数（1.29E+17）或带小数点就丢了精度 */
export const ORDER_NO_PATTERN = /^[0-9A-Za-z-]+$/;
/** 旧模板（发货单号 / 出库单号 / 平台订单号三选一）的列：认出来就提示重新下载模板 */
const OLD_IMPORT_HEADERS = ["发货单号", "出库单号"];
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
 * 把上传表格的行变成可提交的条目：店铺按店铺名或店铺编号找；订单号必填（PR-B 只按订单录）；
 * 金额至少填一项、都 ≥ 0；原因可留空（用整批的原因，整批也没填记「人工修正（未填原因）」）。每行各管各的，错误写在 error 里，不拦其他行。
 * 行号用表格里的真实行号（xlsx 给的 __rowNum__，0 起算；中间有空行时不会偏），没有才按顺序算。
 */
export function parseImportRows(rows: Record<string, unknown>[], storeIdOf: (nameOrId: string) => string | null): ImportRow[] {
  return rows.map((given, index) => {
    // 表头去掉括号里的说明再对列：「订单号（必填：…）」→「订单号」。只认 IMPORT_HEADERS 这几列，
    // 模板外多加的列（如「备注（内部）」截成「备注」）一律忽略
    const raw: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(given)) raw[key === "__rowNum__" ? key : key.replace(/[（(].*$/, "").trim()] = value;
    const store = text(raw["店铺"]);
    const msku = text(raw["MSKU"]);
    // 旧模板的「平台订单号」也认作订单号；发货单号 / 出库单号不再收
    const order = text(raw["订单号"]) || text(raw["平台订单号"]);
    const oldScope = OLD_IMPORT_HEADERS.some((h) => text(raw[h]));
    const purchase = text(raw["采购价"]);
    const head = text(raw["头程"]);
    const lastLeg = text(raw["尾程"]);
    const reason = text(raw["原因"]);
    const store_id = store ? storeIdOf(store) : null;
    const amounts = { purchase_cny: money(purchase), head_cny: money(head), last_leg_cny: money(lastLeg) };
    let error: string | null = null;
    if (!store) error = "店铺没填";
    else if (!store_id) error = "找不到这个店铺（填店铺名或店铺编号）";
    else if (!msku) error = "MSKU 没填";
    else if (oldScope) error = "现在只按订单录：这是旧模板，请重新下载模板，填订单号";
    else if (!order) error = "订单号没填（客户订单号或采购订单号）";
    else if (!ORDER_NO_PATTERN.test(order)) error = "订单号格式不对：Excel 可能把长数字改成了科学计数，请把订单号列设成文本后重填";
    else if (Object.values(amounts).some((v) => v === undefined)) error = "金额要是不小于 0 的数字";
    else if (Object.values(amounts).every((v) => v === null)) error = "采购价 / 头程 / 尾程至少填一项";
    // xlsx 给的真实行号 __rowNum__ 是不可枚举属性，上面 Object.entries 拿不到，直接从原对象取
    const rowNum = (given as { __rowNum__?: unknown }).__rowNum__;
    const row = typeof rowNum === "number" ? rowNum + 1 : index + 2;
    const base = { row, store, store_id, msku, ref: order, purchase, head, lastLeg, reason };
    if (error) return { ...base, error, item: null };
    return {
      ...base, error: null,
      item: {
        store_id: store_id as string,
        scope: { msku, shipping_list_code: null, outbound_order_no: null, platform_order_no: order },
        purchase_cny: amounts.purchase_cny ?? null, head_cny: amounts.head_cny ?? null, last_leg_cny: amounts.last_leg_cny ?? null,
        reason: reason || null,
      },
    };
  });
}

/** 录成本后受影响的期进重算队列，由后台一期一期算（不当场算，免得跨期超时）。自动重算暂停中要等恢复。
 *  没有排队返回空串 */
export function queuedText(queued: number | undefined, untilResume?: boolean): string {
  if (!queued) return "";
  return untilResume ? `，${queued} 期待自动重算恢复后再算` : `，${queued} 期稍后自动重算（约几十秒，刷新可见）`;
}
