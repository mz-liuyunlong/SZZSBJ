import { ITS_FEE_NAME } from "../walmartFeeNames";
/**
 * 结算利润 SP-2 接口层：店铺级项目审核、指定商品 / 改按销售额分 / 备注、调整记录（方案 SP-2 v2）。
 * 写接口都带 Idempotency-Key：每次点按钮生成新编号（同一个编号 = 同一次请求）。
 */
import { useQuery } from "@tanstack/react-query";
import { backendRequest } from "@/api/backendApi";
import { SP_ROOT_KEY } from "./settlementProfitApi";

const BASE = "/api/finance/settlement-profit";

export interface ApiLastAction { stage: string; decision: string; actor_id: string; acted_at: string; comment: string | null }
export interface ApiStoreItem {
  id: string; store_id: string; store_name: string | null; bill_month: string; period_key: string | null; source_kind: string; source_ref: string; line_key: string;
  transaction_type: string | null; amount_usd: string; allocation_method: string | null; allocation: Record<string, string>; assign_status: string; review_status: string;
  needs_review: boolean; reasons: string[]; notes: string[]; version: number; last_action: ApiLastAction | null; active_adjustment_id: string | null;
}
export interface ApiAdjustment {
  id: string; store_id: string; bill_month: string; period_key: string | null; line_key: string; kind: string; target_item_id: string | null; action: string | null;
  note: string | null; reason: string; status: string; review_status: string; version: number; actor_id: string; created_at: string;
  revoked_by: string | null; revoked_at: string | null; revoke_reason: string | null; last_action: ApiLastAction | null;
}
export interface ApiReviewResult { items: { id: string; ok: boolean; review_status: string; version: number; error_code: string | null; message: string | null }[]; succeeded: number; failed: number }
export type ReviewTarget = "store-items" | "adjustments";
export type Stage = "first" | "final";
export type Decision = "pass" | "reject" | "revert";

const qs = (params: Record<string, string | number | undefined>) => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== "") search.set(key, String(value));
  return search.toString() ? `?${search.toString()}` : "";
};
const key = () => ({ "Idempotency-Key": crypto.randomUUID() });

export function useStoreItems(filter: { bill_month: string; store_id?: string; review_status?: string; assign_status?: string }) {
  return useQuery({
    queryKey: [...SP_ROOT_KEY, "store-items", filter],
    queryFn: async () => (await backendRequest<{ items: ApiStoreItem[]; total: number }>(`${BASE}/store-items${qs({ ...filter, page_size: 200 })}`)).data,
    retry: false,
  });
}
export function useAdjustments(filter: { bill_month: string; store_id?: string }, enabled: boolean) {
  return useQuery({
    queryKey: [...SP_ROOT_KEY, "adjustments", filter],
    queryFn: async () => (await backendRequest<{ items: ApiAdjustment[] }>(`${BASE}/adjustments${qs(filter)}`)).data.items,
    enabled,
    retry: false,
  });
}

export const BATCH_CONFIRM_THRESHOLD = 20;
/** 审核的一行：带上列表里这一行当前的版本，后端逐行比对，不一致这一行 STALE_VERSION */
export interface ReviewRef { id: string; expected_version: number }
/** 批量审核。≥ 20 行必须先在页面上让用户确认，确认过才传 confirmed = true 带上二次确认 token（后端没有 token 就拒绝） */
export const reviewRows = async (target: ReviewTarget, refs: ReviewRef[], stage: Stage, decision: Decision, comment?: string, confirmed = false) =>
  (await backendRequest<ApiReviewResult>(`${BASE}/${target}/review`, {
    method: "POST",
    body: JSON.stringify({ items: refs, stage, decision, comment: comment || null, confirm_token: confirmed && refs.length >= BATCH_CONFIRM_THRESHOLD ? "CONFIRM_BATCH_REVIEW" : null }),
    headers: key(),
  })).data;
/** 结果里因为数据已变化（版本不对）没审成的行数 */
export const staleCount = (result: ApiReviewResult) => result.items.filter((i) => i.error_code === "STALE_VERSION").length;

export interface AdjustmentInput { store_item_id: string; kind: "assign_item" | "note"; target_item_id?: string; action?: "sales_weight"; note?: string; reason: string; expected_version: number }
export const createAdjustment = async (input: AdjustmentInput) =>
  (await backendRequest<{ adjustment: ApiAdjustment; store_item_version: number | null; recalc_status: string; replayed: boolean }>(`${BASE}/adjustments`, {
    method: "POST", body: JSON.stringify(input), headers: key(),
  })).data;
export const revokeAdjustment = async (id: string, reason: string, expectedVersion: number) =>
  (await backendRequest<{ adjustment: ApiAdjustment }>(`${BASE}/adjustments/${id}/revoke`, {
    method: "POST", body: JSON.stringify({ reason, expected_version: expectedVersion }), headers: key(),
  })).data;

/** 店铺级项目「说明」里的原因码中文（审核后数据有变另用标签显示） */
export const REASON_TEXT: Record<string, string> = { price_missing: "缺售价", not_in_bill: "不在账单里（已审结果保留）", auto_available: "数据已到齐，可改为自动分摊" };
/** 店铺级项目种类的中文名 */
export const KIND_TEXT: Record<string, string> = {
  review_accelerator: "评价加速器", discount_back: "WFS 费用返还", transfer_fee: ITS_FEE_NAME, mcf: "多渠道配送费（无订单号）", storage_fee: "仓储费",
  other_wfs_service: "其他 WFS 服务费（未分到商品）", unassigned_bill: "待指定（来自账单）", unassigned_wfs: "待指定（来自 WFS 费用表）",
};
export const REVIEW_TEXT: Record<string, string> = {
  pending: "待初审", pending_first: "待初审", first_passed: "待终审", final_passed: "终审通过", rejected: "已退回", auto: "不审", revoked: "已失效",
};
export const ASSIGN_TEXT: Record<string, string> = { assigned: "已分到商品", pending: "待指定", not_applicable: "—" };
/** 能指定商品的待指定：分不出的仓储费 / ITS调拨费 / 评价加速器（没见过的账单类型要先补对照表） */
export const ASSIGNABLE = new Set(["storage_fee", "transfer_fee", "review_accelerator"]);
export const canAssign = (row: ApiStoreItem) => row.source_kind === "unassigned_bill" && row.assign_status === "pending" && ASSIGNABLE.has(row.transaction_type ?? "") && !row.active_adjustment_id;
export const canSalesWeight = (row: ApiStoreItem) => canAssign(row) && row.transaction_type === "review_accelerator" && row.reasons.includes("price_missing");
/** 审核按钮该用哪一道：已终审的撤销 / 退回走终审，其余走初审 */
export const revertStage = (status: string): Stage => (status === "final_passed" ? "final" : "first");
