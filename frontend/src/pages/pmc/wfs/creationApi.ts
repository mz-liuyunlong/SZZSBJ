/** 建 WFS 货件（C2b，Rocky 2026-11-04 / 2026-12-08）：分票预览、确认创建、创建记录、重试 / 回查 / 补取箱唛、箱唛下载与打印。
 * WM-SSH-02：状态与重试只认后端权威字段（delivery_state / retry_allowed / retry_block_code 与 meta.capabilities），
 * 不由旧 FAILED/QUEUED 状态、error_code 或轮询次数推断。 */
import { BackendRequestError, backendDownload, backendRequest } from "@/api/backendApi";
import { isDeliveryState, pendingPrefix, retryBlockText, type BoardMeta, type DeliveryState } from "./pendingCreationApi";
import type { ReturnAddress } from "./storeSettingsApi";

export interface OrderSelection { selected_lines?: { line_id: string; boxes: number }[]; selected_boxes?: number; order_id: string; expected_version: number; expected_box_version: number }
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
  address_id: string; remark?: string;
  return_address: ReturnAddress; its: boolean; expected_delivery_at: string;
}
export type CreationState = "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "UNKNOWN" | "PARTIAL";
export const creationLabels: Record<CreationState, string> = {
  QUEUED: "已确认待提交", RUNNING: "提交中", SUCCEEDED: "创建成功", FAILED: "创建失败", UNKNOWN: "结果待核实", PARTIAL: "部分成功",
};
export interface ShipmentRead {
  shipment_id: string; label_state: "PENDING" | "READY" | "FAILED"; fc: string | null; prints: number;
  /** 新契约：可空，仅展示占位，不推断。 */
  platform_status?: string | null;
}
export interface TicketRead {
  id: string; number: number; inbound_order_id: string | null; state: CreationState; allocation: AllocationTicket;
  shipments: ShipmentRead[]; error_code: string | null; error_message: string | null; submissions: number;
  polls: number | null; max_polls: number | null; next_poll_at: string | null;
  /** 新契约字段（可选）：缺失时不得推断可重试/可重建。 */
  delivery_state?: DeliveryState;
  retry_allowed?: boolean;
  retry_block_code?: string | null;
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
export type CreationAction =
  | "create" | "preview" | "defaults" | "retry" | "reconcile" | "labels" | "download" | "print" | "list" | "records";

const ops = `${pendingPrefix}/creation-operations`;
export const getCreationDefaults = (account: string, storeId: string | null | undefined, signal?: AbortSignal) => {
  const p = new URLSearchParams({ source_account_ref: account });
  if (storeId) p.set("store_id", storeId);
  return backendRequest<CreationDefaults, BoardMeta>(`${pendingPrefix}/creation-defaults?${p}`, { signal });
};
export const allocationPreview = (body: AllocationInput, signal?: AbortSignal) =>
  backendRequest<AllocationPreview, BoardMeta>(`${pendingPrefix}/allocation-preview`, { method: "POST", signal, body: JSON.stringify(body) });
export const createShipments = (body: CreationInput) =>
  backendRequest<CreationOperation, BoardMeta>(ops, { method: "POST", body: JSON.stringify(body) });
export const listCreationOperations = (orderId: string, page = 1, signal?: AbortSignal) =>
  backendRequest<{ items: CreationOperation[]; total: number }, BoardMeta>(`${ops}?order_id=${encodeURIComponent(orderId)}&page=${page}&page_size=10`, { signal });
/** 操作详情：只有该响应（以及创建默认值）的 meta 带 capabilities；列表/actions 的 meta 不带。 */
export const getCreationOperation = (id: string, signal?: AbortSignal) =>
  backendRequest<CreationOperation, BoardMeta>(`${ops}/${encodeURIComponent(id)}`, { signal });
export const recoverCreation = (id: string, action: RecoverAction) =>
  backendRequest<CreationOperation, BoardMeta>(`${ops}/${encodeURIComponent(id)}/actions`, { method: "POST", body: JSON.stringify({ action }) });
export const downloadCreationLabel = (id: string, shipmentId: string) =>
  backendDownload(`${ops}/${encodeURIComponent(id)}/labels/${encodeURIComponent(shipmentId)}`, "wfs-label.pdf");
/** 「打印箱唛」：下载 PDF，后端同时记一次打印（已打印 x 次）。 */
export const printCreationLabel = (id: string, shipmentId: string) =>
  backendDownload(`${ops}/${encodeURIComponent(id)}/labels/${encodeURIComponent(shipmentId)}/print`, "wfs-label.pdf", { method: "POST" });

export interface TicketDeliveryView {
  deliveryState?: DeliveryState;
  authoritative: boolean;
  retryable: boolean;
  retryText: string;
}
/** 单票展示：只认后端权威字段；缺失时不推断。只有 NOT_SENT_PROVEN 且 retry_allowed=true 才可重试；
 * REJECTED 即使 retry_allowed=true 也一律禁止重试（批准 PRP §7.2）。 */
export function ticketDeliveryView(ticket: TicketRead): TicketDeliveryView {
  const deliveryState = isDeliveryState(ticket.delivery_state) ? ticket.delivery_state : undefined;
  const allowed = typeof ticket.retry_allowed === "boolean" ? ticket.retry_allowed : undefined;
  const authoritative = deliveryState !== undefined && allowed !== undefined;
  if (!authoritative) {
    return {
      deliveryState, authoritative: false, retryable: false,
      retryText: "投递状态或重试许可未提供，请更新后端或人工核实",
    };
  }
  if (deliveryState === "ACCEPTED") {
    return { deliveryState, authoritative: true, retryable: false, retryText: "Walmart 已接收，禁止重建" };
  }
  if (deliveryState === "UNRESOLVED") {
    return { deliveryState, authoritative: true, retryable: false, retryText: "结果未决，保持占箱；仅可回查或人工核实" };
  }
  if (deliveryState === "REJECTED") {
    return {
      deliveryState, authoritative: true, retryable: false,
      retryText: ticket.retry_block_code
        ? `已明确拒绝，禁止重试；${retryBlockText(ticket.retry_block_code)}`
        : "已明确拒绝，禁止重试；请查看创建记录原因或人工处理",
    };
  }
  if (deliveryState === "NOT_SENT_PROVEN" && allowed) {
    return { deliveryState, authoritative: true, retryable: true, retryText: "未发送已证实，可重试" };
  }
  return {
    deliveryState, authoritative: true, retryable: false,
    retryText: ticket.retry_block_code
      ? `暂不可重试：${retryBlockText(ticket.retry_block_code)}`
      : "暂不可重试，请查看创建记录或人工核实",
  };
}

export interface OperationRetryView {
  authoritative: boolean;
  retryableCount: number;
  hasUnresolved: boolean;
  unresolvedCount: number;
  blockReason?: string;
}
/** 操作级重试视图：整批权威字段齐全、同批无未决票，且只统计 NOT_SENT_PROVEN 且 retry_allowed=true 的票。 */
export function operationRetryView(op: CreationOperation): OperationRetryView {
  const views = op.tickets.map(ticketDeliveryView);
  const authoritative = views.every((v) => v.authoritative);
  const unresolvedCount = views.filter((v) => v.deliveryState === "UNRESOLVED").length;
  if (!authoritative) {
    return {
      authoritative: false, retryableCount: 0, hasUnresolved: unresolvedCount > 0, unresolvedCount,
      blockReason: "后端未返回权威的投递状态或重试许可，请更新后端或人工核实",
    };
  }
  if (unresolvedCount > 0) {
    return {
      authoritative: true, retryableCount: 0, hasUnresolved: true, unresolvedCount,
      blockReason: "同批还有未决票，保持占箱；请先回查或人工核实，暂不能重试",
    };
  }
  const retryableCount = views.filter((v) => v.retryable).length;
  return {
    authoritative: true, retryableCount, hasUnresolved: false, unresolvedCount: 0,
    blockReason: retryableCount === 0 ? "没有可重试的票，请查看创建记录或人工核实" : undefined,
  };
}

/** 已发 / 未决的票可只读回查；停创建不影响该入口（仍受 reconcile 权限与能力控制）。 */
export function reconcileApplicable(op: CreationOperation): boolean {
  return op.tickets.some((t) => t.delivery_state === "UNRESOLVED" || t.delivery_state === "ACCEPTED");
}

const KNOWN_WFS_ERRORS: Record<string, string> = {
  WFS_NO_ELIGIBLE_BOXES: "没有可创建货件的箱子，请先选择可创建的货件箱子",
  WFS_RETRY_UNSAFE: "暂未确认原请求是否已发送，请先核实，禁止直接重试",
  WFS_STORE_MAPPING_AMBIGUOUS: "当前店铺尚未完成网关身份配置（映射不唯一），请联系管理员",
  WFS_WRITE_PAUSED: "当前已暂停创建货件/写入，请稍后再试",
  WFS_GATEWAY_UNAVAILABLE: "Walmart 公共网关暂不可用，请稍后再试",
  WFS_READBACK_UNAVAILABLE: "货件回查任务尚未就绪/回查不可用，请稍后再试",
  WFS_EXECUTION_DISABLED: "建 WFS 货件的功能还没打开；没有创建货件，也没有占用箱子",
  WFS_STORE_NOT_MAPPED: "这家店铺还没配置 Walmart 通道，请联系管理员",
  WFS_STORE_NOT_ENABLED: "这家店铺还没开通 WFS 建货件，请联系管理员",
  WFS_SUBMITTING: "这批货件正在提交或等待 Walmart 结果，不能重复提交",
  WFS_BOXES_OCCUPIED_OR_INVALID: "箱子已被其他货件占用，不能重试，请刷新后重新核对分箱",
  WFS_DISPATCH_FAILED: "已记录，但任务中心暂时没接到，会在下一次 3 分钟运行时处理",
  WFS_CREATION_TASK_NOT_READY: "WFS 创建结果拉取任务尚未就绪，请联系管理员在任务中心启用",
  WFS_CREATION_TASK_NOT_REGISTERED: "WFS 创建结果拉取任务还没登记，请联系管理员",
  WFS_CREATION_TASK_ACCOUNT_INVALID: "WFS 创建结果拉取任务的来源账号配置不对，请联系管理员",
  WFS_CONFIRMATION_REQUIRED: "缺少确认信息，请重新确认创建",
  WFS_NOTHING_TO_RETRY: "没有可重试的货件",
  WFS_PLATFORM_REJECTED: "Walmart 拒绝了本次创建，请查看创建记录与失败原因",
  WFS_RESULT_TIMEOUT: "创建结果暂时不明，请查看创建记录并等待回查，不要重复创建",
  WFS_RESULT_UNKNOWN: "创建结果暂时不明，请查看创建记录并等待回查，不要重复创建",
  WFS_ACCEPTED: "Walmart 已接收，请查看创建记录并等待回查",
  WFS_ATTEMPT_SUPERSEDED: "这票已被另一次运行接手，请刷新创建记录",
  WFS_ORDER_ID_CONFLICT: "单号与已有记录冲突，请查看创建记录并人工核实",
  WFS_EXECUTION_BLOCKED: "WFS 外部写入已暂停，请稍后再试",
  WFS_STORE_SERVER_ROUTE_OFF: "这家店铺的 WFS 建货件公共网关未启用，请联系管理员",
  WFS_STORE_SERVER_NOT_READY: "WFS 公共网关未就绪，请稍后再试或联系管理员",
  WFS_STORE_SERVER_SSH_FAILED: "历史请求未能确认，请先回查货件状态",
  WFS_STORE_EXECUTOR_MISMATCH: "历史请求版本不兼容，请联系管理员核对货件状态",
  WFS_STORE_TOKEN_UNAVAILABLE: "请联系管理员核对店铺授权",
  WFS_STORE_SERVER_V3_REQUIRED: "这家店铺需要走公共网关 V3 线路，请联系管理员",
  WFS_GTIN_INVALID: "商品 GTIN 不合法，请先核对商品资料",
  WFS_PACKING_NOT_COMPLETED: "打包单还没点打包完成，请先完成打包",
  WFS_INSUFFICIENT_BOXES: "可建箱数不够，请重新核对箱数",
  WFS_PACK_QTY_MIXED: "这票的装箱数量规则混用，请重新核对分箱",
  WFS_PACKING_TOTAL_MISMATCH: "箱数与商品件数对不上，请刷新后重新核对分箱",
  WFS_SNAPSHOT_ORDER_MISSING: "打包单快照缺失，请刷新并人工核实",
  WFS_PRECHECK_FAILED: "创建前检查未通过，请查看创建记录",
  ORDER_VERSION_CHANGED: "打包单内容已变化，请刷新后重新核对",
  BOX_VERSION_CHANGED: "装箱版本已变化，请刷新后重新核对分箱",
  ALLOCATION_PREVIEW_CHANGED: "分票结果已变化，请重新核对分箱后再确认创建",
  PACKING_NOT_ELIGIBLE: "所选打包单当前不可创建（未打包完成或资料不全），请刷新查看原因",
  SKU_IDENTITY_CONFLICT: "同一 SKU 的商品身份（ItemID / GTIN / MSKU）不一致，请核对商品资料",
  STORE_OR_TEST_MIXED: "一次只能选择同一家店铺、同一来源账号的正式单或测试单，请分开创建",
  IDEMPOTENCY_KEY_REUSED: "本次确认与之前提交的内容不一致，请关闭弹窗重新操作",
};

const FALLBACK_BY_ACTION: Record<CreationAction, string> = {
  create: "创建结果未确认，请先查看创建记录核实，不要重复创建",
  preview: "分票预览失败，请重试",
  defaults: "创建默认值加载失败，请重试",
  retry: "重试结果未确认，请刷新创建记录核实",
  reconcile: "回查请求未确认，请稍后刷新创建记录",
  labels: "补取箱唛结果未确认，请稍后刷新创建记录",
  download: "箱唛下载失败，请稍后重试",
  print: "箱唛打印失败，请稍后重试",
  list: "待创建货件加载失败，请重试；本页不会用示例数据代替",
  records: "创建记录加载失败，请重试",
};

const FORBIDDEN_BY_ACTION: Record<CreationAction, string> = {
  create: "没有「创建 WFS 货件」权限，或这家店铺不在你的数据范围内",
  preview: "没有预览或创建 WFS 货件的权限，或这家店铺不在你的数据范围内",
  defaults: "没有预览或创建 WFS 货件的权限，或这家店铺不在你的数据范围内",
  retry: "没有重试货件的权限，或这批货件不在你的数据范围内",
  reconcile: "没有立即回查的权限，或这批货件不在你的数据范围内",
  labels: "没有补取箱唛的权限，或这批货件不在你的数据范围内",
  download: "没有下载箱唛的权限，或这个货件不在你的数据范围内",
  print: "没有打印箱唛的权限，或这个货件不在你的数据范围内",
  list: "没有「待创建货件」查看权限，或没有来源账号 / 店铺数据权限",
  records: "没有查看创建记录的权限，或这个打包单不在你的数据范围内",
};

const MISSING_BY_ACTION: Record<CreationAction, string> = {
  create: "打包单或创建记录已变化，请刷新后重新核对",
  preview: "打包单或装箱已变化，请刷新后重新核对分箱",
  defaults: "打包单或店铺默认值已变化，请刷新后重试",
  retry: "这批货件或创建记录不存在，请刷新后重试",
  reconcile: "这批货件或创建记录不存在，请刷新后重试",
  labels: "这批货件或创建记录不存在，请刷新后重试",
  download: "箱唛不存在或还没生成，请刷新创建记录后重试",
  print: "箱唛不存在或还没生成，请刷新创建记录后重试",
  list: "待创建货件不存在或已变化，请刷新",
  records: "创建记录不存在或不在你的数据范围内，请刷新",
};

const CONFLICT_BY_ACTION: Record<CreationAction, string> = {
  create: "打包单、装箱或分票已变化（或箱子已被占用），请刷新后重新核对分箱",
  preview: "打包单、装箱或分票已变化，请刷新后重新核对分箱",
  defaults: "打包单或店铺默认值已变化，请刷新后重试",
  retry: "这批货件状态已变化，请刷新创建记录后再操作",
  reconcile: "记录状态已变化，请刷新创建记录后再试",
  labels: "记录状态已变化，请刷新创建记录后再试",
  download: "记录状态已变化，请刷新创建记录后再试",
  print: "记录状态已变化，请刷新创建记录后再试",
  list: "筛选条件不对，请重置筛选后再试",
  records: "创建记录已变化，请刷新后重试",
};

const UNAVAILABLE_BY_ACTION: Record<CreationAction, string> = {
  create: "Walmart 公共网关暂不可用，请稍后再试",
  preview: "Walmart 公共网关暂不可用，请稍后再试",
  defaults: "服务暂时不可用，请稍后再试",
  retry: "Walmart 公共网关或写入服务暂不可用，请稍后再试",
  reconcile: "货件回查服务暂不可用，请稍后再试",
  labels: "箱唛服务暂不可用，请稍后再试",
  download: "箱唛下载服务暂不可用，请稍后再试",
  print: "箱唛打印服务暂不可用，请稍后再试",
  list: "待创建货件服务暂不可用，请稍后再试",
  records: "创建记录服务暂不可用，请稍后再试",
};

/** 按动作映射错误；新增/已知 WFS 错误码优先，其余按 HTTP 状态与动作给安全通用提示。 */
export function creationError(error: unknown, action: CreationAction = "create"): string {
  if (error instanceof BackendRequestError) {
    const code = error.code;
    if (code) {
      if (code === "WFS_LABEL_UNAVAILABLE") {
        return action === "labels"
          ? UNAVAILABLE_BY_ACTION.labels
          : "货件已创建，箱唛获取失败，请补取箱唛";
      }
      if (code === "WFS_BOXES_OCCUPIED_OR_INVALID") {
        return action === "retry"
          ? "箱子已被其他货件占用，不能重试，请刷新后重新核对分箱"
          : "箱子已被其他货件占用，请刷新后重新选择";
      }
      if (code === "WFS_ADDRESS_CHANGED") return "发货地址已变化，请重新选择并核对分箱";
      if (code === "WFS_TEST_ORDER") return "测试单仅可模拟，无法提交到店铺";
      const known = KNOWN_WFS_ERRORS[code];
      if (known) return known;
    }
    if (error.status === 401) return "登录已失效，请重新登录";
    if (error.status === 403) {
      return error.code === "DATA_SCOPE_DENIED"
        ? "这家店铺或打包单不在你的数据范围内"
        : FORBIDDEN_BY_ACTION[action];
    }
    if (error.status === 404) return MISSING_BY_ACTION[action];
    if (error.status === 409) return CONFLICT_BY_ACTION[action];
    if (error.status === 422) {
      if (action === "create" || action === "preview" || action === "defaults") {
        return "请检查箱数分配、发货地址和预计到仓日期";
      }
      return "请求参数不对，请刷新后重试";
    }
    if (error.status === 429) return "操作太频繁，请稍后再试";
    if (error.kind === "timeout" || error.kind === "network") {
      if (action === "create" || action === "retry" || action === "reconcile" || action === "labels") {
        return "网络请求未确认结果，请刷新创建记录或等待回查核实，切勿重复创建";
      }
      return "网络异常，请检查网络后重试";
    }
    if (error.status >= 500) return UNAVAILABLE_BY_ACTION[action];
  }
  return FALLBACK_BY_ACTION[action];
}
