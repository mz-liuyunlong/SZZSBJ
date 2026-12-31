/**
 * 订单审核接口层（/api/finance/order-review，结算利润 V3 PR-OR）。
 * 金额后端按字符串给（amount + currency_code），这里只做显示；写操作全部走接口，页面不留本地状态。
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { backendDownload, backendRequest, BackendRequestError } from "@/api/backendApi";

const BASE = "/api/finance/order-review";
export const ROOT_KEY = ["finance-order-review"] as const;

export type ReviewStatus = "pending" | "auto" | "first_passed" | "final_passed" | "rejected";
export type LineKind = "sale" | "refund" | "mcf";
export type Reason =
  | "wfs_carrier_shipment" | "self_fulfilled" | "fixed_value" | "last_received"
  | "cost_missing" | "shipment_detail_invalid" | "owner_missing" | "cancelled_refund" | "original_cost_incomplete"
  // PR-B 新增（旧的 wfs_carrier_shipment / shipment_detail_invalid / fixed_value 全量重算后不再出现，留着给旧数据显示）
  | "cost_zero" | "fixed_value_manual" | "manual_entry" | "refund_original_missing";

export interface ApiMoney { amount: string; currency_code: string }
export interface ApiPeriod {
  store_id: string; store_name: string | null; period_key: string; report_date: string;
  period_start_date: string | null; period_end_date: string | null; bill_month: string | null;
  line_count: number; pending_count: number; auto_count: number; first_passed_count: number;
  final_passed_count: number; rejected_count: number; calc_version: number | null; calculated_at: string | null;
}
export interface ApiCostSource {
  source_kind?: string;
  kind: string; quantity?: string | null; msku?: string | null; scope_ref?: string | null;
  purchase_cny?: string | null; head_cny?: string | null; last_leg_cny?: string | null;
  reasons?: string[]; entry_id?: string | null; entry_kind?: string | null;
  shipping_list_code?: string | null; outbound_order_no?: string | null; business_number?: string | null;
  outbound_order_nos?: { no: string; status: string | null; counted: boolean }[] | null; last_leg_msku_total_cny?: string | null; last_leg_note?: string | null; scope_kind?: string | null;
  logistics_provider_name?: string | null; logistics_way?: string | null; cost_source?: string | null;
  prefill?: Record<string, string | null> | null; last_leg_prefill_cny?: string | null; note?: string | null;
  returned?: boolean;
}
export type AverageField = CostField | "commission" | "wfs_fulfillment_fee";
interface FixedValueSuggestion {
  start: string;
  end: string;
  amounts: Partial<Record<AverageField, {
    unit: ApiMoney | null; total: ApiMoney | null; sample_quantity: string;
    applicable_quantity: string; can_prefill: boolean; reason: string | null;
  }>>;
}
export interface ApiLine {
  fixed_value_suggestion?: FixedValueSuggestion | null;
  id: string; review_id: string; store_id: string; period_key: string; bill_month: string; line_key: string;
  line_kind: LineKind; fulfillment_type: "wfs" | "seller"; platform_order_no: string; order_line_no: string; purchase_order_no: string | null;
  gtin: string | null; item_id: string | null; sku: string | null; msku: string | null; owner_id: string | null;
  posted_date: string | null; order_date: string | null; quantity: string; transaction_types: string[];
  sales: ApiMoney; refund: ApiMoney; promotion: ApiMoney; commission: ApiMoney; return_fee: ApiMoney;
  tax_withheld: ApiMoney; wfs_fulfillment_fee: ApiMoney; mcf_fee: ApiMoney; settlement_amount: ApiMoney;
  purchase: ApiMoney | null; head: ApiMoney | null; last_leg: ApiMoney | null; cost_total: ApiMoney | null;
  cost_total_usd: ApiMoney | null; profit_usd: ApiMoney | null; fx_rate: string | null; fx_status: "final" | "missing";
  cost_sources: ApiCostSource[]; cost_entry_ids: string[]; reasons: Reason[]; auto_passed: boolean;
  review_status: ReviewStatus; review_reasons: string[]; first_reviewed_by: string | null; first_reviewed_at: string | null;
  final_reviewed_by: string | null; final_reviewed_at: string | null; version: number; calc_version: number;
  /** 这一期在等后台重算，成本可能还是旧的（录成本后只入队、不当场算） */
  recalc_pending?: boolean;
  /** 这一行录过 / 撤过成本、还没按它重算（PR-B 行级）：成本格先显示录入的值，初审 / 终审通过会被拦（RECALC_PENDING） */
  pending_entry?: boolean;
  /** 当前生效的订单范围录入（成本格旁「录」标记和悬停内容）；没有为空 */
  cost_entry?: ApiCellEntry | null;
  first_reviewed_by_name?: string | null; final_reviewed_by_name?: string | null;
  /** 最近一次审核动作和备注（第二批）；没审过为空 */
  last_action?: ApiReviewAction | null;
}
/** 成本格「录」标记：谁、什么时候、改的哪一项、改前三项 */
export interface ApiCellEntry {
  id: string; purchase_cny: string | null; head_cny: string | null; last_leg_cny: string | null;
  actor_id: string; actor_name?: string | null; created_at: string; field?: CostField | null;
  before?: Record<string, string | null>;
}
export type CostField = "purchase" | "head" | "last_leg";
export const COST_FIELD_TEXT: Record<CostField, string> = { purchase: "采购价", head: "头程", last_leg: "尾程" };
/** 成本格对应的订单行 / 录入字段 */
export const COST_FIELD_KEY: Record<CostField, "purchase_cny" | "head_cny" | "last_leg_cny"> = { purchase: "purchase_cny", head: "head_cny", last_leg: "last_leg_cny" };
export interface ApiLineCostResult {
  entry: ApiCellEntry; review_status: string; version: number; queued_periods: number; queued_until_resume: boolean; replayed: boolean;
}
export interface ApiReviewAction {
  stage: ReviewStage; decision: ReviewDecision; comment: string | null; actor_id: string; actor_name: string | null; acted_at: string;
}
export interface ApiLineMeta { total: number; page: number; page_size: number }
export interface ApiTransactionType { code: string; name_zh: string | null; name_en: string; category: string; translated: boolean }
export interface ApiCostEntry {
  id: string; store_id: string; msku: string; scope_ref: string; shipping_list_code: string | null; outbound_order_no: string | null; platform_order_no?: string | null;
  entry_kind: "confirm" | "override"; purchase_cny: string | null; head_cny: string | null; last_leg_cny: string | null;
  reason: string | null; status: string; version: number; actor_id: string; created_at: string;
}
export interface ApiCostEntryResult { entry: ApiCostEntry; affected_lines: number; recalculated_periods: number; queued_periods?: number; queued_until_resume?: boolean; replayed: boolean }
export interface CostEntryBatchItem {
  store_id: string;
  scope: { msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null };
  purchase_cny?: string | null; head_cny?: string | null; last_leg_cny?: string | null; reason?: string | null;
}
export interface ApiCostEntryBatchItemResult {
  index: number; ok: boolean; replayed: boolean; scope_ref: string | null; entry: ApiCostEntry | null; affected_lines: number; error_code: string | null; message: string | null;
}
export interface ApiCostEntryBatchResult { items: ApiCostEntryBatchItemResult[]; succeeded: number; failed: number; recalculated_periods: number; queued_periods?: number; queued_until_resume?: boolean; dry_run: boolean }
/** 批量 / 导入录成本一次最多多少条（后端同一上限） */
export const COST_ENTRY_BATCH_MAX = 500;
export interface ApiReviewResult { items: { review_id: string; line_key: string; ok: boolean; review_status: string; version: number; error_code: string | null; message: string | null }[]; succeeded: number; failed: number }
export interface ApiRecalcResult { items: { store_id: string; period_key: string; status: string; lines_total: number; lines_new_version: number; auto_passed: number; pending: number }[]; periods_total: number }

export type FulfillmentType = "wfs" | "seller";
export type SourceKind = "shipment" | "entry" | "fixed_value" | "last_received" | "missing";
export type SearchField = "order_no" | "item_id" | "msku" | "sku" | "document_no";
export const FULFILLMENT_TEXT: Record<FulfillmentType, string> = { wfs: "WFS", seller: "自发货" };
export const SOURCE_FILTER_TEXT: Record<SourceKind, string> = {
  shipment: "发货单", entry: "已录入", fixed_value: "固定值", last_received: "最近签收", missing: "无来源",
};
export const HAS_SOURCE_TEXT: Record<"yes" | "no", string> = { yes: "有源单", no: "无源单" };
export const SEARCH_FIELD_TEXT: Record<SearchField, string> = { order_no: "订单号（客户 / 采购）", item_id: "ItemID", msku: "MSKU", sku: "SKU", document_no: "单据号" };
/** 一次最多搜多少个值（批量搜索走 POST 请求体，后端同一上限） */
export const SEARCH_MAX = 1000;

export interface LineFilters {
  /** 期 = 店铺 + 期编号（期编号只在店铺内唯一），值为 periodValue(店铺, 期编号) */
  periods: string[]; storeIds: string[]; statuses: ReviewStatus[]; reasons: Reason[]; transactionTypes: string[];
  lineKinds: LineKind[]; fulfillmentTypes: FulfillmentType[]; sourceKinds: SourceKind[]; hasSource?: "yes" | "no";
  searchField: SearchField; searchValues: string[];
  sortBy: string; sortOrder: "asc" | "desc"; page: number; pageSize: number;
}

export const DEFAULT_FILTERS: LineFilters = {
  periods: [], storeIds: [], statuses: [], reasons: [], transactionTypes: [], lineKinds: [],
  fulfillmentTypes: [], sourceKinds: [], hasSource: undefined, searchField: "order_no", searchValues: [],
  sortBy: "posted_date", sortOrder: "desc", page: 1, pageSize: 200,
};
/** 每页条数（Rocky 2026-12-08：只给 20 / 50 / 100 / 200，默认 200；后端每页上限 200） */
export const PAGE_SIZE_OPTIONS = ["20", "50", "100", "200"];

/** 搜索框 / 批量粘贴：按空白、逗号、分号拆开，去空、去重，保持原顺序 */
export const splitSearch = (text: string): string[] =>
  Array.from(new Set(text.split(/[\s,，;；]+/).map((v) => v.trim()).filter(Boolean)));

/** 期选项的值：店铺 ID + 期编号（期编号只在店铺内唯一，PR #387 终审 P2） */
export const periodValue = (storeId: string, periodKey: string) => `${storeId}|${periodKey}`;
export const parsePeriod = (value: string) => {
  const at = value.indexOf("|");
  return { store_id: value.slice(0, at), period_key: value.slice(at + 1) };
};

/** 订单行查询的请求体（POST /lines/query，只读）：批量搜索的值放请求体，不受查询串长度限制 */
export function lineBody(filters: LineFilters) {
  const many = filters.searchValues.length > 1;
  return {
    periods: filters.periods.map(parsePeriod),
    store_ids: filters.storeIds,
    statuses: filters.statuses,
    reasons: filters.reasons,
    transaction_types: filters.transactionTypes,
    line_kinds: filters.lineKinds,
    fulfillment_types: filters.fulfillmentTypes,
    source_kinds: filters.sourceKinds,
    has_source: filters.hasSource ?? null,
    // 一个值模糊匹配，多个值（批量粘贴）精确匹配
    search_field: filters.searchValues.length ? filters.searchField : null,
    search_values: filters.searchValues,
    search_exact: many,
    sort_by: filters.sortBy,
    sort_order: filters.sortOrder,
    page: filters.page,
    page_size: filters.pageSize,
  };
}

/**
 * 导出的请求体：同查询的筛选和排序，不分页（后端一次最多 5 万行）；
 * columns = 列设置里选中的列（按页面顺序），只导这些列（Rocky 2026-12-08）
 */
export function exportBody(filters: LineFilters, columns?: string[]) {
  const body: Record<string, unknown> = { ...lineBody(filters) };
  delete body.page;
  delete body.page_size;
  if (columns?.length) body.columns = columns;
  return body;
}
export const EXPORT_MAX = 50_000;
/** 导出 Excel：后端按当前筛选、排序和所选列生成 .xlsx，文件名后端给（含时间和行数） */
export const exportLines = (filters: LineFilters, columns?: string[]) =>
  backendDownload(`${BASE}/lines/export`, "订单审核.xlsx", {
    method: "POST", body: JSON.stringify(exportBody(filters, columns)), headers: { "Content-Type": "application/json" },
  });

// 仅读取请求可随筛选切换取消。审核、录成本和导出不共用这个超时。
function readSignal(signal: AbortSignal) {
  return AbortSignal.any([signal, AbortSignal.timeout(45_000)]);
}

export function usePeriods() {
  return useQuery({
    queryKey: [...ROOT_KEY, "periods"],
    queryFn: async ({ signal }) => (await backendRequest<{ items: ApiPeriod[] }>(`${BASE}/periods`, { signal: readSignal(signal) })).data.items,
    retry: false,
  });
}

export function useLines(filters: LineFilters) {
  const body = lineBody(filters);
  return useQuery({
    queryKey: [...ROOT_KEY, "lines", body],
    queryFn: async ({ signal }) => {
      const envelope = await backendRequest<{ items: ApiLine[] }, ApiLineMeta>(`${BASE}/lines/query`, {
        signal: readSignal(signal),
        method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json" },
      });
      return { items: envelope.data.items, total: envelope.meta?.total ?? envelope.data.items.length };
    },
    // 不保留上一轮数据占位：换筛选 / 翻页后新数据回来前显示加载中，不把上一轮的行当作当前结果（同 PR #383 审核 P2）
    retry: false,
  });
}

export function useTransactionTypes() {
  return useQuery({
    queryKey: [...ROOT_KEY, "transaction-types"],
    queryFn: async ({ signal }) => (await backendRequest<{ items: ApiTransactionType[] }>(`${BASE}/transaction-types`, { signal: readSignal(signal) })).data.items,
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
}

export function useOrderReviewRefresh() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: ROOT_KEY });
}

const post = async <T,>(path: string, body: unknown, headers?: Record<string, string>) =>
  (await backendRequest<T>(path, { method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json", ...headers } })).data;

export interface CostEntryInput {
  store_id: string;
  scope: { msku: string; shipping_list_code?: string | null; outbound_order_no?: string | null; platform_order_no?: string | null };
  entry_kind: "confirm" | "override";
  purchase_cny?: string | null; head_cny?: string | null; last_leg_cny?: string | null; reason?: string | null;
}
export const postCostEntry = (input: CostEntryInput, idempotencyKey: string) =>
  post<ApiCostEntryResult>(`${BASE}/cost-entries`, input, { "Idempotency-Key": idempotencyKey });
/** 批量 / 导入录成本：一律按修正；原因可不填（不填后端记「人工修正（未填原因）」）；dryRun 只校验不写（导入预览） */
export const postCostEntries = (items: CostEntryBatchItem[], reason: string, dryRun: boolean, idempotencyKey: string) =>
  post<ApiCostEntryBatchResult>(`${BASE}/cost-entries/batch`, { items, entry_kind: "override", reason: reason.trim() || null, dry_run: dryRun }, { "Idempotency-Key": idempotencyKey });
/**
 * 成本格直接录入（PR-B，Rocky 2026-12-09）：改一行的一项，按订单录；只入队、不当场重算。
 * expectedEntryId = 页面看到的当前生效订单录入（没有为 null），对不上后端 409 STALE_ENTRY
 */
export const putLineCost = async (lineKey: string, field: CostField, value: string, expectedEntryId: string | null, idempotencyKey: string) =>
  (await backendRequest<ApiLineCostResult>(`${BASE}/lines/${encodeURIComponent(lineKey)}/cost`, {
    method: "PUT", body: JSON.stringify({ field, value, expected_entry_id: expectedEntryId }),
    headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
  })).data;
/** 一行的成本修改历史（Rocky 2026-12-11：要看完整历史，不只最后一次）：新的在前，含被替换 / 撤销的 */
export interface ApiCostHistoryItem {
  id: string; scope_ref: string; scope_kind: string; purchase_cny: string | null; head_cny: string | null; last_leg_cny: string | null;
  field?: CostField | null; before?: Record<string, string | null>; reason: string | null; status: string;
  actor_id: string; actor_name?: string | null; created_at: string; replaces_entry_id?: string | null;
  revoked_by?: string | null; revoked_by_name?: string | null; revoked_at?: string | null; revoke_reason?: string | null;
}
interface CostReference {
  source: "history" | "order" | "none" | "unavailable";
  basis: string;
  purchase: ApiMoney | null;
  head: ApiMoney | null;
}
export const getMissingReference = async (id: string) =>
  (await backendRequest<CostReference>(`${BASE}/lines/${encodeURIComponent(id)}/missing-reference`)).data;
export const getLineCostHistory = async (lineKey: string) =>
  (await backendRequest<{ items: ApiCostHistoryItem[] }>(`${BASE}/lines/${encodeURIComponent(lineKey)}/cost-history`)).data.items;
export const getCostEntry = async (entryId: string) => (await backendRequest<ApiCostEntry>(`${BASE}/cost-entries/${entryId}`)).data;
export const revokeCostEntry = (entryId: string, reason: string, expectedVersion: number) =>
  post<ApiCostEntryResult>(`${BASE}/cost-entries/${entryId}/revoke`, { reason, expected_version: expectedVersion }, { "Idempotency-Key": crypto.randomUUID() });
/** ≥ 20 行时后端要 confirm_token（PRP §5），前端二次确认后带固定值 */
export const BATCH_CONFIRM_THRESHOLD = 20;
export const BATCH_CONFIRM_TOKEN = "CONFIRM_BATCH_REVIEW";
export type ReviewStage = "first" | "final";
export type ReviewDecision = "pass" | "reject" | "revert";
/** 一次批量审核的内容（选中行 + 阶段 + 动作 + 意见），和后端幂等校验的口径一致 */
export const reviewSignature = (reviewIds: string[], stage: ReviewStage, decision: ReviewDecision, comment?: string) =>
  JSON.stringify([[...reviewIds].sort(), stage, decision, (comment ?? "").trim()]);
/**
 * 批量审核的请求编号：同一内容在成功前一直复用（超时 / 失败后重试是同一个编号，后端返回第一次的结果）；
 * 成功后、或者选中行 / 动作 / 意见变了，才换新编号。
 */
export class ReviewRequestKey {
  private current: { signature: string; key: string } | null = null;
  private readonly newKey: () => string;
  constructor(newKey: () => string = () => crypto.randomUUID()) {
    this.newKey = newKey;
  }
  take(signature: string): string {
    if (!this.current || this.current.signature !== signature) this.current = { signature, key: this.newKey() };
    return this.current.key;
  }
  done(): void {
    this.current = null;
  }
}
export const postReview = (
  reviewIds: string[], stage: ReviewStage, decision: ReviewDecision, comment: string | undefined, confirmed: boolean, idempotencyKey: string,
) =>
  post<ApiReviewResult>(
    `${BASE}/review`,
    { review_ids: reviewIds, stage, decision, comment: comment ?? null, confirm_token: confirmed ? BATCH_CONFIRM_TOKEN : null },
    { "Idempotency-Key": idempotencyKey },
  );
export const postRecalc = (storeIds: string[], periodKeys: string[]) =>
  post<ApiRecalcResult>(`${BASE}/recalc`, { store_ids: storeIds, period_keys: periodKeys });

/** 自动重算暂停 / 恢复（重算修复 P0，迁移 0115 种子是暂停）+ 队列统计 */
export interface ApiRecalcControl {
  paused: boolean; paused_by: string | null; paused_at: string | null; reason: string | null;
  queued: number; running: number; failed: number; oldest_requested_at: string | null; replayed?: boolean;
}
export const getRecalcControl = async () => (await backendRequest<ApiRecalcControl>(`${BASE}/recalc-control`)).data;
export const postRecalcControl = (action: "pause" | "resume", idempotencyKey: string) =>
  post<ApiRecalcControl>(`${BASE}/recalc-control`, { action, reason: null }, { "Idempotency-Key": idempotencyKey });

const CODE_TEXT: Record<string, string> = {
  MONTH_CLOSED: "该月已结账，先解锁",
  STALE_VERSION: "数据已被他人修改，请刷新",
  STAGE_ORDER: "审核顺序不对（终审前须初审）",
  SAME_REVIEWER: "同一人不能既初审又终审",
  COST_MISSING: "先录成本再审核",
  COST_ENTRY_EXISTS: "这个范围已有未撤销的录入，先撤销再录",
  ALREADY_REVOKED: "这条录入已经撤销",
  ALREADY_PASSED: "自动通过的行不需要审核",
  CONFIRM_REQUIRED: "批量审核 20 行以上要二次确认",
  IDEMPOTENCY_KEY_REUSED: "这个请求已处理过或正在处理，请刷新后查看结果",
  LINE_NOT_IN_BILL: "这一行已不在账单里，审核结果已保留，不能再审",
  VALIDATION_ERROR: "填写的内容不符合要求",
  NOT_FOUND: "没有这条数据",
  EXPORT_TOO_LARGE: "超过 5 万行，请先缩小筛选再导出",
  SCOPE_UNUSED: "没有订单行用到这个范围，请核对店铺、MSKU 和单号",
  REVIEWED_LOCKED: "这一单有已审核的行（含其他期的退款行），先退回再改",
  STALE_ENTRY: "这一格已被别人改过，请刷新后再改",
  COST_ZERO: "采购价 / 头程为 0 或没有成本，先录成本再审核",
  RECALC_PENDING: "录过成本、还没重算完，稍后再审",
  MSKU_MISSING: "这一行没有 MSKU，先补 Listing 映射",
  MULTI_MSKU: "这一行有多个 MSKU，不能在成本格里录",
};

export function errorText(error: unknown): string {
  if (!(error instanceof BackendRequestError)) return "操作失败，请稍后重试";
  if (error.kind === "timeout") return "读取超时，请检查网络后重试";
  const code = error.code && CODE_TEXT[error.code];
  const tail = error.requestId ? `（request_id ${error.requestId}）` : "";
  if (code) return `${code}${tail}`;
  if (error.status === 401) return "登录已过期，请重新登录";
  if (error.status === 403) return "没有这个操作的权限（录成本 / 初审 / 终审 / 重算分开授权）";
  if (error.status === 422) return `填写的内容不符合要求${tail}`;
  return `操作失败，请稍后重试${tail}`;
}

export const isForbidden = (error: unknown) => error instanceof BackendRequestError && error.status === 403;

export const STATUS_TEXT: Record<ReviewStatus, { text: string; color: string }> = {
  pending: { text: "待审", color: "orange" },
  auto: { text: "自动通过", color: "green" },
  first_passed: { text: "初审通过", color: "blue" },
  final_passed: { text: "终审通过", color: "green" },
  rejected: { text: "退回", color: "red" },
};
export const REASON_TEXT: Record<Reason, string> = {
  wfs_carrier_shipment: "WFS 承运货件（确认头程）",
  self_fulfilled: "自发货（采购价、头程、尾程）",
  fixed_value: "成本来源 = 固定值",
  last_received: "成本来源 = 最近签收成本",
  cost_missing: "没有成本来源",
  shipment_detail_invalid: "发货单明细不完整",
  owner_missing: "商品无负责人",
  cancelled_refund: "同期卖出又取消（确认无成本）",
  original_cost_incomplete: "退货原订单成本不全（货本留空）",
  refund_original_missing: "退货找不到原销售行（待处理）",
  cost_zero: "采购价 / 头程为 0（需补录）",
  fixed_value_manual: "固定值，需人工录成本",
  manual_entry: "人工录成本，待审",
};
/** 待审原因下拉只列现在还会出现的原因（旧原因全量重算后消失，但旧数据照样能显示文字）。
 *  2026-12-12 起退款行一律按 0、不冲回：「退货原订单成本不全」「退货找不到原销售行」不再出现。 */
export const REASON_FILTER: Reason[] = [
  "cost_zero", "fixed_value_manual", "last_received", "cost_missing", "manual_entry", "self_fulfilled", "cancelled_refund",
];
/** 自发货尾程留空的原因（cost_sources[].last_leg_note） */
export const LAST_LEG_NOTE_TEXT: Record<string, string> = {
  outbound_status_unverified: "出库单状态待核实",
  outbound_count_missing: "出库单缺件数",
  apportion_freight_missing: "出库单缺分摊运费",
  freight_currency_unconverted: "运费币种无法折算",
  msku_not_in_outbound: "出库单里没有本 MSKU（或都已截单 / 作废）",
  msku_missing: "缺 MSKU",
};
export const KIND_TEXT: Record<LineKind, string> = { sale: "销售", refund: "退款", mcf: "MCF" };
/** 审核行上的差异提示（不是订单行的待审原因）：已初审 / 终审后计算值变了 */
export const CHANGED_AFTER_REVIEW = "changed_after_review";
export const PERMISSIONS = {
  view: "page:finance:order-review:view",
  costEntry: "action:finance:order-review:cost-entry",
  review1: "action:finance:order-review:review1",
  review2: "action:finance:order-review:review2",
  recalc: "action:finance:order-review:recalc",
} as const;
export const SOURCE_KIND_TEXT: Record<string, string> = {
  shipment: "发货单", entry: "人工录入", fixed_value: "固定值", last_received: "最近签收", missing: "无来源",
  outbound: "出库单", refund: "退款冲回", cancelled_refund: "取消退款",
};

export const n = (value: ApiMoney | null | undefined): number | null => (value ? Number(value.amount) : null);
