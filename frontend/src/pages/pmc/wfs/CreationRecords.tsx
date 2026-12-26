/** 一个打包单的创建记录（C2b / WM-SSH-02）：每次确认创建一条，展开看每票的单号、货件号、FC、投递状态与箱唛。
 * 01 实际契约：只有 GET /creation-operations/{ident} 详情响应的 meta.capabilities 决定该操作的 retry/reconcile/labels，
 * 列表 / actions 响应的 meta 不含 capabilities；每个操作按各自详情（快照/版本/店铺）独立判定，详情未载入或失败时 fail-closed。
 * 权威 tickets 字段优先用详情数据；已存 READY PDF 的下载/打印只看 download / print 权限，不依赖能力或详情。 */
import { useQueries, useQuery } from "@tanstack/react-query";
import { Alert, Button, Modal, Space, Table, Tag, Typography, type TableProps } from "antd";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  creationError, creationLabels, downloadCreationLabel, getCreationOperation, listCreationOperations,
  operationRetryView, printCreationLabel, reconcileApplicable, recoverCreation, ticketDeliveryView,
  type CreationOperation, type RecoverAction, type TicketRead,
} from "./creationApi";
import {
  AUTHORITY_MISSING_TEXT, CAPABILITY_MISSING_TEXT, capabilityReasonText, deliveryStateText,
  isUuid, parseCapabilities, type BoardRow, type PartialCapabilities,
} from "./pendingCreationApi";
import { boardLink } from "./shipmentBoardApi";

const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—";
const DETAIL_PENDING_TEXT = "正在获取操作详情与能力，暂不能重试、回查或补取箱唛";
const DETAIL_REFRESHING_TEXT = "正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛";
const DETAIL_MISSING_TEXT = "未获取到操作详情与能力，暂不能重试、回查或补取箱唛";
const DETAIL_IDENTITY_TEXT = "操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛";
const ORDER_IDENTITY_TEXT = "当前所选订单身份无效，已拒绝加载与操作创建记录";
const OPERATIONS_IDENTITY_TEXT = "部分操作记录身份信息不完整或与当前打包单不一致，已拒绝展示与操作";
const LINKED_UNCONFIRMED_TITLE = "关联未确认 / 关联证据不足（已限制展示与操作）";
const LINKED_UNCONFIRMED_DETAIL = "以下候选关联记录已拒绝展示与操作（不含其票据、货件与动作）：";
const detailFailedText = (error: unknown) => `操作详情加载失败，暂不能重试、回查或补取箱唛：${creationError(error, "records")}`;
const detailUnconfirmedTicketText = (reason: string) => {
  if (reason === DETAIL_REFRESHING_TEXT) return "详情刷新中，投递与重试待确认";
  if (reason === DETAIL_PENDING_TEXT) return "详情加载中，投递与重试待确认";
  if (reason === DETAIL_IDENTITY_TEXT) return "详情响应与当前操作不一致，投递与重试待确认";
  if (reason === DETAIL_MISSING_TEXT) return "未获取到完整详情，投递与重试待确认";
  if (reason === CAPABILITY_MISSING_TEXT) return "详情能力未提供，投递与重试待确认";
  if (reason.startsWith("操作详情加载失败")) return "详情加载失败，投递与重试待确认";
  return "详情待确认，暂不展示重试";
};

interface OperationDetailState {
  data?: CreationOperation;
  capabilities?: PartialCapabilities;
  /** 仅当前 queryKey 的成功、非 pending、非 fetching、无 error、身份有效且 capabilities 可解析的详情才可用于写操作。 */
  fresh: boolean;
  /** 响应存在但操作 id / order_id 不匹配、缺失或畸形：整条详情拒用。 */
  identityInvalid: boolean;
  fetching: boolean;
  refetching: boolean;
  error?: unknown;
  pending: boolean;
  refetch: () => Promise<unknown>;
}

const asOperation = (value: unknown): CreationOperation | undefined => {
  if (!value || typeof value !== "object") return undefined;
  const candidate = value as Partial<CreationOperation>;
  if (!isUuid(candidate.id) || !isUuid(candidate.order_id) || !Array.isArray(candidate.tickets)) return undefined;
  return candidate as CreationOperation;
};
const isValidListOperation = (value: unknown): value is CreationOperation => !!asOperation(value);
const normalizeOperation = (op: CreationOperation): CreationOperation => ({
  ...op,
  tickets: (Array.isArray(op.tickets) ? op.tickets : []).map((ticket) => ({
    ...ticket,
    shipments: Array.isArray(ticket.shipments) ? ticket.shipments : [],
  })),
});

const nonEmptyText = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0 && value.trim() === value;
const isPositiveInteger = (value: unknown): value is number =>
  typeof value === "number" && Number.isInteger(value) && value > 0;
interface LinkedBoxContext {
  occupiedBoxes: number;
  occupiedLineIds: string[];
  boxVersion: number;
  lineBoxes: Record<string, number>;
  lineNoById: Record<string, number>;
  orderSku: string;
}
interface LinkedEvidence {
  box: LinkedBoxContext;
  ticketIds: string[];
  lineIds: string[];
  totalBoxes: number;
  detailSignature: string;
}
interface LinkedEvaluation { evidence?: LinkedEvidence; reason?: string }
interface LinkedCandidate extends LinkedEvaluation { op: CreationOperation }

const sameIdSet = (left: readonly string[], right: readonly string[]): boolean =>
  left.length === right.length && left.every((id, index) => id === right[index]);
const normalizeIdSet = (ids: readonly string[]): string[] => Array.from(new Set(ids)).sort();
const RANGE_STABLE_FIELDS = [
  "order_id", "pk", "sku", "box_version", "line_id", "line_no", "start", "end", "boxes",
  "units_per_box", "units", "length_cm", "width_cm", "height_cm", "gross_weight_kg",
] as const;

const canonicalRange = (value: unknown): Record<string, unknown> => {
  if (!value || typeof value !== "object") return { __invalid: typeof value };
  const range = value as Record<string, unknown>;
  const normalized: Record<string, unknown> = {};
  for (const field of RANGE_STABLE_FIELDS) {
    if (range[field] !== undefined) normalized[field] = range[field];
  }
  return normalized;
};
/** 列表/详情票据静态身份与分箱签名：忽略 state/delivery_state/retry_allowed/shipments/error 等动态字段。 */
const ticketStaticSignature = (tickets: unknown): string => {
  if (!Array.isArray(tickets)) return JSON.stringify({ tickets: null });
  const normalized = tickets.map((value) => {
    if (!value || typeof value !== "object") return JSON.stringify({ __invalid: typeof value });
    const ticket = value as Record<string, unknown>;
    const allocation = ticket.allocation && typeof ticket.allocation === "object"
      ? ticket.allocation as Record<string, unknown>
      : null;
    const ranges = allocation && Array.isArray(allocation.ranges) ? allocation.ranges : null;
    const shape: Record<string, unknown> = { id: ticket.id, number: ticket.number };
    if (allocation) {
      shape.allocation = {
        number: allocation.number,
        boxes: allocation.boxes,
        units: allocation.units,
        ranges: ranges ? ranges.map(canonicalRange).map((range) => JSON.stringify(range)).sort() : null,
      };
    } else {
      shape.allocation = null;
    }
    return JSON.stringify(shape);
  }).sort();
  return JSON.stringify({ tickets: normalized });
};

interface SecondaryRangeValidation {
  ok: boolean;
  reason?: string;
  linkedTicketIds?: string[];
  lineIds?: string[];
  totalBoxes?: number;
}

/** 校验 op 所有票据中 order_id===所选副单的每个 range（占用行/版本/边界/箱段不重叠/去重箱数上限）。 */
const validateSecondaryRanges = (op: CreationOperation, orderId: string, box: LinkedBoxContext): SecondaryRangeValidation => {
  if (!Array.isArray(op.tickets)) return { ok: false, reason: "操作票据信息不完整，关联记录暂不能确认" };
  const seenTicketIds = new Set<string>();
  const seenBoxKeys = new Set<string>();
  const linkedTicketIds: string[] = [];
  const lineIds: string[] = [];
  let hasSelectedRange = false;
  for (const rawTicket of op.tickets) {
    if (!rawTicket || typeof rawTicket !== "object") return { ok: false, reason: "操作票据信息不完整，关联记录暂不能确认" };
    const ticket = rawTicket as unknown as Record<string, unknown>;
    if (!isUuid(ticket.id)) return { ok: false, reason: "操作票据身份信息不完整，关联记录暂不能确认" };
    if (seenTicketIds.has(ticket.id)) return { ok: false, reason: "操作票据标识重复或冲突，关联记录暂不能确认" };
    seenTicketIds.add(ticket.id);
    if (typeof ticket.number !== "number" || !Number.isFinite(ticket.number)) {
      return { ok: false, reason: "操作票据票号信息不完整，关联记录暂不能确认" };
    }
    const allocation = ticket.allocation && typeof ticket.allocation === "object"
      ? ticket.allocation as Record<string, unknown>
      : undefined;
    if (!allocation || !Array.isArray(allocation.ranges)
      || typeof allocation.boxes !== "number" || !Number.isFinite(allocation.boxes)
      || typeof allocation.units !== "number" || !Number.isFinite(allocation.units)) {
      return { ok: false, reason: "操作票据分箱信息不完整，关联记录暂不能确认" };
    }
    let ticketHasSelected = false;
    for (const rawRange of allocation.ranges) {
      if (!rawRange || typeof rawRange !== "object") return { ok: false, reason: "操作分箱范围信息不完整，关联记录暂不能确认" };
      const range = rawRange as Record<string, unknown>;
      if (range.order_id !== orderId) continue;
      ticketHasSelected = true;
      hasSelectedRange = true;
      if (!isUuid(range.order_id) || !isUuid(range.line_id)) {
        return { ok: false, reason: "关联票的分箱行 line_id 缺失或非法，关联记录暂不能确认" };
      }
      if (!box.occupiedLineIds.includes(range.line_id)) {
        return { ok: false, reason: "关联票的分箱行不在当前所选订单占箱行内，关联记录暂不能确认" };
      }
      const lineBoxes = box.lineBoxes[range.line_id];
      if (!isPositiveInteger(lineBoxes)) {
        return { ok: false, reason: "关联票的分箱行不在所选订单箱规行内，关联记录暂不能确认" };
      }
      if (typeof range.sku !== "string" || range.sku.length === 0 || range.sku !== box.orderSku) {
        return { ok: false, reason: "关联票的分箱 SKU 与所选订单不一致，关联记录暂不能确认" };
      }
      const expectedLineNo = box.lineNoById[range.line_id];
      if (!isPositiveInteger(expectedLineNo) || range.line_no !== expectedLineNo) {
        return { ok: false, reason: "关联票的分箱行号与所选订单箱规行不一致，关联记录暂不能确认" };
      }
      if (range.box_version !== box.boxVersion) {
        return { ok: false, reason: "关联票的分箱版本与所选订单箱规不一致，关联记录暂不能确认" };
      }
      const { start, end, boxes } = range;
      if (!isPositiveInteger(start) || !isPositiveInteger(end) || !isPositiveInteger(boxes)) {
        return { ok: false, reason: "关联票的分箱范围 start/end/boxes 非法，关联记录暂不能确认" };
      }
      if (start > end) return { ok: false, reason: "关联票的分箱范围 start 大于 end，关联记录暂不能确认" };
      if (boxes !== end - start + 1) {
        return { ok: false, reason: "关联票的分箱范围 boxes 与 start/end 不一致，关联记录暂不能确认" };
      }
      if (end > lineBoxes) {
        return { ok: false, reason: "关联票的分箱范围超出所选订单行内箱数，关联记录暂不能确认" };
      }
      for (let ordinal = start; ordinal <= end; ordinal += 1) {
        const key = `${range.line_id}:${range.box_version}:${ordinal}`;
        if (seenBoxKeys.has(key)) return { ok: false, reason: "副单分箱箱段重叠或重复，关联记录暂不能确认" };
        seenBoxKeys.add(key);
      }
      lineIds.push(range.line_id);
    }
    if (ticketHasSelected) linkedTicketIds.push(ticket.id);
  }
  if (!hasSelectedRange || linkedTicketIds.length === 0) {
    return { ok: false, reason: "关联票的分箱范围未包含当前所选订单，关联记录暂不能确认" };
  }
  const totalBoxes = seenBoxKeys.size;
  if (totalBoxes > box.occupiedBoxes) {
    return { ok: false, reason: "副单分箱箱数超过当前所选订单占箱数，关联记录暂不能确认" };
  }
  return {
    ok: true,
    linkedTicketIds: normalizeIdSet(linkedTicketIds),
    lineIds: normalizeIdSet(lineIds),
    totalBoxes,
  };
};

const sameLinkedEvidence = (left: LinkedEvidence, right: LinkedEvidence): boolean => {
  if (!sameIdSet(left.ticketIds, right.ticketIds) || !sameIdSet(left.lineIds, right.lineIds)) return false;
  if (left.totalBoxes !== right.totalBoxes || left.detailSignature !== right.detailSignature) return false;
  if (left.box.occupiedBoxes !== right.box.occupiedBoxes || left.box.boxVersion !== right.box.boxVersion) return false;
  if (left.box.orderSku !== right.box.orderSku) return false;
  if (!sameIdSet(normalizeIdSet(left.box.occupiedLineIds), normalizeIdSet(right.box.occupiedLineIds))) return false;
  const leftKeys = Object.keys(left.box.lineBoxes).sort();
  const rightKeys = Object.keys(right.box.lineBoxes).sort();
  if (!sameIdSet(leftKeys, rightKeys)) return false;
  return leftKeys.every((key) => left.box.lineBoxes[key] === right.box.lineBoxes[key]
    && left.box.lineNoById[key] === right.box.lineNoById[key]);
};

/** 副单关联预检（a+b+c）：只认当前新鲜 /rows 与新鲜列表结果，不接受旧缓存、旧详情或仅凭历史 ranges。 */
const evaluateLinkedEvidence = (
  op: CreationOperation,
  orderId: string,
  rows: readonly BoardRow[],
  rowsFresh: boolean,
  rowsError: boolean,
  listFresh: boolean,
): LinkedEvaluation => {
  if (!isUuid(orderId) || !isUuid(op.id) || !isUuid(op.order_id) || !Array.isArray(op.tickets)) {
    return { reason: "操作或订单身份信息不完整，关联记录暂不能确认" };
  }
  if (!listFresh) return { reason: "创建记录列表正在刷新或加载失败，关联记录暂不能确认" };
  if (!rowsFresh) {
    return { reason: rowsError ? "当前待创建货件列表加载失败或已过期，关联记录暂不能确认" : "当前待创建货件列表正在刷新或未就绪，关联记录暂不能确认" };
  }
  const pendingForSelected = rows.filter((r) => r && r.kind === "pending" && (r.order_id === orderId || r.pending?.order?.id === orderId));
  if (pendingForSelected.length === 0) return { reason: "当前待创建货件列表缺少所选订单的待创建行，关联记录暂不能确认" };
  if (pendingForSelected.length > 1) return { reason: "当前待创建货件列表中所选订单的待创建行重复或冲突，关联记录暂不能确认" };
  const selected = pendingForSelected[0];
  if (selected.kind !== "pending" || selected.order_id !== orderId || !selected.pending || !selected.pending.order || selected.pending.order.id !== orderId) {
    return { reason: "所选订单待创建行的身份或订单绑定不一致，关联记录暂不能确认" };
  }
  const pendingOrder = selected.pending.order;
  const selectedStore = selected.store_id;
  const orderStore = pendingOrder.store_id;
  if (!nonEmptyText(selectedStore) || !nonEmptyText(orderStore) || selectedStore !== orderStore) {
    return { reason: "所选订单待创建行的店铺信息缺失或冲突，关联记录暂不能确认" };
  }
  const sourceAccountRef = pendingOrder.source_account_ref;
  if (!nonEmptyText(sourceAccountRef)) return { reason: "所选订单待创建行的来源账号缺失，关联记录暂不能确认" };
  const orderSku = (pendingOrder as unknown as Record<string, unknown>).sku;
  if (typeof orderSku !== "string" || orderSku.length === 0 || orderSku.trim() !== orderSku) {
    return { reason: "所选订单待创建行 SKU 缺失或非法，关联记录暂不能确认" };
  }
  const occupiedBoxes = selected.pending.occupied_boxes;
  const occupiedLineIds = selected.pending.occupied_line_ids;
  if (!isPositiveInteger(occupiedBoxes)) {
    return { reason: "列表或当前占箱证据不足（occupied_boxes 缺失或非正整数），关联记录暂不能确认" };
  }
  if (!Array.isArray(occupiedLineIds) || occupiedLineIds.length === 0 || !occupiedLineIds.every((lineId) => isUuid(lineId))) {
    return { reason: "列表或当前占箱证据不足（occupied_line_ids 缺失或含非法行），关联记录暂不能确认" };
  }
  const rawBoxSet = (pendingOrder as unknown as Record<string, unknown>).box_set;
  if (!rawBoxSet || typeof rawBoxSet !== "object") {
    return { reason: "所选订单箱规版本或行信息缺失，关联记录暂不能确认" };
  }
  const boxSet = rawBoxSet as Record<string, unknown>;
  const boxVersion = boxSet.version;
  if (!isPositiveInteger(boxVersion)) {
    return { reason: "所选订单箱规版本缺失或非法，关联记录暂不能确认" };
  }
  const rawBoxLines = boxSet.lines;
  if (!Array.isArray(rawBoxLines) || rawBoxLines.length === 0) {
    return { reason: "所选订单箱规行信息缺失或非法，关联记录暂不能确认" };
  }
  const lineBoxes: Record<string, number> = {};
  const lineNoById: Record<string, number> = {};
  for (const rawLine of rawBoxLines) {
    if (!rawLine || typeof rawLine !== "object") return { reason: "所选订单箱规行信息缺失或非法，关联记录暂不能确认" };
    const line = rawLine as Record<string, unknown>;
    if (!isUuid(line.id) || !isPositiveInteger(line.boxes) || !isPositiveInteger(line.line_no)) {
      return { reason: "所选订单箱规行身份、箱数或行号非法，关联记录暂不能确认" };
    }
    if (lineBoxes[line.id] !== undefined) return { reason: "所选订单箱规行重复或冲突，关联记录暂不能确认" };
    lineBoxes[line.id] = line.boxes;
    lineNoById[line.id] = line.line_no;
  }
  const boxContext: LinkedBoxContext = {
    occupiedBoxes,
    occupiedLineIds: normalizeIdSet(occupiedLineIds),
    boxVersion,
    lineBoxes,
    lineNoById,
    orderSku,
  };

  const rangeValidation = validateSecondaryRanges(op, orderId, boxContext);
  if (!rangeValidation.ok || !rangeValidation.linkedTicketIds || !rangeValidation.lineIds || rangeValidation.totalBoxes === undefined) {
    return { reason: rangeValidation.reason ?? "副单分箱范围未确认，关联记录暂不能确认" };
  }

  const opShipmentRows = rows.filter((r) => r && r.kind === "shipment" && r.ticket && r.ticket.operation_id === op.id);
  // 该操作的每一条当前货件行都必须一致且票据属于该操作；任一畸形/冲突即 fail-closed。
  for (const shipmentRow of opShipmentRows) {
    const ticketRow = shipmentRow.ticket;
    if (!ticketRow
      || !isUuid(ticketRow.operation_id) || ticketRow.operation_id !== op.id
      || !isUuid(ticketRow.ticket_id) || !isUuid(ticketRow.order_id) || !isUuid(shipmentRow.order_id)
      || shipmentRow.order_id !== op.order_id || ticketRow.order_id !== op.order_id
      || !op.tickets.some((t) => t && typeof t === "object" && t.id === ticketRow.ticket_id)) {
      return { reason: "该操作的独立货件行票据或主单身份不一致，关联记录暂不能确认" };
    }
    if (shipmentRow.store_id !== selectedStore || ticketRow.store_id !== selectedStore) {
      return { reason: "该操作的独立货件行店铺与所选订单待创建行不一致，关联记录暂不能确认" };
    }
    if (ticketRow.source_account_ref !== sourceAccountRef) {
      return { reason: "该操作的独立货件行来源账号与所选订单待创建行不一致，关联记录暂不能确认" };
    }
  }
  // 每张关联票（可多张）都必须至少有一条当前一致的独立货件行；同一关联票多条一致行允许。
  for (const linkedTicketId of rangeValidation.linkedTicketIds) {
    if (!opShipmentRows.some((r) => r.ticket?.ticket_id === linkedTicketId)) {
      return { reason: "当前待创建货件列表缺少该操作的独立货件行（关联票），关联记录暂不能确认" };
    }
  }
  return {
    evidence: {
      box: boxContext,
      ticketIds: rangeValidation.linkedTicketIds,
      lineIds: rangeValidation.lineIds,
      totalBoxes: rangeValidation.totalBoxes,
      detailSignature: ticketStaticSignature(op.tickets),
    },
  };
};

/** 详情重新核验：票据集合与全部静态分箱字段必须与当前列表严格一致，且副单 ranges 仍通过占用/边界/重叠/上限校验。 */
const linkedDetailMatches = (detailOp: CreationOperation, evidence: LinkedEvidence, orderId: string): boolean => {
  if (!detailOp || !Array.isArray(detailOp.tickets) || !isUuid(orderId)) return false;
  if (ticketStaticSignature(detailOp.tickets) !== evidence.detailSignature) return false;
  const validation = validateSecondaryRanges(detailOp, orderId, evidence.box);
  if (!validation.ok || !validation.linkedTicketIds || !validation.lineIds || validation.totalBoxes === undefined) return false;
  if (!sameIdSet(validation.linkedTicketIds, evidence.ticketIds)) return false;
  if (!sameIdSet(validation.lineIds, evidence.lineIds)) return false;
  return validation.totalBoxes === evidence.totalBoxes;
};

const linkedDetailBlockedReason = (detail: OperationDetailState | undefined, evidence: LinkedEvidence, orderId: string): string | undefined => {
  if (!detail) return "正在获取关联操作详情与能力，关联记录暂不能确认";
  if (detail.error) return `关联操作详情加载失败，关联记录暂不能确认：${creationError(detail.error, "records")}`;
  if (detail.identityInvalid) return "关联操作详情响应与当前操作不一致，已限制展示与操作";
  if (detail.pending || detail.refetching) return detail.refetching ? "正在重新获取关联操作详情与能力，关联记录暂不能确认" : "正在获取关联操作详情与能力，关联记录暂不能确认";
  if (!detail.data) return "未获取到关联操作详情，关联记录暂不能确认";
  if (!detail.capabilities) return `关联操作详情未提供安全能力信息：${CAPABILITY_MISSING_TEXT}`;
  if (!detail.fresh) return "关联操作详情尚未确认，关联记录暂不能确认";
  if (!linkedDetailMatches(detail.data, evidence, orderId)) return "关联操作详情中的关联票或分箱范围与当前关联不一致，已限制展示与操作";
  return undefined;
};

export default function CreationRecords({
  orderId, storeId, rows = [], rowsFresh = false, rowsError = false,
  scope, permissions = [], canRecover, canViewBoard = false, onClose, onRefresh,
}: {
  orderId: string; storeId?: string;
  /** 当前 /rows 结果及查询状态（仅用于副单关联证据，主单入口不依赖）。 */
  rows?: readonly BoardRow[]; rowsFresh?: boolean; rowsError?: boolean;
  scope: string; canRecover: (action: string) => boolean; canViewBoard?: boolean;
  /** 查看者权限签名纳入列表/详情 queryKey，撤权/恢复时不复用旧权限下的 capabilities / tickets。 */
  permissions?: readonly string[];
  onClose: () => void; onRefresh: () => Promise<unknown>;
}) {
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState<string>();
  const [error, setError] = useState<string>();
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const permissionSignature = [...permissions].sort().join("|");
  const validOrderId = isUuid(orderId);
  const query = useQuery({
    queryKey: ["wfs-creation-records", scope, permissionSignature, orderId, page],
    queryFn: ({ signal }) => {
      if (!validOrderId) return Promise.reject(new Error("invalid order id"));
      return listCreationOperations(orderId, page, signal);
    },
    enabled: validOrderId,
    refetchInterval: 15000,
    refetchOnMount: "always",
    gcTime: 0,
    retry: false,
  });
  const listFresh = validOrderId && query.status === "success" && !query.isPending && !query.isFetching
    && !query.isError && !query.error && !!query.data;
  const rawItems = validOrderId && Array.isArray(query.data?.data.items) ? query.data.data.items : [];
  const primaryOps: CreationOperation[] = [];
  const secondaryCandidates: LinkedCandidate[] = [];
  let invalidOperationCount = 0;
  for (const item of rawItems) {
    if (!isValidListOperation(item)) { invalidOperationCount += 1; continue; }
    const normalized = normalizeOperation(item);
    if (normalized.order_id === orderId) primaryOps.push(normalized);
    else {
      const evaluated = evaluateLinkedEvidence(normalized, orderId, rows, rowsFresh, rowsError, listFresh);
      secondaryCandidates.push({ op: normalized, ...evaluated });
    }
  }
  const requestable: { op: CreationOperation; linked?: LinkedEvidence }[] = [
    ...primaryOps.map((op) => ({ op })),
    ...secondaryCandidates.filter((candidate) => !!candidate.evidence).map((candidate) => ({ op: candidate.op, linked: candidate.evidence })),
  ];
  const detailQueries = useQueries({
    queries: requestable.map(({ op, linked }) => ({
      queryKey: ["wfs-creation-operation", scope, permissionSignature, op.id],
      queryFn: ({ signal }: { signal: AbortSignal }) => {
        if (!validOrderId || !isUuid(orderId) || !isUuid(op.id) || !isUuid(op.order_id)) {
          return Promise.reject(new Error("invalid operation identity"));
        }
        if (linked) {
          if (!linked.ticketIds.length || !linked.ticketIds.every((ticketId) => isUuid(ticketId))
            || !linked.lineIds.length || !linked.lineIds.every((lineId) => isUuid(lineId))
            || !linked.detailSignature) {
            return Promise.reject(new Error("invalid linked evidence"));
          }
        } else if (op.order_id !== orderId) {
          return Promise.reject(new Error("invalid primary operation identity"));
        }
        return getCreationOperation(op.id, signal);
      },
      refetchInterval: 15000,
      refetchOnMount: "always",
      gcTime: 0,
      retry: false,
    })),
  });
  const details = new Map<string, OperationDetailState>();
  requestable.forEach(({ op }, index) => {
    const result = detailQueries[index];
    const envelope = result?.data;
    const rawData = envelope ? asOperation(envelope.data) : undefined;
    const identityOk = !!rawData && rawData.id === op.id && rawData.order_id === op.order_id;
    const identityInvalid = !!envelope && !identityOk;
    const detailData = identityOk && rawData ? normalizeOperation(rawData) : undefined;
    const parsedCapabilities = envelope && identityOk ? parseCapabilities(envelope.meta) : undefined;
    const fetching = result?.isFetching === true;
    const pending = result?.isPending === true;
    const error = result?.error ?? undefined;
    const dataFresh = !!result && result.status === "success" && !pending && !fetching && !error
      && !!envelope && identityOk && !!detailData;
    details.set(op.id, {
      data: detailData,
      capabilities: parsedCapabilities,
      fresh: dataFresh && !!parsedCapabilities,
      identityInvalid,
      fetching,
      refetching: fetching && !pending,
      error,
      pending,
      refetch: async () => { if (result?.refetch) await result.refetch(); },
    });
  });
  const confirmedSecondaryIds = new Set<string>();
  const restrictedLinked: { op: CreationOperation; reason: string }[] = [];
  for (const candidate of secondaryCandidates) {
    if (!candidate.evidence) {
      restrictedLinked.push({ op: candidate.op, reason: candidate.reason ?? "关联证据不足，已限制展示与操作" });
      continue;
    }
    const reason = linkedDetailBlockedReason(details.get(candidate.op.id), candidate.evidence, orderId);
    if (reason) restrictedLinked.push({ op: candidate.op, reason });
    else confirmedSecondaryIds.add(candidate.op.id);
  }
  const operations: CreationOperation[] = [
    ...primaryOps,
    ...secondaryCandidates.filter((candidate) => confirmedSecondaryIds.has(candidate.op.id)).map((candidate) => candidate.op),
  ];
  const requestableById = new Map<string, { op: CreationOperation; linked?: LinkedEvidence }>();
  for (const entry of requestable) if (!requestableById.has(entry.op.id)) requestableById.set(entry.op.id, entry);
  const refreshEligibleIds = new Set<string>([
    ...primaryOps.map((op) => op.id),
    ...secondaryCandidates.filter((candidate) => !!candidate.evidence).map((candidate) => candidate.op.id),
  ]);
  const refreshEligibleRef = useRef<Set<string>>(new Set());
  const detailRefreshRef = useRef<Map<string, OperationDetailState>>(new Map());
  useEffect(() => {
    refreshEligibleRef.current = refreshEligibleIds;
    detailRefreshRef.current = details;
  });

  const detailBlockedReasonFor = (detail: OperationDetailState | undefined): string | undefined => {
    if (!detail) return DETAIL_PENDING_TEXT;
    if (detail.error) return detailFailedText(detail.error);
    if (detail.identityInvalid) return DETAIL_IDENTITY_TEXT;
    if (detail.pending || detail.refetching) return detail.refetching ? DETAIL_REFRESHING_TEXT : DETAIL_PENDING_TEXT;
    if (!detail.data) return DETAIL_MISSING_TEXT;
    if (!detail.capabilities) return CAPABILITY_MISSING_TEXT;
    if (!detail.fresh) return DETAIL_MISSING_TEXT;
    return undefined;
  };

  const act = async (id: string, action: RecoverAction) => {
    // 防御性早退：未确认（挂起/刷新/失败/身份不符/非法 UUID/缺能力/无权限）时绝不发送动作请求。
    if (!validOrderId || !isUuid(orderId) || !isUuid(id)) return;
    const entry = requestableById.get(id);
    if (!entry || !isUuid(entry.op.id) || !isUuid(entry.op.order_id)) return;
    const detail = details.get(id);
    if (!detail || !detail.fresh || detail.error || !detail.data || !detail.capabilities || !canRecover(action)) return;
    if (detail.data.id !== id || detail.data.order_id !== entry.op.order_id) return;
    if (entry.linked) {
      const recheck = evaluateLinkedEvidence(entry.op, orderId, rows, rowsFresh, rowsError, listFresh);
      if (!recheck.evidence || !sameLinkedEvidence(recheck.evidence, entry.linked)) return;
      if (!linkedDetailMatches(detail.data, recheck.evidence, orderId)) return;
    }
    if (action === "retry") {
      const view = operationRetryView(detail.data);
      if (!view.authoritative || view.hasUnresolved || view.retryableCount === 0) return;
    }
    if (action === "reconcile" && (detail.capabilities.reconcile?.enabled !== true || !reconcileApplicable(detail.data))) return;
    if (action === "labels") {
      if (detail.capabilities.labels?.enabled !== true) return;
      if (!detail.data.tickets.some((t) => t.shipments.some((s) => s.label_state === "FAILED"))) return;
    }
    setBusy(`op:${id}:${action}`); setError(undefined);
    try {
      // actions 响应 meta 不含 capabilities；不合并其 meta，成功后重新拉取列表与详情。
      await recoverCreation(id, action);
      await Promise.all([query.refetch(), detail?.refetch() ?? Promise.resolve()]);
      await onRefresh();
    } catch (e) { setError(creationError(e, action)); }
    finally { setBusy(undefined); }
  };
  const refreshAll = async () => {
    const previousDetailIds = new Set(detailRefreshRef.current.keys());
    await Promise.allSettled([query.refetch(), onRefresh()]);
    // 等列表与当前 /rows 刷新后的渲染再决定是否重取详情，释放/移除后的旧关联不再请求详情。
    await new Promise((resolve) => setTimeout(resolve, 0));
    const eligible = refreshEligibleRef.current;
    await Promise.all(Array.from(detailRefreshRef.current.entries())
      .filter(([id]) => previousDetailIds.has(id) && eligible.has(id))
      .map(([, detail]) => detail.refetch()));
  };
  const fileAction = async (key: string, kind: "download" | "print", action: () => Promise<void>) => {
    setBusy(key); setError(undefined);
    try { await action(); }
    catch (e) { setError(creationError(e, kind)); }
    finally { setBusy(undefined); }
  };

  const shipmentCell = (op: CreationOperation): NonNullable<TableProps<TicketRead>["columns"]> => [{
    title: "货件号 · FC · 平台状态 · 箱唛", render: (_: unknown, t: TicketRead) => t.shipments.length ? t.shipments.map((s) => {
      const shipKey = `shipment:${op.id}:${s.shipment_id}`;
      return <div key={s.shipment_id}>
        <strong>{s.shipment_id}</strong>
        {canViewBoard && <> <Link to={boardLink(s.shipment_id, storeId)}>去货件看板</Link></>}
        {" · "}{s.fc ?? "FC 待返回"}{" · "}
        {s.label_state === "READY" ? <>
          箱唛已就绪
          {canRecover("download") && <Button type="link" size="small" disabled={busy === `download:${shipKey}`} loading={busy === `download:${shipKey}`} onClick={() => void fileAction(`download:${shipKey}`, "download", () => downloadCreationLabel(op.id, s.shipment_id))}>下载箱唛</Button>}
          {canRecover("print") && <Button type="link" size="small" disabled={busy === `print:${shipKey}`} loading={busy === `print:${shipKey}`} onClick={() => void fileAction(`print:${shipKey}`, "print", () => printCreationLabel(op.id, s.shipment_id))}>打印箱唛</Button>}
        </> : s.label_state === "FAILED" ? "箱唛获取失败" : s.label_state === "PENDING" ? "箱唛获取中" : "箱唛状态未提供"}
        <span className="wfs-create__sub">平台状态：{s.platform_status ?? "—"}</span>
      </div>;
    }) : "—",
  }];

  const ticketColumns = (op: CreationOperation, unconfirmedText?: string): NonNullable<TableProps<TicketRead>["columns"]> => [
    { title: "计划货件", dataIndex: "number" },
    { title: "单号", render: (_: unknown, t: TicketRead) => t.inbound_order_id ?? "提交后生成" },
    { title: "箱 / 件", render: (_: unknown, t: TicketRead) => `${t.allocation.boxes} / ${t.allocation.units}` },
    { title: "状态", render: (_: unknown, t: TicketRead) => <span>{creationLabels[t.state]}{t.state === "RUNNING" && t.polls !== null ? `（已查询 ${t.polls}/${t.max_polls} 次）` : ""}{t.error_message ? `：${t.error_message}` : ""}</span> },
    { title: "投递与重试", width: 230, render: (_: unknown, t: TicketRead) => {
      if (unconfirmedText) {
        return <span>
          <Tag bordered={false}>投递状态待确认</Tag>
          <span className="wfs-create__sub">{unconfirmedText}</span>
        </span>;
      }
      const view = ticketDeliveryView(t);
      return <span>
        <Tag bordered={false}>{view.deliveryState ? deliveryStateText[view.deliveryState] : "投递状态未提供"}</Tag>
        <span className="wfs-create__sub">{view.authoritative ? view.retryText : "未提供 delivery_state / retry_allowed，请更新后端或人工核实"}</span>
      </span>;
    } },
    ...shipmentCell(op),
  ];

  const renderOperationActions = (r: CreationOperation) => {
    const detail = details.get(r.id);
    const detailFresh = detail?.fresh === true;
    const caps = detailFresh ? detail?.capabilities : undefined;
    const displayOp = normalizeOperation(detail?.data ?? r);
    const detailBlockedReason = detailBlockedReasonFor(detail);
    const detailBlocked = detailBlockedReason !== undefined;
    const actionOp = detailFresh && !detailBlocked ? displayOp : normalizeOperation(r);
    const retryView = operationRetryView(actionOp);
    const reconcileNeeded = reconcileApplicable(actionOp);
    const labelsNeeded = actionOp.tickets.some((t) => t.shipments.some((s) => s.label_state === "FAILED"));
    const reconcileCap = caps?.reconcile;
    const labelsCap = caps?.labels;
    const retryCandidate = retryView.retryableCount > 0;
    const retryNotice = !detailBlocked && !retryView.authoritative ? AUTHORITY_MISSING_TEXT : undefined;
    const labelsBlockedReason = detailBlocked
      ? undefined
      : !retryView.authoritative
        ? AUTHORITY_MISSING_TEXT
        : !labelsCap
          ? CAPABILITY_MISSING_TEXT
          : !labelsCap.enabled
            ? capabilityReasonText("labels", labelsCap.reason_code)
            : undefined;
    const opBusy = !!busy && busy.startsWith(`op:${r.id}:`);
    return <Space direction="vertical" size={2}>
      {detailBlocked && <Typography.Text type="warning" className="wfs-create__reason">{detailBlockedReason}</Typography.Text>}
      {retryNotice && <Typography.Text type="warning" className="wfs-create__reason">{retryNotice}</Typography.Text>}
      {detailBlocked
        ? (retryCandidate && canRecover("retry") && <Button type="link" size="small" disabled>重试</Button>)
        : retryView.authoritative && retryView.retryableCount > 0
          ? <Space size={8} wrap>
            <Typography.Text>可重试 {retryView.retryableCount} 票</Typography.Text>
            {canRecover("retry")
              ? <Button type="link" size="small" disabled={opBusy} loading={busy === `op:${r.id}:retry`} onClick={() => void act(r.id, "retry")}>重试</Button>
              : <Typography.Text type="secondary">无重试权限</Typography.Text>}
          </Space>
          : retryView.authoritative && retryView.hasUnresolved
            ? <Typography.Text type="warning" className="wfs-create__reason">{retryView.blockReason}</Typography.Text>
            : null}
      {reconcileNeeded && (detailBlocked
        ? (canRecover("reconcile") && <Button type="link" size="small" disabled>立即回查</Button>)
        : reconcileCap?.enabled === true
          ? (canRecover("reconcile")
            ? <Button type="link" size="small" disabled={opBusy} loading={busy === `op:${r.id}:reconcile`} onClick={() => void act(r.id, "reconcile")}>立即回查</Button>
            : <Typography.Text type="secondary">无立即回查权限</Typography.Text>)
          : <Space size={4} wrap>
            <Button type="link" size="small" disabled>立即回查</Button>
            <Typography.Text type="warning" className="wfs-create__reason">
              {reconcileCap ? capabilityReasonText("reconcile", reconcileCap.reason_code) : CAPABILITY_MISSING_TEXT}
            </Typography.Text>
          </Space>)}
      {labelsNeeded && canRecover("labels") && (detailBlocked
        ? <Button type="link" size="small" disabled>补取箱唛</Button>
        : labelsBlockedReason === undefined
          ? <Button type="link" size="small" disabled={opBusy} loading={busy === `op:${r.id}:labels`} onClick={() => void act(r.id, "labels")}>补取箱唛</Button>
          : <Space size={4} wrap>
            <Button type="link" size="small" disabled>补取箱唛</Button>
            {labelsBlockedReason !== retryNotice && <Typography.Text type="warning" className="wfs-create__reason">{labelsBlockedReason}</Typography.Text>}
          </Space>)}
    </Space>;
  };

  const expandedRowKeys = operations.map((op) => op.id).filter((id) => !collapsed.has(id));

  return <Modal open width={1040} style={{ top: 24, maxWidth: "calc(100vw - 32px)" }} styles={{ body: { maxHeight: "calc(100dvh - 220px)", overflowY: "auto" } }}
    title="创建记录" onCancel={onClose} footer={<Button onClick={onClose}>关闭</Button>}>
    {(error || query.error) && <Alert type="error" showIcon message={error ?? creationError(query.error, "records")} />}
    {!validOrderId && <Alert type="warning" showIcon message={ORDER_IDENTITY_TEXT} />}
    {validOrderId && invalidOperationCount > 0 && <Alert type="warning" showIcon message={OPERATIONS_IDENTITY_TEXT} />}
    {validOrderId && restrictedLinked.length > 0 && <Alert
      type="warning" showIcon
      message={LINKED_UNCONFIRMED_TITLE}
      description={<div>
        <div>{LINKED_UNCONFIRMED_DETAIL}</div>
        {restrictedLinked.map((item, index) => (
          <div key={`${item.op.id}:${index}`}>{`操作 ${item.op.id} · 主单 ${item.op.order_id} · 原因：${item.reason}`}</div>
        ))}
      </div>}
    />}
    <Button onClick={() => void refreshAll()} disabled={!!busy}>刷新记录</Button>
    <Table size="small" rowKey="id" scroll={{ x: "max-content" }} loading={query.isFetching} dataSource={operations} pagination={{ current: page, pageSize: 10, total: query.data?.data.total, onChange: setPage }} columns={[
      { title: "确认创建", render: (_: unknown, r: CreationOperation) => `${r.created_by_name ?? r.created_by} · ${time(r.created_at)}` },
      { title: "状态", render: (_: unknown, r: CreationOperation) => {
        const displayOp = normalizeOperation(details.get(r.id)?.data ?? r);
        return <Tag>{creationLabels[displayOp.state]}</Tag>;
      } },
      { title: "计划票数 / 实际货件数", render: (_: unknown, r: CreationOperation) => {
        const displayOp = normalizeOperation(details.get(r.id)?.data ?? r);
        return `${displayOp.tickets.length} / ${displayOp.tickets.reduce((n, t) => n + t.shipments.length, 0)}`;
      } },
      { title: "投递与重试", width: 280, render: (_: unknown, r: CreationOperation) => renderOperationActions(r) },
    ]} expandable={{
      expandedRowKeys,
      onExpand: (expanded, record) => setCollapsed((prev) => {
        const next = new Set(prev);
        if (expanded) next.delete(record.id); else next.add(record.id);
        return next;
      }),
      expandedRowRender: (r) => {
        const detail = details.get(r.id);
        const blockedReason = detailBlockedReasonFor(detail);
        const displayOp = normalizeOperation(detail?.data ?? r);
        return <Table size="small" rowKey="id" pagination={false} scroll={{ x: "max-content" }} dataSource={displayOp.tickets} columns={ticketColumns(displayOp, blockedReason ? detailUnconfirmedTicketText(blockedReason) : undefined)} />;
      },
    }} />
  </Modal>;
}
