/**
 * 结算利润接口层（/api/finance/settlement-profit，SP-1 只读 + 手动重算）。
 * 金额后端给字符串，前端只显示、不做加减（方案 §5）；合计、利润率都由后端算好。
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { backendRequest, BackendRequestError } from "@/api/backendApi";

const BASE = "/api/finance/settlement-profit";
export const SP_ROOT_KEY = ["finance-settlement-profit"] as const;

export interface ApiProfitRow {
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
export interface ApiSummary { items: ApiProfitRow[]; total: number; page: number; page_size: number; store_columns: ApiStoreColumn[]; totals: Record<string, string | null>; months: string[] }
export interface ApiReconcileRow {
  store_id: string; store_name: string | null; period_key: string; bill_month: string; bill_total_usd: string; order_lines_usd: string; item_allocated_usd: string;
  store_items_usd: string; store_columns_usd: string; pending_usd: string; diff_usd: string; wfs_detail_vs_bill_usd: string; inbound_vs_bill_usd: string;
  ad_vs_bill_usd: string; company_income_usd: string; status: "ok" | "reconcile_failed" | "unassigned_pending"; walmart_payable_usd: string | null; detail: Record<string, unknown>;
}
/** 重算弹窗的店铺选项：店铺维表全部有效店铺，和这个月算没算过无关（#442 终审 P1-01） */
export interface ApiStoreOption { store_id: string; store_name: string | null; has_periods: boolean }
export interface ApiRecalcResult { status: string; items_written: number; elapsed_ms: number; warnings: string[]; replayed: boolean }
/** SP-3a 公司级费用（层二）：本账单月一行 */
export interface ApiCompanyCostGroup { owner_id: string | null; excluded: boolean; fixed_cny: string; sales_usd: string; allocated_cny: string }
export interface ApiCompanyCost {
  bill_month: string; calculated: boolean; status: "provisional" | "final" | null; total_cny: string | null; g_cny: string | null; f_cny: string | null;
  fixed_cny: string | null; owner_count: number; remainder_cny: string | null; groups: ApiCompanyCostGroup[]; provisional_reasons: string[]; gaps: string[];
  journal_not_final: number; journal_cny_missing: number; calculated_at: string | null;
}
export interface ApiCompanyCostRecalc { status: string; rows_written: number; rows_unchanged: number; stores_skipped: string[]; elapsed_ms: number; replayed: boolean }
export interface SummaryFilter { bill_month: string; store_id?: string; q?: string; page: number; page_size: number }

const qs = (params: object) => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params as Record<string, unknown>)) if (value !== undefined && value !== "" && value !== null) search.set(key, String(value));
  return search.toString() ? `?${search.toString()}` : "";
};

export function useSummary(filter: SummaryFilter, enabled = true) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "summary", filter], queryFn: async () => (await backendRequest<ApiSummary>(`${BASE}/summary${qs(filter)}`)).data, enabled, retry: false, placeholderData: (previous) => previous });
}
export function useReconcile(filter: { bill_month: string; store_id?: string }, enabled = true) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "reconcile", filter], queryFn: async () => (await backendRequest<{ items: ApiReconcileRow[] }>(`${BASE}/reconcile${qs(filter)}`)).data.items, enabled, retry: false });
}
export function useStores(billMonth: string, enabled = true) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "stores", billMonth], queryFn: async () => (await backendRequest<{ items: ApiStoreOption[] }>(`${BASE}/stores${qs({ bill_month: billMonth })}`)).data.items, enabled, retry: false });
}
export function useCompanyCost(billMonth: string, enabled = true) {
  return useQuery({ queryKey: [...SP_ROOT_KEY, "company-cost", billMonth], queryFn: async () => (await backendRequest<ApiCompanyCost>(`${BASE}/company-cost${qs({ bill_month: billMonth })}`)).data, enabled, retry: false });
}
export function useSpRefresh() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: SP_ROOT_KEY });
}
/** 同一个请求编号 = 同一次重算（后端按第一次结果回放）；每次点「开始重算」都生成新编号（终审 P2-04） */
export const recalcStoreMonth = async (storeId: string, billMonth: string) =>
  (await backendRequest<ApiRecalcResult>(`${BASE}/recalc`, {
    method: "POST", body: JSON.stringify({ store_id: storeId, bill_month: billMonth }), headers: { "Idempotency-Key": crypto.randomUUID() },
  })).data;
/** 手动重算一个账单月的公司级费用（层二）；每次点都生成新请求编号 */
export const recalcCompanyCost = async (billMonth: string) =>
  (await backendRequest<ApiCompanyCostRecalc>(`${BASE}/company-cost/recalc`, {
    method: "POST", body: JSON.stringify({ bill_month: billMonth }), headers: { "Idempotency-Key": crypto.randomUUID() },
  })).data;
/** 公司级费用「暂算」原因、没算原因的中文 */
export const COMPANY_REASON_TEXT: Record<string, string> = {
  journal_not_final: "日记账还有流水没二审",
  journal_cny_missing: "日记账有流水还没折人民币（缺汇率 / 等月结单）",
  calendar_month_open: "用到的自然月还没过完",
  company_cost_settings_missing: "还没在设置里填公司级费用分摊参数",
  company_cost_settings_invalid: "公司级费用分摊参数格式不对，请检查设置",
  company_cost_no_sales: "这个月没有有负责人的商品销售，分不下去",
};
export const COMPANY_GAPS = ["company_cost_settings_missing", "company_cost_settings_invalid", "company_cost_no_sales"];
export const storeOptionLabel = (o: ApiStoreOption) =>
  `${o.store_name ?? `${o.store_id}（店铺维表无此店）`}${o.has_periods ? "" : "（这个月没有账单期）"}`;

export const RECONCILE_TEXT: Record<ApiReconcileRow["status"], string> = { ok: "平", reconcile_failed: "不平", unassigned_pending: "待指定未清" };
/** 非美元账单行不换算、拦下（终审 P2-03）：这期金额里没有它们，不能算平 */
export const NON_USD_GAP = "non_usd_bill_rows";
export function reconcileText(r: Pick<ApiReconcileRow, "status" | "detail">): string {
  return r.detail?.non_usd_rows ? "有非美元账单行，不能对平" : RECONCILE_TEXT[r.status];
}
export const STORE_COLUMN_TEXT: Record<string, string> = {
  discount_back: "WFS 费用返还", other_wfs_service: "其他 WFS 服务费（未分到商品）", unassigned_bill: "待指定（来自账单）", unassigned_wfs: "待指定（来自 WFS 费用表）",
};
/** 待数据的列：这些列显示「待数据」而不是 0（方案 §9 第 5 条） */
export const GAP_COLUMNS: Record<string, string[]> = {
  ad_sp: ["ad_sp_usd"], ad_sv: ["ad_sv_usd"], ad_sb_no_source: ["ad_sb_usd"], disposal_value: [], packing_fee: ["packing_fee_usd"], pending_layer2: ["company_cost_cny", "net_profit_cny"],
  [NON_USD_GAP]: [],
};
const CODE_TEXT: Record<string, string> = {
  STORE_MONTH_RECALC_BUSY: "这家店这个月正在重算或被修改，稍后再试",
  STORE_MONTH_RECALC_TIMEOUT: "重算超过 60 秒已取消，请稍后再试或找管理员",
  STORE_MONTH_BAD_MONTH: "账单月要用当月 1 号",
  COMPANY_COST_RECALC_BUSY: "这个月的公司级费用正在重算，稍后再试",
  IDEMPOTENCY_KEY_CONFLICT: "这个请求编号已用于另一次重算，请关掉弹窗重新点「重算」",
  IDEMPOTENCY_KEY_REUSED: "这个请求编号已用过，请刷新后再操作",
  STALE_VERSION: "数据已被他人修改，请刷新",
  STAGE_ORDER: "审核顺序不对（终审前须初审，撤销先撤终审）",
  SAME_REVIEWER: "同一人不能既初审又终审",
  NOT_REVIEWABLE: "这一项不需要审核",
  ALREADY_REVOKED: "这条调整已撤销或已驳回",
  CONFIRM_REQUIRED: "批量审核 20 行以上要二次确认",
  NOT_ASSIGNABLE: "这一笔不能这样处理（只有分不出的仓储费 / 调拨费 / 评价加速器能指定商品）",
  TARGET_ITEM_UNKNOWN: "这家店这个月没有这个 ItemID（只能指定本店本月已有的商品）",
  ADJUSTMENT_EXISTS: "这一笔已经有生效中的调整，先撤销",
  MONTH_CLOSED: "该月已结账，先解锁",
  VALIDATION_ERROR: "填写不完整（原因必填）",
};
export function spErrorText(error: unknown): string {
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
