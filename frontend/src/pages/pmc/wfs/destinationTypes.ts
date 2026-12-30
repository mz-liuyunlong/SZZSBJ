export type DestinationInfo = {
  status: "normal" | "exception" | "pending";
  kind: "standard" | "bulky" | "unknown";
  basis: "verified" | "preview" | "unknown";
};
export type DestinationFilters = {
  route_status?: DestinationInfo["status"];
  warehouse_kind?: DestinationInfo["kind"];
};
export type DestinationCount = { fc: string; destination_info: DestinationInfo; total: number; active: number };
