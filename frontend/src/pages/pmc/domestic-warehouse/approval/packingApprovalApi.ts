/** Governed local packing API; no browser calls to provider endpoints. */
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import type { PackingApprovalFilters } from "./packingApprovalTypes";
export interface ApprovalCandidate {
  review_reason?: string | null;
  id: string; candidate_version: string; source_account_ref: string; warehouse_id: string; warehouse_name?: string | null;
  publication_id: string; board_id: string; inbound_order_sn: string; sku: string; product_name: string | null;
  store_id: string | null; store_name: string | null; item_id: string | null; gtin: string | null; msku: string | null;
  purchase_order_sns: string[]; draft_nos?: string[]; arrival_purchased: number | null; arrival_received: number | null; arrival_pending: number | null;
  arrival_status: "full" | "partial" | "none" | "unknown"; candidate_created_on: string | null; overdue: boolean | null;
  split_arrival?: boolean | null; arrival_batch_count?: number | null; arrival_batch_index?: number | null;
  arrival_source_refs?: string[];
  quantity_suggestion?: { rule: "single" | "plan_ratio" | "manual"; plan_weights: Record<string, number>; box_pcs: number | null; tail_quantity: number | null; notes: string[]; source_refs: string[] } | null;
  stock_balance: number | null; available_quantity: number | null; default_quantity: number | null;
  can_approve: boolean; blocked_reasons: string[]; source_observed_at: string;
  origin?: "automatic" | "manual"; manual_reason?: string | null; source_store_id?: string | null; manual_customs?: "default" | "declare" | "skip" | null; manual_rwh?: string | null; pk?: string | null;
  customs_default?: boolean; customs_default_src?: "default" | "product_remark" | "purchase_remark" | "purchase_order"; customs_proof?: { value: boolean; source: string; rule: string; field: string | null; remark: string | null; ref: string | null; observed_at: string | null } | null; waiting_days?: number | null; history_complete?: boolean;
  edit_draft_pending?: boolean;
  edit_draft_stale?: boolean;
  /** Saved split of one packing slip into several targets; empty when not split. */
  split_lines?: SplitLine[];
}
export interface SplitLine { store_id: string; store_name: string | null; item_id: string; gtin: string | null; msku: string | null; listing_version: string; qty: number }
export interface PackingOrder {
  id: string; candidate_id: string; pk: string | null; status: "approved" | "rejected" | "voided"; qty: number | null;
  version: number; is_test: boolean; customs_value: boolean | null; customs_src: string; rwh: string | null;
  actor_uid: string; note: string | null; created_at: string; snapshot: ApprovalCandidate;
  source_snapshot?: ApprovalCandidate | null;
  voided_at?: string | null; void_note?: string | null;
  /** All PKs created by this approval, in line order (one entry when not split). */
  split_pks?: string[];
}
export interface PackingSummary { pending: number; overdue: number; blocked: number; approved: number; rejected: number }
export interface PackingEvent { id: string; event_kind: string; actor_uid: string; order_version: number; occurred_at: string; note: string | null }
export type DecisionKind = "approve" | "reject";
export interface DecisionPayload {
  source_account_ref: string; warehouse_id: string; candidate_version: string; idempotency_key: string;
  qty?: number; customs?: "default" | "declare" | "skip"; rwh?: string; note?: string;
  target_store_id?: string; target_item_id?: string; listing_version?: string; edit_reason?: string;
}
const prefix = "/api/pmc/domestic/packing-approval";
export function approvalQuery(filters: PackingApprovalFilters, page?: number, pageSize?: number) {
  const q = new URLSearchParams();
  filters.storeIds.forEach((v) => q.append("store_id", v));
  q.set("overdue", filters.overdue); q.set("arrival", filters.arrival); q.set("keyword", filters.search);
  q.set("split_arrival", filters.splitArrival ?? "all");
  if (filters.createdFrom) q.set("created_from", filters.createdFrom);
  if (filters.createdTo) q.set("created_to", filters.createdTo);
  if (page !== undefined) { q.set("page", String(page)); q.set("page_size", String(pageSize ?? 50)); q.set("sort", filters.sort); }
  return q;
}
export const listApprovalCandidates = (f: PackingApprovalFilters, page: number, size: number, signal?: AbortSignal) => backendRequest<{ items: ApprovalCandidate[]; total: number }>(`${prefix}/pending?${approvalQuery(f, page, size)}`, { signal });
export const getApprovalSummary = (f: PackingApprovalFilters, signal?: AbortSignal) => backendRequest<PackingSummary>(`${prefix}/pending/summary?${approvalQuery(f)}`, { signal });
export const getApprovalOptions = (signal?: AbortSignal) => backendRequest<{ stores: { value: string; label: string }[] }>(`${prefix}/filter-options`, { signal });
export const listPackingOrders = (f: PackingApprovalFilters, page: number, signal?: AbortSignal, returnedOnly = false) => backendRequest<{ items: PackingOrder[]; total: number }>(`${prefix}/orders?${approvalQuery(f, page, 20)}${returnedOnly ? "&returned_only=true" : ""}`, { signal });
export const getPackingEvents = (id: string, signal?: AbortSignal) => backendRequest<{ items: PackingEvent[] }>(`${prefix}/orders/${encodeURIComponent(id)}/events`, { signal });
export const decidePacking = (id: string, kind: DecisionKind, body: DecisionPayload) => backendRequest<PackingOrder>(`${prefix}/pending/${encodeURIComponent(id)}/${kind}`, { method: "POST", body: JSON.stringify(body) });
const reasons: Record<string, string> = {
  WFS_BOXES_OCCUPIED: "请先取消占用这些箱子的货件并等待平台确认", FEE_APPROVED_LOCKED: "打包费已审核，请先处理费用审核",
  ORDER_VERSION_CHANGED: "打包单已变化，请刷新重试", ORDER_STATE_CHANGED: "当前状态不能修改，请刷新",
  STORE_UNKNOWN: "店铺归属未知", ELIGIBLE_LISTING_MISSING: "未找到对应商品，请核对店铺和 ItemID", WFS_NOT_CONVERTED: "该 ItemID 是卖家自发货，需转为 WFS 或 WFS Eligible 才能打包",
  GTIN_INVALID: "GTIN缺失或格式无效", MSKU_MISSING: "MSKU缺失", STOCK_PROOF_UNKNOWN: "良品或锁定量未知", STOCK_FULLY_ALLOCATED: "可用库存已分配完", EDIT_DRAFT_STALE: "来源已变化，请重新打开修改并保存",
  EDIT_REASON_REQUIRED: "修改原因必填", SKU_MISMATCH: "该 ItemID 在 Listing 管理里属于其他 SKU，不能用于本打包单", SPLIT_LINES_DUPLICATE: "拆单的店铺 / ItemID 不能重复",
  SPLIT_QTY_MISMATCH: "审批数量与拆单合计不一致，请重新打开修改并保存", CROSS_STORE_PROOF_MISSING: "可用库存未知，不能改到其他店铺", LISTING_MISSING_OR_AMBIGUOUS: "Listing 管理里找不到该店铺 / ItemID，或不唯一",
  LISTING_CHANGED: "Listing 已变化，请重新搜索选择",
};
export const approvalBlockedText = (codes: string[]) => codes.map((code) => reasons[code] ?? code).join("；");
export function approvalErrorText(error: unknown) {
  if (error instanceof BackendRequestError) {
    if (error.code && reasons[error.code]) return reasons[error.code];
    if (error.code === "OPERATOR_NOT_ALLOWED") return "国内仓打包单目前只能由吴贤玲提交";
    if (error.status === 401) return "登录已失效，请重新登录";
    if (error.status === 403) return "没有审批权限、数据范围，或当前连接不允许本地审批";
    if (error.status === 409) return "审批状态、库存或来源已变化；请刷新后核对。重试不会重复生成打包单。";
    if (error.status === 422) return "请检查备货数量、驳回原因及筛选日期";
  }
  return "打包审批服务请求失败，请重试；未确认成功前请勿重复创建其他审批。";
}

export interface ListingChoice { store_id: string; store_name: string | null; item_id: string; gtin: string | null; msku: string | null; listing_version: string; cross_store: boolean; local_sku?: string | null; sku_mismatch?: boolean }
/** Option label in the target-Listing select; flags cross-store and a differing local SKU. */
export const listingChoiceLabel = (r: ListingChoice) =>
  `${r.store_name ?? r.store_id} / ${r.item_id}${r.cross_store ? "（跨店铺）" : ""}${r.sku_mismatch ? "（SKU 不一致）" : ""}`;
/** Why a flagged Listing cannot be chosen (owner decision 2026-11-02: never a target). */
export const listingSkuMismatchText = (r: ListingChoice, sku: string | null | undefined) =>
  `该 ItemID 在 Listing 管理里的本地 SKU 是 ${r.local_sku ?? "—"}，不是本行 SKU ${sku ?? "—"}，不能用于本打包单；如确属本 SKU，请先在 Listing 管理更正本地 SKU。`;
export interface PackingEditOptions { candidate: ApprovalCandidate; listings: ListingChoice[]; cross_store_proof_available: boolean }
export const getPackingEditOptions = (row: ApprovalCandidate, signal?: AbortSignal) => backendRequest<PackingEditOptions>(`${prefix}/pending/${encodeURIComponent(row.id)}/edit-options?${new URLSearchParams({ source_account_ref: row.source_account_ref })}`, { signal });

/** One Listing found by ItemID search; unusable hits are returned so the UI can explain why. */
export interface ListingHit {
  store_id: string; store_name: string | null; item_id: string; gtin: string | null; msku: string | null; local_sku: string | null;
  listing_version: string; cross_store: boolean; wfs_converted: boolean; usable: boolean; blocked_reasons: string[];
}
export const searchPackingListings = (row: ApprovalCandidate, itemId: string, signal?: AbortSignal) => backendRequest<{ items: ListingHit[] }>(`${prefix}/pending/${encodeURIComponent(row.id)}/listing-search?${new URLSearchParams({ source_account_ref: row.source_account_ref, item_id: itemId })}`, { signal });

export interface EditDraftLine { target_store_id: string; target_item_id: string; listing_version: string; qty: number }
export interface EditDraftPayload {
  source_account_ref: string;
  warehouse_id: string;
  candidate_version: string;
  lines: EditDraftLine[];
  customs: "default" | "declare" | "skip";
  edit_reason: string;
}
export const savePendingEdit = (candidateId: string, body: EditDraftPayload) =>
  backendRequest<{ candidate_id: string; edit_draft_pending: boolean; snapshot: ApprovalCandidate }>(
    `${prefix}/pending/${encodeURIComponent(candidateId)}/draft`,
    { method: "PUT", body: JSON.stringify(body) },
  );

export interface ManualPackingPayload { source_account_ref: string; warehouse_id: "16168"; board_id: string; source_version: string; target_store_id: string; target_item_id: string; listing_version: string; qty: number; customs: "default" | "declare" | "skip"; rwh?: string; reason: string; idempotency_key: string }
export const listManualPackingSources = (keyword: string, signal?: AbortSignal) => backendRequest<{ items: ApprovalCandidate[]; total: number }>(`${prefix}/manual/sources?${new URLSearchParams({ keyword, page: "1", page_size: "50" })}`, { signal });
export const getManualPackingOptions = (row: ApprovalCandidate, signal?: AbortSignal) => backendRequest<PackingEditOptions>(`${prefix}/manual/${encodeURIComponent(row.board_id)}/options?${new URLSearchParams({ source_account_ref: row.source_account_ref })}`, { signal });
export const submitManualPacking = (body: ManualPackingPayload) => backendRequest<{ id: string; status: "pending" }>(`${prefix}/manual`, { method: "POST", body: JSON.stringify(body) });

export interface ReviewTarget { store_id: string; store_name?: string | null; item_id: string; msku?: string | null; gtin: string; listing_version: string }
export const reviewTargets = (id: string, signal: AbortSignal) =>
  backendRequest<ReviewTarget[]>(prefix + "/orders/" + encodeURIComponent(id) + "/targets", { signal });
export const submitReview = (id: string, action: "return" | "reapprove" | "switch", body: Record<string, unknown>) =>
  backendRequest<PackingOrder>(prefix + "/orders/" + encodeURIComponent(id) + "/" + action, { method: "POST", body: JSON.stringify(body) });
