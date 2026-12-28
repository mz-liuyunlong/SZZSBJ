import { backendDownload, backendRequest } from "@/api/backendApi";
import { pendingPrefix, type BoardRow, type BoardRowList } from "./pendingCreationApi";

export type Dispatch = "unlinked" | "linked" | "shipped";
export type Summary = "all" | Dispatch | "attention";
export type Filters = {
  store_id?: string; shipment_type?: "normal" | "its"; destination?: string;
  dispatch_filter?: Dispatch; label_filter?: "attention" | "ready" | "printed";
  created_from?: string; created_to?: string; keyword?: string;
};
type Result = BoardRowList & { created_counts: Record<Summary, number>; destinations: string[] };

export async function createdList(filters: Filters, page: number, size: number, signal: AbortSignal) {
  const params = new URLSearchParams({ created_only: "true", page: String(page), page_size: String(size) });
  params.append("statuses", "created");
  params.append("statuses", "shipped");
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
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
export const ready = (r: BoardRow) => !!r.ticket?.operation_id && !!r.shipment_id && r.label_state === "READY";
export const labelName = (r: BoardRow) => r.label_state === "READY" ? (r.print_count ? "已打印" : "待打印")
  : r.label_state === "FAILED" ? "待补取" : "获取中";
export const dispatchGroup = (r: BoardRow): Dispatch => r.status === "shipped" ? "shipped"
  : r.shipping?.dispatches.length ? "linked" : "unlinked";
export const dispatchText = (r: BoardRow) => {
  const detail = r.shipping?.message;
  return detail && (detail.includes("待核实") || detail === "部分发货") ? detail : dispatchName[dispatchGroup(r)];
};
export const typeName = (r: BoardRow) => r.shipment_type === "its" ? "ITS 中转" : r.shipment_type === "normal" ? "普通货件" : "待核实";

export async function exportRows(rows: BoardRow[]) {
  const xlsx = await import("xlsx");
  const book = xlsx.utils.book_new();
  const sheet = xlsx.utils.json_to_sheet(rows.map(r => ({
    系统打包单: r.pk, 店铺: r.store_name, 店铺编号: r.store_id, SKU: r.sku, 品名: r.product_name,
    货件类型: typeName(r), 货件号: r.shipment_id, 目的仓: r.fc, 箱数: r.shipment_boxes, 件数: r.shipment_units,
    箱唛状态: labelName(r), 打印次数: r.print_count, 发货状态: dispatchText(r), 创建时间: time(r.sort_at),
    领星发货单及运单: r.shipping?.dispatches.map(d => [d.code, ...d.numbers, time(d.shipped_at)].join(" ")).join("\n"),
  })));
  xlsx.utils.book_append_sheet(book, sheet, "已创建货件");
  xlsx.writeFile(book, "WFS已创建货件.xlsx");
}
