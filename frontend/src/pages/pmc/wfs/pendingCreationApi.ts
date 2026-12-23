/** 待创建货件（Rocky 2026-12-08 第一期）：只读列表接口。只走登录后的同源接口，不用示例数据。 */
import { BackendRequestError, backendRequest } from "@/api/backendApi";
import type { PackingWarehouseRow } from "../domestic-warehouse/packing/packingWarehouseTypes";

export const pendingPrefix = "/api/pmc/wfs/pending-packing";
/** 已发货按单货件关联的领星 SP 判定，创建票仍保留原状态。 */
export const ROW_STATUSES = ["pending", "submitting", "failed", "created", "shipped"] as const;
export type RowStatus = (typeof ROW_STATUSES)[number];
export const statusText: Record<RowStatus, string> = {
  pending: "待创建", submitting: "提交中", failed: "创建失败", created: "已创建待发货确认", shipped: "已发货",
};

export interface PendingRow {
  order: PackingWarehouseRow; business_test: boolean; occupied_line_ids: string[];
  available_line_ids: string[]; blocked_reasons: string[];
  total_boxes: number; occupied_boxes: number; available_boxes: number; available_units: number;
  /** 打包完成到今天的天数（北京时间）；overdue = 满 3 天还有箱子没建货件。 */
  packed_days: number | null; overdue: boolean;
  /** 点打包完成的人（姓名）。 */
  completed_by_name: string | null;
}
export interface TicketRow {
  operation_id: string; order_id: string; ticket_id: string; number: number;
  inbound_order_id: string | null; state: string; status_label: string;
  pks: string[]; skus: string[]; store_id: string | null; store_name: string | null;
  source_account_ref: string; boxes: number; units: number;
  error_code: string | null; error_message: string | null;
  expected_delivery_at: string | null; created_at: string; created_by: string; created_by_name: string | null;
}
export interface BoardRow {
  key: string; kind: "pending" | "shipment"; status: RowStatus; status_label: string;
  detail: string | null; sort_at: string | null; order_id: string; pk: string;
  store_id: string | null; store_name: string | null; sku: string | null; product_name: string | null;
  item_id: string | null; gtin: string | null; msku?: string | null; business_test: boolean;
  pending: PendingRow | null; ticket: TicketRow | null;
  shipment_id: string | null; fc: string | null; label_state: "PENDING" | "READY" | "FAILED" | null;
  shipping?: {
    message: string; last_seen_at: string | null;
    dispatches: { code: string; status: string | null; shipped_at: string | null; provider_id: string | null; numbers: string[]; last_seen_at: string }[];
  } | null;
  print_count: number; printed_at: string | null; printed_by: string | null;
}
export type BoardCounts = Record<RowStatus, number> & { overdue: number };
export interface BoardRowList { items: BoardRow[]; total: number; counts: BoardCounts }
export interface BoardMeta {
  creation_enabled: boolean; creation_reason: string | null; creation_mode?: "off" | "single" | "batch";
  can_create: boolean; can_view_store_settings: boolean;
  /** 起算日：打包完成早于这天的历史单不列入（YYYY-MM-DD）。 */
  pending_from: string;
}
export interface BoardFilters {
  store_id?: string; keyword: string; only_test: boolean; statuses: RowStatus[];
  only_overdue: boolean; completed_from?: string; completed_to?: string;
}

export function rowQuery(f: BoardFilters, page: number, size: number): string {
  const q = new URLSearchParams({ keyword: f.keyword, only_test: String(f.only_test), page: String(page), page_size: String(size) });
  if (f.store_id) q.set("store_id", f.store_id);
  if (f.completed_from) q.set("completed_from", f.completed_from);
  if (f.completed_to) q.set("completed_to", f.completed_to);
  if (f.only_overdue) q.set("only_overdue", "true");
  f.statuses.forEach((s) => q.append("statuses", s));
  return q.toString();
}
export const listBoardRows = (f: BoardFilters, page: number, size: number, signal?: AbortSignal) =>
  backendRequest<BoardRowList, BoardMeta>(`${pendingPrefix}/rows?${rowQuery(f, page, size)}`, { signal });
export const pendingOptions = (signal?: AbortSignal) =>
  backendRequest<{ stores: { value: string; label: string }[]; overdue_days: number }, BoardMeta>(`${pendingPrefix}/options`, { signal });

export function pendingError(error: unknown): string {
  if (error instanceof BackendRequestError) {
    if (error.status === 401) return "登录已失效，请重新登录";
    if (error.status === 403) return "没有「待创建货件」查看权限，或没有来源账号 / 店铺数据权限";
    if (error.status === 422) return "筛选条件不对，请重置筛选后再试";
  }
  return "待创建货件加载失败，请重试；本页不会用示例数据代替";
}
