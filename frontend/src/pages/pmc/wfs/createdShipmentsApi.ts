import type { DestinationCount, DestinationFilters } from "./destinationTypes";
import { warehouseNames } from "./destinationTypes";
import * as xlsx from "xlsx";
import { backendDownload, backendRequest } from "@/api/backendApi";
import { pendingPrefix, type BoardRow, type BoardRowList } from "./pendingCreationApi";

export type Dispatch = "unlinked" | "linked" | "shipped";
export type Summary = "all" | Dispatch | "attention";
export type Filters = DestinationFilters & {
  cancelled_only?: boolean; hide_tests?: boolean; in_transit?: boolean;
  status_group?: string; arrival_source?: string; tracking_type?: string;
  store_id?: string; shipment_type?: "normal" | "its"; destination?: string;
  dispatch_filter?: Dispatch; label_filter?: "attention" | "ready" | "printed";
  created_from?: string; created_to?: string; keyword?: string;
};
type Result = BoardRowList & { distribution?: DestinationCount[]; created_counts: Record<Summary, number>; destinations: string[] };

export async function createdList(filters: Filters, page: number, size: number, signal: AbortSignal) {
  const params = new URLSearchParams({ created_only: "true", page: String(page), page_size: String(size) });
  params.append("statuses", "created");
  params.append("statuses", "shipped");
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, String(value));
  const { data } = await backendRequest<Result>(`${pendingPrefix}/rows?${params}`, { signal });
  if (!data.created_counts || data.items.some(r => !["created", "shipped"].includes(r.status))) {
    throw new Error("已创建货件接口版本不匹配");
  }
  return data;
}

export function batchLabels(rows: BoardRow[], action: "print" | "download") {
  const items = rows.map(r => ({ operation_id: r.ticket?.operation_id, shipment_id: r.shipment_id }));
  return backendDownload(`${pendingPrefix}/label-batch`, "wfs-labels.pdf", {
    method: "POST", body: JSON.stringify({ items, action }),
  });
}

export const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "short",
}).format(new Date(v)) : "—";

export const dispatchName = { unlinked: "待关联发货单", linked: "已关联待发货", shipped: "已发货" };
export const cancelled = (r: BoardRow) => ["CANCELLED", "CANCELED", "已取消"].includes(r.platform_status?.trim().toUpperCase() ?? "");
export const ready = (r: BoardRow) => !cancelled(r) && !cancelling(r) && r.source !== "lingxing" && !!r.ticket?.operation_id && !!r.shipment_id && r.label_state === "READY";
export const labelName = (r: BoardRow) => cancelling(r) ? "暂停使用" : r.source === "lingxing" ? "不适用" : cancelled(r) ? "已失效" : r.label_state === "READY" ? (r.print_count ? "已打印" : "待打印")
  : r.label_state === "FAILED" ? "待补取" : "获取中";
export const dispatchGroup = (r: BoardRow): Dispatch => r.status === "shipped" ? "shipped"
  : r.shipping?.dispatches.length ? "linked" : "unlinked";
export const dispatchText = (r: BoardRow) => {
  const detail = r.shipping?.message;
  return detail && (detail.includes("待核实") || detail === "部分发货") ? detail : dispatchName[dispatchGroup(r)];
};
const statuses: Record<string, string> = {
  CLOSED: "已关闭", CANCELLED: "已取消", CANCELED: "已取消", AWAITING_DELIVERY: "待到货",
  RECEIVING_IN_PROGRESS: "收货中", PENDING_SHIPMENT_DETAILS: "待补发货信息",
};
export const platformStatus = (r: BoardRow) => cancelled(r) ? "已取消" : r.platform_status ? statuses[r.platform_status] ?? r.platform_status : "";
export const typeName = (r: BoardRow) => r.shipment_type === "its" ? "ITS 中转" : r.shipment_type === "normal" ? "普通货件" : "待核实";

export async function exportRows(rows: BoardRow[]) {
  const book = xlsx.utils.book_new();
  const sheet = xlsx.utils.json_to_sheet(rows.map(r => ({
    仓型: r.destination_info ? warehouseNames[r.destination_info.kind] : "待核实",
    分仓状态: r.destination_info?.status === "exception" ? "分仓异常" : r.destination_info?.status === "normal" ? "正常" : "待返回",
    到仓日: cancelled(r) ? undefined : r.tracking?.arrival_date, 预计可售: cancelled(r) ? undefined : r.tracking?.listing_unknown ? "上架未知" : r.tracking?.earliest_saleable_date,
    已收: r.tracking?.received_qty_missing ? null : r.tracking?.received_qty, 已上架: r.tracking?.listing_unknown ? null : r.tracking?.listed_qty,
    来源: r.source === "lingxing" ? "领星历史" : "本系统", 平台状态: platformStatus(r),
    系统打包单: r.pk, MSKU: r.msku, 店铺: r.store_name, 店铺编号: r.store_id, SKU: r.sku, 品名: r.product_name,
    货件类型: typeName(r), 货件号: r.shipment_id, 目的仓: r.fc, 箱数: r.shipment_boxes, 件数: r.shipment_units,
    箱唛状态: labelName(r), 打印次数: r.print_count, 发货状态: dispatchText(r), 创建时间: time(r.sort_at),
    领星发货单及运单: r.shipping?.dispatches.map(d => [d.code, ...d.numbers, time(d.shipped_at)].join(" ")).join("\n"),
  })));
  xlsx.utils.book_append_sheet(book, sheet, "已创建货件");
  xlsx.writeFile(book, "WFS已创建货件.xlsx");
}

export function refreshShipment(row: BoardRow) {
  if (!row.ticket || row.source === "lingxing") throw new Error("无本地创建记录");
  return backendRequest<{ cancelled: boolean; released_boxes: number }>(
    pendingPrefix + "/creation-operations/" + encodeURIComponent(row.ticket.operation_id) + "/tickets/" + encodeURIComponent(row.ticket.ticket_id) + "/refresh", { method: "POST" });
}

export const cancelling = (row: BoardRow) => ["requested", "verifying"].includes(row.ticket?.cancellation ?? "");

export function cancelShipment(row: BoardRow, reason: string) {
  const t = row.ticket;
  if (!t || !t.shipments?.length || row.source === "lingxing") throw new Error("无本地创建记录");
  return backendRequest<{ state: string }>(
    pendingPrefix + "/creation-operations/" + encodeURIComponent(t.operation_id) + "/tickets/" + encodeURIComponent(t.ticket_id) + "/cancel", {
      method: "POST",
      body: JSON.stringify({ inbound_order_id: t.inbound_order_id, shipment_ids: t.shipments.map(s => s.shipment_id), reason: reason.trim(), confirmed: true }),
    });
}
