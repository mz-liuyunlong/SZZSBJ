/** 建 WFS 货件（C2b，Rocky 2026-11-04 / 2026-12-08）：分票预览、确认创建、创建记录、重试 / 回查 / 补取箱唛、箱唛下载与打印。 */
import { BackendRequestError, backendDownload, backendRequest } from "@/api/backendApi";
import { pendingPrefix } from "./pendingCreationApi";
import type { ReturnAddress } from "./storeSettingsApi";

export interface OrderSelection { order_id: string; expected_version: number; expected_box_version: number }
export interface AllocationInput extends OrderSelection {
  additional_selections: OrderSelection[];
  shipping_boxes: number; shipment_count: number; shipment_boxes: number[];
}
export interface BoxRange {
  order_id: string; pk: string; sku: string; box_version: number;
  line_id: string; line_no: number; start: number; end: number; boxes: number;
  units_per_box: number; units: number; length_cm: string; width_cm: string;
  height_cm: string; gross_weight_kg: string;
}
export interface AllocationTicket { number: number; boxes: number; units: number; ranges: BoxRange[] }
export interface AllocationPreview {
  order_id: string; order_version: number; box_version: number;
  available_boxes: number; remaining_boxes: number; tickets: AllocationTicket[]; preview_hash: string;
}
export interface CreationInput extends AllocationInput {
  source_account_ref: string; preview_hash: string; idempotency_key: string;
  return_address: ReturnAddress; its: boolean; expected_delivery_at: string;
}
export type CreationState = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "UNKNOWN" | "PARTIAL";
export const creationLabels: Record<CreationState, string> = {
  QUEUED: "已确认待提交", RUNNING: "提交中", SUCCEEDED: "创建成功", FAILED: "创建失败", UNKNOWN: "结果待核实", PARTIAL: "部分成功",
};
export interface ShipmentRead { shipment_id: string; label_state: "PENDING" | "READY" | "FAILED"; fc: string | null; prints: number }
export interface TicketRead {
  id: string; number: number; inbound_order_id: string | null; state: CreationState; allocation: AllocationTicket;
  shipments: ShipmentRead[]; error_code: string | null; error_message: string | null; submissions: number;
  polls: number | null; max_polls: number | null; next_poll_at: string | null;
}
export interface CreationOperation {
  id: string; order_id: string; state: CreationState; created_at: string;
  created_by: string; created_by_name: string | null; tickets: TicketRead[];
}
export interface CreationDefaults {
  source_account_ref: string; store_id: string | null; transport: string; ship_date_offset: number;
  pallet_boxes: number; mixed_boxes: number; carrier_opt: string; its: boolean;
  return_address: ReturnAddress | null; level: "store" | "common" | "default"; expected_delivery_date: string;
}
export type RecoverAction = "retry" | "reconcile" | "labels";

const ops = `${pendingPrefix}/creation-operations`;
export const getCreationDefaults = (account: string, storeId: string | null | undefined, signal?: AbortSignal) => {
  const p = new URLSearchParams({ source_account_ref: account });
  if (storeId) p.set("store_id", storeId);
  return backendRequest<CreationDefaults>(`${pendingPrefix}/creation-defaults?${p}`, { signal });
};
export const allocationPreview = (body: AllocationInput) =>
  backendRequest<AllocationPreview>(`${pendingPrefix}/allocation-preview`, { method: "POST", body: JSON.stringify(body) });
export const createShipments = (body: CreationInput) =>
  backendRequest<CreationOperation>(ops, { method: "POST", body: JSON.stringify(body) });
export const listCreationOperations = (orderId: string, page = 1, signal?: AbortSignal) =>
  backendRequest<{ items: CreationOperation[]; total: number }>(`${ops}?order_id=${encodeURIComponent(orderId)}&page=${page}&page_size=10`, { signal });
export const recoverCreation = (id: string, action: RecoverAction) =>
  backendRequest<CreationOperation>(`${ops}/${encodeURIComponent(id)}/actions`, { method: "POST", body: JSON.stringify({ action }) });
export const downloadCreationLabel = (id: string, shipmentId: string) =>
  backendDownload(`${ops}/${encodeURIComponent(id)}/labels/${encodeURIComponent(shipmentId)}`, "wfs-label.pdf");
/** 「打印箱唛」：下载 PDF，后端同时记一次打印（已打印 x 次）。 */
export const printCreationLabel = (id: string, shipmentId: string) =>
  backendDownload(`${ops}/${encodeURIComponent(id)}/labels/${encodeURIComponent(shipmentId)}/print`, "wfs-label.pdf", { method: "POST" });

export function creationError(error: unknown): string {
  if (error instanceof BackendRequestError) {
    if (error.code === "WFS_EXECUTION_DISABLED") return "建 WFS 货件的功能还没打开；没有创建货件，也没有占用箱子";
    if (error.code === "WFS_SINGLE_MODE_ONE_SHIPMENT") return "当前为单个测试模式，每次只能建 1 个计划货件";
    if (error.code === "WFS_STORE_NOT_MAPPED") return "这家店铺还没配置 Walmart 通道，请联系管理员";
    if (error.code === "WFS_SUBMITTING") return "这批货件正在提交或等待 Walmart 结果，不能重复提交";
    if (error.code === "WFS_BOXES_OCCUPIED_OR_INVALID") return "箱子已被其他货件占用，请刷新后重新选择";
    if (error.code === "WFS_DISPATCH_FAILED") return "已记录，但任务中心暂时没接到，会在下一次 3 分钟运行时处理";
    if (error.status === 401) return "登录已失效，请重新登录";
    if (error.status === 403) return "没有「创建 WFS 货件」权限，或这家店铺不在你的数据范围内";
    if (error.status === 404) return "打包单或创建记录已变化，请刷新";
    if (error.status === 409) return "打包单、装箱或分票已变化（或箱子已被占用），请刷新后重新核对分箱";
    if (error.status === 422) return "请检查箱数分配、退货地址和预计到仓日期";
    if (error.status === 503) return "Walmart 通道暂不可用，请稍后再试";
  }
  return "操作失败，请重试";
}
