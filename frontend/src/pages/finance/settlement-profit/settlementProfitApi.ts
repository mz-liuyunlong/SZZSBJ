import { ITS_FEE_NAME } from "../walmartFeeNames";
/**
 * 结算利润接口层（/api/finance/settlement-profit，SP-1 只读 + 手动重算）。
 * 金额后端给字符串，前端只显示、不做加减（方案 §5）；合计、利润率都由后端算好。
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { backendRequest, BackendRequestError } from "@/api/backendApi";

const BASE = "/api/finance/settlement-profit";
export const SP_ROOT_KEY = ["finance-settlement-profit"] as const;

export interface ApiProfitRow {
  display?: { components: Record<string, Record<string, { amount: string | null; percent: string | null }>>;
    cost_difference: boolean; values: Record<string, string | null>; fields: string[]; version: string | null; split: boolean; ad_count: number } | null;
  sample_fee_usd?: string; sample_fee_cny?: string;
  other_platform_fees_usd?: string | null;
  platform_fee_issues?: string[];
  offsite_details?: { order: string; msku: string; day: string; usd: string; captured: string }[];
  display_fx_rate?: string | null;
  income_status?: "legacy" | "current";
  sales_revenue_usd?: string | null; shipping_usd?: string | null; other_income_usd?: string | null;
  company_cost_usd?: string | null; net_profit_usd?: string | null; net_profit_margin?: string | null;
  platform_subsidy_usd?: string | null;
  fee_parts?: Record<string, Record<string, string>> | null;
  store_id: string; store_name: string | null; item_id: string | null; msku: string | null; sku: string | null; owner_id: string | null;
  bill_month: string; period_start: string | null; period_end: string | null; quantity: string;
  sales_usd: string; refund_usd: string; promotion_usd: string; commission_usd: string; return_fee_usd: string; tax_withheld_usd: string;
  wfs_fulfillment_fee_usd: string; mcf_fee_usd: string; storage_fee_usd: string; transfer_fee_usd: string; review_accelerator_usd: string;
  other_wfs_service_usd: string; disposal_loss_usd: string; packing_fee_usd: string | null; ad_sp_usd: string; ad_sb_usd: string; ad_sv_usd: string; sem_usd: string;
  purchase_cny: string | null; head_cny: string | null; last_leg_cny: string | null; cost_total_cny: string | null; cost_total_usd: string | null;
  cost_incomplete_lines: number; settlement_profit_usd: string | null; settlement_profit_cny: string | null; company_cost_cny: string | null; net_profit_cny: string | null;
  profit_margin: string | null; fx_status: "final" | "missing" | "mixed"; fx_rate: string | null; data_gaps: string[]; flags: string[]; calc_version: number; updated_at: string;
}
export interface ApiStoreColumn { store_id: string; kind: string; period_key: string | null; amount_usd: string; assign_status: string; notes: string[] }
export interface StoreProfit {
  profit_usd: string;
  profit_cny: string;
  ads_charged_usd: string;
  ads_difference_usd: string;
  pending_bill_usd: string;
  period_count: number;
}
export interface ApiSummary {
  stats?: { item_count: number; sku_count: number; missing: Record<string, number>; values: Record<string, string | null> };
  platform_fee_issues?: string[];
  bill_fx_rate?: string | null; bill_fx_status?: "final" | "mixed" | "missing" | "legacy";
  income_pending_rows?: number; income_legacy_rows?: number;
  hidden_zero_rows?: number; hidden_gap_rows?: number; unsplit_rows?: number; periods?: { value: string; label: string }[]; period_pending?: string[]; store_profit?: StoreProfit | null; store_profit_pending?: string | null; items: ApiProfitRow[]; total: number; page: number; page_size: number; store_columns: ApiStoreColumn[]; totals: Record<string, string | null>; months: string[] }
export interface ApiReconcileRow {
  store_id: string; store_name: string | null; period_key: string; bill_month: string; bill_total_usd: string; order_lines_usd: string; item_allocated_usd: string;
  store_items_usd: string; store_columns_usd: string; pending_usd: string; diff_usd: string; wfs_detail_vs_bill_usd: string; inbound_vs_bill_usd: string;
  ad_vs_bill_usd: string; company_income_usd: string; status: "ok" | "reconcile_failed" | "unassigned_pending"; walmart_payable_usd: string | null; detail: Record<string, unknown>;
}
/** 重算弹窗的店铺选项：店铺维表全部有效店铺，和这个月算没算过无关（#442 终审 P1-01） */
export interface ApiStoreOption { periods: { period_key: string; value: string; label: string }[]; store_id: string; store_name: string | null; has_periods: boolean }
export interface ApiRecalcResult { status: string; items_written: number; elapsed_ms: number; warnings: string[]; replayed: boolean }
export interface SummaryFilter { platform_view?: boolean; income_view?: boolean; split_fees?: boolean; hide_zero?: boolean; period?: string; bill_month: string; store_id?: string; q?: string; page: number; page_size: number }

const qs = (params: object) => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params as Record<string, unknown>)) if (value !== undefined && value !== "" && value !== null) search.set(key, String(value));
  return search.toString() ? `?${search.toString()}` : "";
};

class SummaryChanged extends Error {}

export type PageFilter = SummaryFilter & { currency: "USD" | "CNY"; sort_key?: string; sort_order?: "ascend" | "descend"; detail?: string };

export async function readSummary(filter: PageFilter, signal: AbortSignal) {
  const { data } = await backendRequest<ApiSummary>(`${BASE}/summary${qs(filter)}`, { signal });
  if (data.page !== filter.page || data.items.length > filter.page_size ||
    (filter.detail && (data.items.length !== 1 || data.items[0].display?.version !== filter.detail))) throw new SummaryChanged();
  return data;
}

// 先取已有快照，关闭费用拆分，避免首屏等待全月账单与推广费明细。
export function useProfitSnapshot(filter: SummaryFilter, enabled: boolean, userId?: number) {
  return useQuery({
    queryKey: [...SP_ROOT_KEY, "snapshot", userId, filter],
    queryFn: async ({ signal }) => (await backendRequest<ApiSummary>(`${BASE}/summary${qs(filter)}`, { signal })).data,
    enabled, retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
}

export function useSummary(filter: PageFilter, enabled = true, userId?: number) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "summary", filter, userId], queryFn: ({ signal }) => readSummary(filter, signal), enabled, gcTime: 0, retry: false, refetchOnWindowFocus: false });
}
export function useReconcile(filter: { bill_month: string; store_id?: string }, enabled = true, userId?: number) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "reconcile", filter, userId], queryFn: async () => (await backendRequest<{ items: ApiReconcileRow[] }>(`${BASE}/reconcile${qs(filter)}`)).data.items, enabled, retry: false });
}
export function useStores(billMonth: string, enabled = true) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "stores", billMonth], queryFn: async () => (await backendRequest<{ items: ApiStoreOption[] }>(`${BASE}/stores${qs({ bill_month: billMonth })}`)).data.items, enabled, retry: false });
}
export function useSpRefresh() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: SP_ROOT_KEY });
}
/** 同一个请求编号 = 同一次重算（后端按第一次结果回放）；每次点「开始重算」都生成新编号（终审 P2-04） */
export const recalcStoreMonth = async (storeId: string, billMonth: string, periodKey?: string) =>
  (await backendRequest<ApiRecalcResult>(`${BASE}/recalc`, {
    method: "POST", body: JSON.stringify({ store_id: storeId, bill_month: billMonth, period_key: periodKey }), headers: { "Idempotency-Key": crypto.randomUUID() },
  })).data;
export const storeOptionLabel = (o: ApiStoreOption) =>
  `${o.store_name ?? `${o.store_id}（店铺维表无此店）`}${o.has_periods ? "" : "（这个月没有账单期）"}`;

export const RECONCILE_TEXT: Record<ApiReconcileRow["status"], string> = { ok: "平", reconcile_failed: "不平", unassigned_pending: "待指定未清" };
/** 非美元账单行不换算、拦下（终审 P2-03）：这期金额里没有它们，不能算平 */
export const NON_USD_GAP = "non_usd_bill_rows";
export function reconcileText(r: Pick<ApiReconcileRow, "status" | "detail">): string {
  return r.detail?.non_usd_rows ? "有非美元账单行，不能对平" : RECONCILE_TEXT[r.status];
}
export const STORE_COLUMN_TEXT: Record<string, string> = {
  mcf: "多渠道配送费（无订单号）",
  discount_back: "WFS 费用返还", other_wfs_service: "其他 WFS 服务费（未分到商品）", unassigned_bill: "待指定（来自账单）", unassigned_wfs: "待指定（来自 WFS 费用表）",
};
/** 待数据的列：这些列显示「待数据」而不是 0（方案 §9 第 5 条） */
export const GAP_COLUMNS: Record<string, string[]> = {
  sample_fee_pending: ["sample_fee_usd"],
  ad_sp: ["ad_sp_usd"], ad_sv: ["ad_sv_usd"], ad_sb_no_source: ["ad_sb_usd"], sem: ["sem_usd"], disposal_value: [], packing_fee: ["packing_fee_usd"], pending_layer2: ["company_cost_cny", "net_profit_cny"],
  [NON_USD_GAP]: [],
};
const AD_GAPS = new Set([
  "ad_sp", "ad_sb_no_source", "ad_sv", "sem", "ad_coverage_incomplete", "sem_outside_periods", "ads_outside_periods",
]);

/** 对平覆盖所选店铺全部账期，当前页可能恰好没有缺数商品。 */
export function hasAdGaps(items: ApiProfitRow[], periods: ApiReconcileRow[]): boolean {
  return items.some((item) => item.data_gaps.some((gap) => AD_GAPS.has(gap)))
    || periods.some(({ detail }) => detail?.ads === "pending_data" || detail?.ads === "partial"
      || (Array.isArray(detail?.ad_period_coverage_gaps) && detail.ad_period_coverage_gaps.length > 0)
      || Number(detail?.ad_unresolved_rows) > 0
      || Number(detail?.offsite_pending_debits) > 0
      || (Array.isArray(detail?.sem_pending_charges) && detail.sem_pending_charges.length > 0)
      || (detail?.ad_store_only_usd && typeof detail.ad_store_only_usd === "object"
        && Object.values(detail.ad_store_only_usd).some((amount) => Number(amount) !== 0)));
}

export function isReadDenied(error: unknown): boolean {
  return error instanceof BackendRequestError && (error.status === 401 || error.status === 403);
}

const CODE_TEXT: Record<string, string> = {
  SAMPLE_VERSION: "费用已被修改，已重新加载，请核对后再操作。",
  SAMPLE_PERIOD: "该店铺的账期已变化，请刷新核对。",
  PROFIT_EXPORT_PENDING: "账期明细未齐，请核对后再导出。",
  PROFIT_EXPORT_LIMIT: "超过 5 万行，请缩小筛选范围。",
  PROFIT_EXPORT_EMPTY: "当前筛选没有可导出的商品。",
  STORE_MONTH_BASE_REQUIRED: "其他账期缺少分期结果或跨期归属已变，请选择全部账期重算。",
  STORE_MONTH_PERIOD_INVALID: "账期已变化，请刷新后重新选择。",
  STORE_MONTH_RECALC_BUSY: "这家店这个月正在重算或被修改，稍后再试",
  STORE_MONTH_RECALC_TIMEOUT: "重算超过 60 秒已取消，请稍后再试或找管理员",
  STORE_MONTH_BAD_MONTH: "账单月要用当月 1 号",
  IDEMPOTENCY_KEY_CONFLICT: "这个请求编号已用于另一次重算，请关掉弹窗重新点「重算」",
  IDEMPOTENCY_KEY_REUSED: "这个请求编号已用过，请刷新后再操作",
  STALE_VERSION: "数据已被他人修改，请刷新",
  STAGE_ORDER: "审核顺序不对（终审前须初审，撤销先撤终审）",
  SAME_REVIEWER: "同一人不能既初审又终审",
  NOT_REVIEWABLE: "这一项不需要审核",
  ALREADY_REVOKED: "这条调整已撤销或已驳回",
  CONFIRM_REQUIRED: "批量审核 20 行以上要二次确认",
  NOT_ASSIGNABLE: `这一笔不能这样处理（只有分不出的仓储费 / ${ITS_FEE_NAME} / 评价加速器能指定商品）`,
  TARGET_ITEM_UNKNOWN: "这家店这个月没有这个 ItemID（只能指定本店本月已有的商品）",
  ADJUSTMENT_EXISTS: "这一笔已经有生效中的调整，先撤销",
  MONTH_CLOSED: "该月已结账，先解锁",
  VALIDATION_ERROR: "填写不完整（原因必填）",
};
export function spErrorText(error: unknown): string {
  if (error instanceof SummaryChanged) return "读取期间商品或合计发生变化，请刷新后重试。";
  if (!(error instanceof BackendRequestError)) return "操作失败，请稍后重试";
  if (error.code && CODE_TEXT[error.code]) return CODE_TEXT[error.code];
  if (error.status === 401) return "登录已过期，请重新登录";
  if (error.status === 403) return "没有这个操作的权限";
  return "操作失败，请稍后重试";
}
export const monthOf = (value: string) => value.slice(0, 7);

/** 默认看上个月（账单月的第一天） */
export function previousMonth(today: Date = new Date()): string {
  const d = new Date(Date.UTC(today.getFullYear(), today.getMonth() - 1, 1));
  return d.toISOString().slice(0, 10);
}

/** 这一格是不是「待数据」 */
export function isGap(row: Pick<ApiProfitRow, "data_gaps">, column: string): boolean {
  return row.data_gaps.some((gap) => (GAP_COLUMNS[gap] ?? []).includes(column));
}
