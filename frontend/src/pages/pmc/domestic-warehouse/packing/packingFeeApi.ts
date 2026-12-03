/** 打包费审核页（Rocky 2026-11-05）：中台核对每单打包费，可改审核后金额（须写原因），审核通过后冻结。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { backendRequest } from "@/api/backendApi";
import { warehousePrefix } from "./packingWarehouseApi";

export type FeeState = "pending" | "approved";
export type FeeFlag = "unpriced" | "adjusted" | "estimated";
export interface FeeFilters { month: string; storeId?: string; state?: FeeState; flag?: FeeFlag; keyword: string }
export interface FeeAmounts { material_fee: string | null; labor_fee: string | null; total: string | null }
export interface FeeLine { line_no: number; packaging_mode: string; size: string; boxes: number; units_per_box: number; carton_spec: string | null; carton_price: string | null; bag_spec: string | null; bag_price: string | null; bags_per_box: number; material_fee: string | null }
export interface FeeRow {
  order_id: string; source_account_ref: string; pk: string; sku: string; product_name: string | null; store_id: string | null; store_name: string | null;
  completed_at: string; completed_date: string; box_set_version: number; boxes: number; packed_units: number; lines: FeeLine[];
  labor_unit_price: string | null; labor_rate_month: string | null; labor_estimated: boolean; priced_on: string; missing: string[];
  system: FeeAmounts; reviewed: FeeAmounts; frozen: boolean; adjusted: boolean; adjusted_material_fee: string | null; adjusted_labor_fee: string | null;
  adjust_reason: string | null; note: string | null; state: FeeState; stale: boolean; reviewed_by: string | null; reviewed_at: string | null; updated_by: string | null;
  can_approve: boolean; approve_blocked: string[];
}
export interface FeeSummary { orders: number; packed_units: number; system_total: string; reviewed_total: string; pending: number; approved: number; unpriced: number; adjusted: number; estimated_blocked: number }
export interface FeeList { month: string; items: FeeRow[]; total: number; summary: FeeSummary; can_edit: boolean; can_review: boolean }
export interface FeeEvent { id: string; action: "edit" | "approve" | "return"; before: Record<string, unknown> | null; after: Record<string, unknown>; reason: string | null; actor: string; actor_name: string; created_at: string }
export interface FeeEditBody { box_set_version: number; adjusted_material_fee: number | null; adjusted_labor_fee: number | null; note: string | null; reason: string }

const base = `${warehousePrefix}/fees`;
const post = <T,>(path: string, body: unknown) => backendRequest<T>(`${base}${path}`, { method: "POST", body: JSON.stringify(body) });
export function feeQuery(f: FeeFilters, page: number, size: number) {
  const q = new URLSearchParams({ month: f.month, keyword: f.keyword, page: String(page), page_size: String(size) });
  if (f.storeId) q.set("store_id", f.storeId);
  if (f.state) q.set("state", f.state);
  if (f.flag) q.set("flag", f.flag);
  return q;
}
export const listFees = (f: FeeFilters, page: number, size: number, signal?: AbortSignal) => backendRequest<FeeList>(`${base}?${feeQuery(f, page, size)}`, { signal });
export const getFeeEvents = (id: string, signal?: AbortSignal) => backendRequest<{ items: FeeEvent[] }>(`${base}/${encodeURIComponent(id)}/events`, { signal });
export type FeeWrite =
  | { kind: "edit"; id: string; body: FeeEditBody }
  | { kind: "approve"; items: { order_id: string; box_set_version: number }[] };
export interface FeeApproveResult { approved: string[]; skipped: { order_id: string; reason: string }[] }
export function writeFee(write: FeeWrite) {
  if (write.kind === "edit") return post<FeeRow | FeeApproveResult>(`/${encodeURIComponent(write.id)}/edit`, write.body);
  return post<FeeRow | FeeApproveResult>("/approve", { items: write.items });
}

export function usePackingFees(filters: FeeFilters, page: number, size: number, scope: string) {
  const client = useQueryClient(); const key = ["domestic-packing-fees", scope];
  const list = useQuery({ queryKey: [...key, filters, page, size], queryFn: ({ signal }) => listFees(filters, page, size, signal) });
  const write = useMutation({ mutationFn: writeFee, onSuccess: async () => {
    await client.invalidateQueries({ queryKey: key });
    await client.invalidateQueries({ queryKey: ["domestic-packing-warehouse", scope] });
  } });
  return { list, write, refresh: () => client.invalidateQueries({ queryKey: key }) };
}

const blocked: Record<string, string> = {
  MATERIAL_PRICE_MISSING: "有耗材还没设单价（待定价）：先去耗材清单补价，或把审核后包材费改成确定金额",
  LABOR_RATE_MISSING: "还没有打包单价：先填月度打包单价，或把审核后人工费改成确定金额",
  LABOR_RATE_ESTIMATED: "打包单价还是预估（沿用旧月份）：先填本月实际单价，或把审核后人工费改成确定金额",
  ALREADY_APPROVED: "已审核通过",
  BOX_VERSION_CHANGED: "仓库刚改过装箱，请刷新后再审",
  NOT_FOUND: "打包单不存在或不在你的账号范围",
};
const short: Record<string, string> = { MATERIAL_PRICE_MISSING: "耗材未设单价", LABOR_RATE_MISSING: "本月打包单价未填", LABOR_RATE_ESTIMATED: "打包单价为预估，需先填本月单价或改人工费" };
/** 「通过」不能点时，直接显示在按钮下面的原因（Rocky 2026-11-05：通过为什么是灰色） */
export const feeBlockedShort = (reasons: string[]) => reasons.map((r) => short[r] ?? blocked[r] ?? r).join("；");
export const feeBlockedText = (reason: string) => reason.split(",").map((r) => blocked[r] ?? r).join("；");
export const feeStateLabel: Record<FeeState, string> = { pending: "待审核", approved: "已审核" };
