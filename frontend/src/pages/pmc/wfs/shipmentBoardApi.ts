import type { DestinationInfo, DestinationCount, DestinationFilters } from "./destinationTypes";
/** WFS 货件看板（PR-4）：只读接口。后端按发布版本整批算好，这里只读当前发布。 */
import { BackendRequestError, backendRequest } from "@/api/backendApi";

export const boardPrefix = "/api/pmc/wfs";
export const BOARD_PATH = "/pmc/wfs/shipments";
export const BOARD_VIEW_PERMISSION = "page:pmc:wfs-shipment-board:view";

export type StatusGroup = "pending_details" | "awaiting" | "receiving" | "closed" | "cancelled" | "other";
export type ShipmentType = "normal" | "its" | "walmart_reinbound" | "type_pending";
export type Segment = "overdue" | "d0_15" | "d16_30" | "d31_60" | "over_60" | "no_date";

export const statusGroupText: Record<StatusGroup, string> = {
  pending_details: "待补发货信息", awaiting: "待到货", receiving: "收货中", closed: "已关闭", cancelled: "已取消", other: "其他",
};
export const typeText: Record<ShipmentType, string> = {
  normal: "普通", its: "ITS", walmart_reinbound: "沃尔玛异常入库", type_pending: "类型待确认",
};
export const arrivalSourceText: Record<string, string> = {
  zhongyi_signed: "众壹签收", walmart_signed: "沃尔玛签收", zhongyi_eta: "众壹预计入仓", port_actual: "实际到港 + 到港周期",
  sail_actual: "实际开船 + 航程 + 到港周期", port_eta: "预计到港 + 到港周期", lingxing_eta: "领星预计到货",
  fallback: "发货日 + 地区兜底", fallback_unknown_region: "发货日 + 兜底（地区未知，按美东最长）", none: "暂无",
};
export const segmentText: Record<Segment, string> = {
  overdue: "已过预计可售日未上架", d0_15: "0～15 天", d16_30: "16～30 天", d31_60: "31～60 天", over_60: "60 天以上", no_date: "无预计日期",
};
export const listingStateText: Record<string, string> = { listed: "已上架", receiving: "已到·收货中", not_listed: "未上架", unknown: "上架未知" };

export interface ShipmentRow {
  destination_info?: DestinationInfo | null;
  id: string; source_account_ref: string; store_id: string; store_name?: string | null; shipment_id: string; inbound_order_id: string | null;
  shipment_status: string | null; status_group: StatusGroup; shipment_type: ShipmentType; fc_code: string | null; region: string | null;
  main_shipping_list_code: string | null; other_shipping_list_codes: string[]; ship_date: string | null; shipped: boolean;
  arrival_date: string | null; arrival_source: string; region_unknown: boolean; walmart_signed_date: string | null;
  earliest_saleable_date: string | null; declared_qty: number; shipped_qty: number; received_qty: number; damaged_qty: number;
  listed_qty: number; signed_not_listed_qty: number; shipped_qty_missing: boolean; received_qty_missing: boolean; listing_unknown: boolean;
  in_transit: boolean; is_cancelled: boolean; is_test: boolean; packing_order_id: string | null; packing_order_pk: string | null;
  lx_created_at: string | null; closed_at: string | null;
}
export interface ItemRow {
  id: string; store_id: string; shipment_id: string; msku: string; gtin: string; item_id: string | null; local_sku: string | null;
  product_name: string | null; declared_qty: number; shipped_qty: number; received_qty: number; damaged_qty: number; listed_qty: number;
  first_listed_date: string | null; listed_date_unknown: boolean; listing_state: string; saleable_date: string | null;
  signed_not_listed_qty: number; in_transit: boolean;
}
export interface ProductRow {
  id: string; store_id: string; store_name?: string | null; item_key: string; item_id: string | null; msku: string | null; local_sku: string | null; product_name: string | null;
  seg_overdue: number; seg_d0_15: number; seg_d16_30: number; seg_d31_60: number; seg_over_60: number; seg_no_date: number;
  in_transit_shipments: number; signed_not_listed_qty: number; earliest_saleable_date: string | null;
}
export interface SourceStatus { state: "not_connected" | "ok" | "failed" | "stale"; last_sync_at: string | null; last_error: string | null }
export interface BoardMeta {
  stores?: { store_id: string; store_name: string | null }[];
  published: boolean; built_at: string | null; as_of_date: string | null; flow_history_floor: string | null;
  sources: Record<string, SourceStatus>; counts: Record<string, number | string[]>;
  last_failure: { built_at: string; error_code: string | null } | null; rules: Record<string, unknown>;
}
export interface ShipmentFilters extends DestinationFilters {
  store_id?: string; status_group?: StatusGroup; shipment_type?: ShipmentType; in_transit?: boolean; arrival_source?: string;
  keyword: string; show_cancelled: boolean; show_test: boolean;
}
export interface ProductFilters { store_id?: string; segment?: Segment; keyword: string }

function query(values: Record<string, string | number | boolean | undefined>) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) if (value !== undefined && value !== "") params.set(key, String(value));
  return params.toString();
}
export const listShipments = (f: ShipmentFilters, page: number, size: number, signal?: AbortSignal) =>
  backendRequest<{ items: ShipmentRow[]; total: number; distribution?: DestinationCount[] }, { published: boolean }>(`${boardPrefix}/shipments?${query({ ...f, keyword: f.keyword.trim(), page, page_size: size })}`, { signal });
export const getShipment = (storeId: string, shipmentId: string, signal?: AbortSignal) =>
  backendRequest<{ shipment: ShipmentRow; items: ItemRow[] }>(`${boardPrefix}/shipments/${encodeURIComponent(storeId)}/${encodeURIComponent(shipmentId)}`, { signal });
export const listProducts = (f: ProductFilters, page: number, size: number, signal?: AbortSignal) =>
  backendRequest<{ items: ProductRow[]; total: number }, { published: boolean }>(`${boardPrefix}/products?${query({ ...f, keyword: f.keyword.trim(), page, page_size: size })}`, { signal });
export const getBoardMeta = (signal?: AbortSignal) => backendRequest<BoardMeta>(`${boardPrefix}/board/meta`, { signal });

export function boardError(error: unknown) {
  if (error instanceof BackendRequestError) {
    if (error.status === 401) return "登录已失效，请重新登录";
    if (error.status === 403) return "没有查看 WFS 货件看板的权限，或店铺范围为空";
    if (error.status === 404) return "货件不存在或不在你的店铺范围内";
  }
  return "WFS 货件看板加载失败，请重试";
}
export const canViewBoard = (permissions: readonly string[] = []) => permissions.includes("*") || permissions.includes(BOARD_VIEW_PERMISSION);
export const boardLink = (shipmentId: string, storeId?: string) => `${BOARD_PATH}?${query({ store_id: storeId, shipment: shipmentId })}`;
