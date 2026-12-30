export type DestinationInfo = {
  status: "normal" | "exception" | "pending";
  kind: "standard" | "bulky" | "transfer" | "hybrid" | "returns" | "unknown";
  basis: "verified" | "preview" | "unknown";
};
export type DestinationFilters = {
  route_status?: DestinationInfo["status"];
  warehouse_kind?: DestinationInfo["kind"];
};
export type DestinationCount = { fc: string; destination_info: DestinationInfo; total: number; active: number };

export const warehouseNames = { bulky: "大件仓", standard: "标准仓", transfer: "中转仓", hybrid: "混合仓", returns: "退货仓", unknown: "仓型待核实" };
