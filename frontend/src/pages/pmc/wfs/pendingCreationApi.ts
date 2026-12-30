import type { DestinationInfo } from "./destinationTypes";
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

/** 后端新契约：外部写能力按 create/reconcile/labels 分别开关；缺失时不得当作安全可写。 */
export const CAPABILITY_KEYS = ["create", "reconcile", "labels"] as const;
export type CapabilityKey = (typeof CAPABILITY_KEYS)[number];
export interface CapabilityState { enabled: boolean; reason_code: string | null }
export type Capabilities = Record<CapabilityKey, CapabilityState>;
export type PartialCapabilities = Partial<Record<CapabilityKey, CapabilityState>>;
export const CAPABILITY_MISSING_TEXT = "后端未提供安全能力信息，请更新后端或联系管理员";
export const AUTHORITY_MISSING_TEXT = "后端未返回投递状态或重试许可（delivery_state / retry_allowed），请更新后端或人工核实";

/** 每票货件的投递状态（权威字段，不从旧 FAILED/QUEUED 或错误码推断）。 */
export const DELIVERY_STATES = ["NOT_SENT_PROVEN", "UNRESOLVED", "ACCEPTED", "REJECTED"] as const;
export type DeliveryState = (typeof DELIVERY_STATES)[number];
export const deliveryStateText: Record<DeliveryState, string> = {
  NOT_SENT_PROVEN: "未发送（已证实）",
  UNRESOLVED: "结果未决（保持占箱）",
  ACCEPTED: "Walmart 已接收",
  REJECTED: "Walmart 已拒绝",
};
export function isDeliveryState(value: unknown): value is DeliveryState {
  return typeof value === "string" && (DELIVERY_STATES as readonly string[]).includes(value);
}
/** 后端路径/响应中的订单与操作标识均为 canonical UUID（8-4-4-4-12 hex，允许大小写，不允许空白或畸形）。 */
export const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function isUuid(value: unknown): value is string {
  return typeof value === "string" && UUID_PATTERN.test(value);
}

const CAPABILITY_REASON_TEXT: Record<string, string> = {
  WFS_WRITE_PAUSED: "当前已暂停创建货件/写入",
  WFS_GATEWAY_UNAVAILABLE: "Walmart 公共网关暂不可用",
  WFS_READBACK_UNAVAILABLE: "货件回查任务尚未就绪/回查不可用",
  WFS_LABEL_UNAVAILABLE: "箱唛服务暂不可用，请稍后再试",
  WFS_EXECUTION_DISABLED: "建 WFS 货件的功能还没打开",
  WFS_EXECUTION_BLOCKED: "WFS 外部写入已暂停",
  WFS_CREATION_TASK_NOT_READY: "WFS 创建结果拉取任务尚未就绪",
  WFS_STORE_MAPPING_AMBIGUOUS: "当前店铺尚未完成网关身份配置（映射不唯一）",
  WFS_STORE_SERVER_ROUTE_OFF: "这家店铺的 WFS 建货件公共网关未启用",
  WFS_STORE_SERVER_NOT_READY: "WFS 公共网关未就绪",
  WFS_STORE_NOT_ENABLED: "这家店铺还没开通 WFS 建货件",
  WFS_STORE_NOT_MAPPED: "这家店铺还没配置 Walmart 通道",
  WFS_REVIEW_REQUIRED: "执行版本需要复核，暂不能补取箱唛",
};
const RETRY_BLOCK_TEXT: Record<string, string> = {
  WFS_RETRY_UNSAFE: "暂未确认原请求是否已发送，请先核实，禁止直接重试",
  WFS_WRITE_PAUSED: "当前已暂停创建货件/写入",
  WFS_GATEWAY_UNAVAILABLE: "Walmart 公共网关暂不可用",
  WFS_READBACK_UNAVAILABLE: "货件回查任务尚未就绪/回查不可用",
  WFS_SUBMITTING: "这批货件正在提交或等待 Walmart 结果，不能重复提交",
  WFS_NOTHING_TO_RETRY: "没有可重试的货件",
  WFS_BOXES_OCCUPIED_OR_INVALID: "箱子已被其他货件占用，不能重试",
  WFS_STORE_NOT_ENABLED: "这家店铺还没开通 WFS 建货件",
  WFS_STORE_NOT_MAPPED: "这家店铺还没配置 Walmart 通道",
  WFS_STORE_MAPPING_AMBIGUOUS: "当前店铺尚未完成网关身份配置（映射不唯一）",
  WFS_CREATION_TASK_NOT_READY: "WFS 创建结果拉取任务尚未就绪",
  WFS_PLATFORM_REJECTED: "Walmart 已拒绝，请查看创建记录",
  WFS_CONFIRMATION_REQUIRED: "缺少确认信息，请重新确认创建",
};

/** 能力关闭时的原因文案；未知 reason_code 回退为按能力的通用提示，不猜测。 */
export function capabilityReasonText(key: CapabilityKey, code?: string | null): string {
  if (code === "FORBIDDEN") {
    if (key === "create") return "仅可预览，提交货件需要创建权限";
    if (key === "reconcile") return "没有立即回查权限";
    return "没有补取箱唛权限";
  }
  if (code && CAPABILITY_REASON_TEXT[code]) return CAPABILITY_REASON_TEXT[code];
  if (key === "create") return "当前已暂停创建货件，暂不能新建或再次创建";
  if (key === "reconcile") return "货件回查暂不可用，请稍后或联系管理员";
  return "当前暂不能补取箱唛，请稍后或联系管理员";
}

/** 后端 retry_block_code 的展示文案；未知码回退为安全通用提示。 */
export function retryBlockText(code?: string | null): string {
  if (!code) return "暂不可重试，请查看创建记录或人工核实";
  return RETRY_BLOCK_TEXT[code] ?? "暂不可重试，请查看创建记录或人工核实";
}

function parseCapability(value: unknown): CapabilityState | undefined {
  if (!value || typeof value !== "object") return undefined;
  const raw = value as Record<string, unknown>;
  if (typeof raw.enabled !== "boolean") return undefined;
  if (raw.reason_code !== undefined && raw.reason_code !== null && typeof raw.reason_code !== "string") return undefined;
  return { enabled: raw.enabled, reason_code: typeof raw.reason_code === "string" ? raw.reason_code : null };
}

/** 只接受结构完整的 capabilities；字段缺失或类型不对都按缺失处理。 */
export function parseCapabilities(meta: unknown): PartialCapabilities | undefined {
  if (!meta || typeof meta !== "object") return undefined;
  const raw = (meta as { capabilities?: unknown }).capabilities;
  if (!raw || typeof raw !== "object") return undefined;
  const found: PartialCapabilities = {};
  for (const key of CAPABILITY_KEYS) {
    const cap = parseCapability((raw as Record<string, unknown>)[key]);
    if (cap) found[key] = cap;
  }
  return Object.keys(found).length ? found : undefined;
}

/** 合并多个响应 meta 中的能力；后出现的有效项覆盖前面的，缺项保持缺失。 */
export function mergeCapabilities(...metas: (Partial<BoardMeta> | undefined)[]): PartialCapabilities | undefined {
  let merged: PartialCapabilities | undefined;
  for (const meta of metas) {
    const caps = parseCapabilities(meta);
    if (!caps) continue;
    merged = { ...merged, ...caps };
  }
  return merged;
}

export interface PendingRow {
  order: PackingWarehouseRow; business_test: boolean; occupied_line_ids: string[];
  available_by_line?: Record<string, number>; selected_boxes?: number; selected_by_line?: Record<string, number>;
  available_line_ids: string[]; blocked_reasons: string[];
  total_boxes: number; occupied_boxes: number; available_boxes: number; available_units: number;
  /** 打包完成到今天的天数（北京时间）；overdue = 满 3 天还有箱子没建货件。 */
  packed_days: number | null; overdue: boolean;
  /** 点打包完成的人（姓名）。 */
  completed_by_name: string | null;
}
export interface TicketRow {
  cancellation?: "requested" | "verifying" | "blocked" | "cancelled" | null;
  operation_id: string; order_id: string; ticket_id: string; number: number;
  inbound_order_id: string | null; state: string; status_label: string;
  pks: string[]; skus: string[]; store_id: string | null; store_name: string | null;
  source_account_ref: string; boxes: number; units: number;
  error_code: string | null; error_message: string | null;
  /** 新契约字段（后端 WM-SSH-01 并行实现）；缺失时禁止推断可重试/可重建。 */
  delivery_state?: DeliveryState;
  retry_allowed?: boolean;
  retry_block_code?: string | null;
  shipments?: { shipment_id: string; label_state?: "PENDING" | "READY" | "FAILED"; fc?: string | null; platform_status?: string | null }[];
  expected_delivery_at: string | null; created_at: string; created_by: string; created_by_name: string | null;
}
export interface BoardRow {
  tracking?: Pick<import("./shipmentBoardApi").ShipmentRow, "inbound_order_id" | "status_group" | "shipment_type" | "arrival_date" | "arrival_source" | "earliest_saleable_date" | "ship_date" | "received_qty" | "listed_qty" | "shipped_qty" | "declared_qty" | "damaged_qty" | "listing_unknown" | "in_transit" | "received_qty_missing" | "shipped_qty_missing"> | null;
  destination_info?: DestinationInfo | null;
  source?: "system" | "lingxing";
  platform_status?: string | null;
  history_items?: { sku: string | null; msku: string; gtin: string; product_name: string | null; declared_qty: number | null }[];
  shipment_type?: "normal" | "its" | null;
  shipment_boxes?: number | null;
  shipment_units?: number | null;
  group_count?: number | null;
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
  /** 旧字段仅兼容展示；写入口只认 capabilities。 */
  creation_enabled?: boolean; creation_reason?: string | null; creation_mode?: "off" | "single" | "batch";
  can_create?: boolean; can_view_store_settings?: boolean;
  /** 起算日：打包完成早于这天的历史单不列入（YYYY-MM-DD）。 */
  pending_from?: string;
  capabilities?: Partial<Record<CapabilityKey, CapabilityState>> | null;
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
    if (error.status === 403) return error.code === "DATA_SCOPE_DENIED"
      ? "没有待创建货件的来源账号或店铺数据权限"
      : "没有「待创建货件」查看权限，或没有来源账号 / 店铺数据权限";
    if (error.status === 422) return "筛选条件不对，请重置筛选后再试";
    if (error.status === 503) return "待创建货件服务暂不可用，请稍后再试";
  }
  return "待创建货件加载失败，请重试；本页不会用示例数据代替";
}
