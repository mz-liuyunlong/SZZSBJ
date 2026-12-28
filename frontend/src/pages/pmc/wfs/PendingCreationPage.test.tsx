// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { BackendRequestError, backendDownload, backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import PendingCreationPage from "./PendingCreationPage";
import CreationRecords from "./CreationRecords";
import {
  CAPABILITY_MISSING_TEXT, rowQuery, type BoardMeta, type BoardRow, type BoardRowList,
  type Capabilities, type PendingRow, type TicketRow,
} from "./pendingCreationApi";
import type { AllocationPreview, CreationDefaults, CreationOperation, RecoverAction, TicketRead } from "./creationApi";

vi.mock("@/api/backendApi", () => {
  class MockBackendRequestError extends Error {
    status: number;
    code?: string;
    kind: string;
    responseFormat = "json";
    constructor(status: number, code: string, _requestId?: string, kind?: string) {
      super(code);
      this.status = status;
      this.code = code;
      this.kind = kind ?? (status === 0 ? "network" : status === 401 ? "authentication" : status === 403 ? "authorization" : status === 503 ? "gateway" : status >= 500 ? "server" : "http");
    }
  }
  return {
    BackendRequestError: MockBackendRequestError,
    backendRequest: vi.fn(),
    backendDownload: vi.fn(),
  };
});

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
  vi.mocked(backendDownload).mockResolvedValue(undefined);
});
afterEach(() => {
  cleanup();
  vi.mocked(backendRequest).mockReset();
  vi.mocked(backendDownload).mockReset();
});

const page = { key: "pmc_wfs_pending_packing", title: "待创建货件", path: "/pmc/wfs/pending-packing" } as unknown as NavigationPage;
const VIEW = "page:pmc:wfs-pending-packing:view";
const ACTION = (action: string) => `action:pmc:wfs-pending-packing:${action}`;
const permissionsFor = (...actions: string[]) => [VIEW, ...actions.map(ACTION)];

const allCaps = (overrides: Partial<Capabilities> = {}): Capabilities => ({
  create: { enabled: true, reason_code: null },
  reconcile: { enabled: true, reason_code: null },
  labels: { enabled: true, reason_code: null },
  ...overrides,
});
/** /rows、/options、列表、allocation-preview、actions、confirm 的 meta 实际不含 capabilities。 */
const baseMeta = (overrides: Partial<BoardMeta> = {}): BoardMeta => ({
  pending_from: "2026-11-01", can_view_store_settings: false, ...overrides,
});
/** 只有 GET /creation-defaults 与 GET /creation-operations/{id} 的 meta 含 capabilities。 */
const metaWithCaps = (caps: Partial<Capabilities> = {}, overrides: Partial<BoardMeta> = {}): BoardMeta => baseMeta({
  ...overrides, capabilities: allCaps(caps),
});

const ORDER_2 = "00000000-0000-4000-8000-000000000002";
const ORDER_1 = "00000000-0000-4000-8000-000000000001";
const ORDER_OTHER = "00000000-0000-4000-8000-000000000009";
const OP_1 = "11111111-1111-4111-8111-111111111111";
const OP_2 = "22222222-2222-4222-8222-222222222222";
const OP_A = "33333333-3333-4333-8333-333333333333";
const OP_B = "44444444-4444-4444-8444-444444444444";
const OP_VALID = "55555555-5555-4555-8555-555555555555";
const OP_BAD = "66666666-6666-4666-8666-666666666666";

const pendingRow = (overdue: boolean): BoardRow => ({
  key: `pending:${overdue ? ORDER_2 : ORDER_1}`, kind: "pending", status: "pending", status_label: "待创建", detail: "可建 2 箱 / 10 件",
  sort_at: "2026-12-04T03:00:00Z", order_id: overdue ? ORDER_2 : ORDER_1, pk: overdue ? "PK-TEST-0002" : "PK-TEST-0001",
  store_id: overdue ? "9900000001" : "9900000002", store_name: overdue ? "测试店 A" : "测试店 B", sku: "TEST-SKU", product_name: "测试商品", item_id: "123456", gtin: "00000000000001",
  business_test: false, ticket: null, shipment_id: null, fc: null, label_state: null,
  print_count: 0, printed_at: null, printed_by: null,
  pending: {
    order: {
      id: overdue ? ORDER_2 : ORDER_1, pk: overdue ? "PK-TEST-0002" : "PK-TEST-0001", version: 1,
      source_account_ref: "acct", store_id: overdue ? "9900000001" : "9900000002",
      box_set: { version: 1, completed_by: "7", completed_at: "2026-12-04T03:00:00Z" },
    } as never,
    business_test: false, occupied_line_ids: [], available_line_ids: ["l1"], blocked_reasons: [],
    total_boxes: 2, occupied_boxes: 0, available_boxes: 2, available_units: 10, packed_days: overdue ? 4 : 1, overdue,
    completed_by_name: "仓库测试",
  } as PendingRow,
});

/** /rows 的 row.ticket 按 01 实际 board.py 不含 delivery_state / retry_allowed / retry_block_code / platform_status。 */
const ticketRow = (overrides: Partial<TicketRow> = {}): TicketRow => ({
  operation_id: OP_1, order_id: ORDER_2, ticket_id: "t1", number: 1, inbound_order_id: "PMC-A-20261225-001",
  state: "FAILED", status_label: "创建失败", pks: ["PK-TEST-0001"], skus: ["TEST-SKU"],
  store_id: "9900000001", store_name: "测试店 A", source_account_ref: "acct", boxes: 1, units: 10,
  error_code: "WFS_RESULT_TIMEOUT", error_message: "查询超时", expected_delivery_at: null,
  created_at: "2026-12-04T03:00:00Z", created_by: "7", created_by_name: "运营测试", ...overrides,
});

const shipmentRow = (overrides: Partial<BoardRow> = {}, ticket: Partial<TicketRow> = {}): BoardRow => ({
  ...pendingRow(false), pending: null, kind: "shipment", key: `ticket:${ticket.ticket_id ?? "t1"}`,
  status: "failed", status_label: "创建失败", detail: "查询超时", order_id: ORDER_2, pk: "PK-TEST-0001",
  store_id: "9900000001", store_name: "测试店 A", business_test: false,
  ticket: ticketRow(ticket), shipment_id: null, fc: null, label_state: null, ...overrides,
});

const list = (items: BoardRow[] = [pendingRow(true), pendingRow(false)], countsPartial: Partial<BoardRowList["counts"]> = {}): BoardRowList => ({
  items, total: items.length,
  counts: { pending: 0, submitting: 0, failed: 0, created: 0, shipped: 0, overdue: 0, ...countsPartial },
});

/** operations 列表 / 详情 / actions / confirm 返回的权威票：含 delivery_state / retry_allowed / retry_block_code 与 shipments[].platform_status。 */
const ticketRead = (overrides: Partial<TicketRead> = {}): TicketRead => ({
  id: "t1", number: 1, inbound_order_id: "PMC-A-20261225-001", state: "SUCCEEDED",
  allocation: { number: 1, boxes: 1, units: 10, ranges: [] },
  shipments: [{ shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" }],
  error_code: null, error_message: null, submissions: 1, polls: null, max_polls: null, next_poll_at: null,
  delivery_state: "ACCEPTED", retry_allowed: false, retry_block_code: null, ...overrides,
});
const operation = (tickets: TicketRead[], overrides: Partial<CreationOperation> = {}): CreationOperation => ({
  id: OP_1, order_id: ORDER_2, state: "SUCCEEDED", created_at: "2026-12-25T03:00:00Z",
  created_by: "7", created_by_name: "运营测试", tickets, ...overrides,
});
const mismatchOpA = (): CreationOperation => operation([
  ticketRead({
    id: "tA1", number: 1, inbound_order_id: "PMC-A-0001", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [
      { shipment_id: "SA-READY", label_state: "READY", fc: "FCA", prints: 0, platform_status: "DELIVERED" },
      { shipment_id: "SA-FAIL", label_state: "FAILED", fc: "FCA2", prints: 0, platform_status: null },
    ],
  }),
  ticketRead({ id: "tA2", number: 2, inbound_order_id: "PMC-A-0002", delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
], { id: OP_A, order_id: ORDER_2, state: "PARTIAL" });
const mismatchOpB = (): CreationOperation => operation([
  ticketRead({
    id: "tB1", number: 9, inbound_order_id: "PMC-B-9999", delivery_state: "UNRESOLVED", retry_allowed: true,
    shipments: [
      { shipment_id: "SB-BAD", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" },
    ],
  }),
], { id: OP_B, order_id: ORDER_OTHER, state: "UNKNOWN" });
const omitIdentityField = (value: CreationOperation, key: "id" | "order_id"): CreationOperation => {
  const copy: Record<string, unknown> = { ...value };
  delete copy[key];
  return copy as unknown as CreationOperation;
};
const badDetailWith = (overrides: Record<string, unknown>): CreationOperation => ({
  ...mismatchOpB(), id: OP_A, order_id: ORDER_2, ...overrides,
}) as unknown as CreationOperation;
const listBadOpBase = (): CreationOperation => operation([
  ticketRead({
    id: "tBad", number: 7, inbound_order_id: "PMC-B-9999", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "SB-BAD", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_BAD, order_id: ORDER_2 });
const listValidOp = (): CreationOperation => operation([
  ticketRead({
    id: "tValid", number: 1, inbound_order_id: "PMC-VALID-0001", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "SV-READY", label_state: "READY", fc: "FCV", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_VALID, order_id: ORDER_2, state: "PARTIAL" });
const listBadVariants: { label: string; bad: CreationOperation; restricted?: boolean }[] = [
  { label: "order_id 缺失", bad: omitIdentityField(listBadOpBase(), "order_id") },
  { label: "order_id=null", bad: { ...listBadOpBase(), order_id: null } as unknown as CreationOperation },
  { label: "order_id 空串", bad: { ...listBadOpBase(), order_id: "" } as unknown as CreationOperation },
  { label: "order_id bad 字符串", bad: { ...listBadOpBase(), order_id: "bad" } as unknown as CreationOperation },
  { label: "order_id 非字符串(对象)", bad: { ...listBadOpBase(), order_id: { id: ORDER_2 } } as unknown as CreationOperation },
  { label: "order_id 非 UUID 字符串", bad: { ...listBadOpBase(), order_id: "o-other" } as unknown as CreationOperation },
  { label: "order_id 畸形 UUID", bad: { ...listBadOpBase(), order_id: "22222222-2222-4222-8222-22222222222" } as unknown as CreationOperation },
  { label: "order_id 不一致", bad: { ...listBadOpBase(), order_id: ORDER_OTHER } as unknown as CreationOperation, restricted: true },
  { label: "order_id 非字符串", bad: { ...listBadOpBase(), order_id: 123 } as unknown as CreationOperation },
  { label: "order_id 空白串", bad: { ...listBadOpBase(), order_id: "   " } as unknown as CreationOperation },
  { label: "op.id 缺失", bad: omitIdentityField(listBadOpBase(), "id") },
  { label: "op.id 非字符串", bad: { ...listBadOpBase(), id: 123 } as unknown as CreationOperation },
  { label: "op.id 空白串", bad: { ...listBadOpBase(), id: "   " } as unknown as CreationOperation },
  { label: "op.id 非 UUID bad", bad: { ...listBadOpBase(), id: "bad" } as unknown as CreationOperation },
  { label: "op.id 非 UUID 畸形", bad: { ...listBadOpBase(), id: "11111111-1111-1111-1111-11111111111" } as unknown as CreationOperation },
];

const LINK_MAIN = "2199b6c3-3c1f-4567-98d4-bc208b3f30ff";
const LINK_SECOND = "6bcf4065-7d90-4901-90e2-0911aec5178d";
const LINK_OP = "3e9738db-652e-43e3-ad3e-c9bad80bc35a";
const LINK_TICKET = "a2bf3aa6-214c-41ae-9abb-42e69aa6291e";
const LINK_TICKET_2 = "d1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d";
const LINK_STORE = "fixture-store";
const LINK_SOURCE = "packing-fee-fixture-22b18d69862e4c98a8d8633fad95b696";
const LINK_LINE_A = "1be904a7-0e76-41dd-9bb4-fa83707bb2c3";
const LINK_LINE_B = "a22b3097-489f-4c2f-8894-d2ede8efe582";
const LINK_LINE_EXTRA = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

const linkedShipmentRow = (overrides: Partial<BoardRow> = {}, ticketOverrides: Partial<TicketRow> = {}): BoardRow => ({
  ...pendingRow(false), key: `ticket:${LINK_TICKET}`, kind: "shipment", status: "submitting", status_label: "提交中",
  detail: "已确认待提交", order_id: LINK_MAIN, pk: "PK-A-LINK", store_id: LINK_STORE, store_name: "测试店",
  sku: "TEST-A", business_test: true, pending: null, ticket: {
    ...ticketRow(), operation_id: LINK_OP, order_id: LINK_MAIN, ticket_id: LINK_TICKET, number: 1, inbound_order_id: null,
    state: "QUEUED", status_label: "已确认待提交", pks: ["PK-A-LINK", "PK-B-LINK"], skus: ["TEST-A", "TEST-B"],
    store_id: LINK_STORE, store_name: "测试店", source_account_ref: LINK_SOURCE, boxes: 2, units: 8,
    error_code: null, error_message: null, ...ticketOverrides,
  }, ...overrides,
});

const linkedPendingRow = (
  overrides: Partial<BoardRow> = {},
  pendingOverrides: Record<string, unknown> = {},
  orderOverrides: Record<string, unknown> = {},
): BoardRow => {
  const base = pendingRow(false);
  const pending = base.pending as unknown as Record<string, unknown>;
  const defaultBoxSet = {
    id: "77326f85-1125-4559-a0ce-805f6777444d", version: 1, total_qty: 12, variance_qty: 0, variance_reason: null,
    lines: [
      { id: LINK_LINE_B, boxes: 3, line_no: 1 },
      { id: LINK_LINE_EXTRA, boxes: 3, line_no: 2 },
    ],
    completed_at: "2026-12-25T03:00:00Z", completed_by: "7", package_snapshot: null,
  };
  return {
    ...base, key: `pending:${LINK_SECOND}`, order_id: LINK_SECOND, pk: "PK-B-LINK", store_id: LINK_STORE,
    store_name: "测试店", sku: "TEST-B", detail: "可建 1 箱 / 6 件",
    pending: {
      ...pending,
      order: {
        ...(pending.order as Record<string, unknown>), id: LINK_SECOND, pk: "PK-B-LINK",
        store_id: LINK_STORE, source_account_ref: LINK_SOURCE, sku: "TEST-B", msku: "TEST-MSKU-B", ...orderOverrides,
        box_set: orderOverrides.box_set ?? defaultBoxSet,
      },
      occupied_line_ids: [LINK_LINE_B], occupied_boxes: 1, total_boxes: 2, available_boxes: 1, available_units: 6,
      ...pendingOverrides,
    },
    ...overrides,
  } as unknown as BoardRow;
};

const linkedTicketRead = (includeSecond = true, overrides: Partial<TicketRead> = {}): TicketRead => {
  const baseRange = {
    order_id: LINK_MAIN, pk: "PK-A-LINK", sku: "TEST-A", box_version: 1, line_id: LINK_LINE_A, line_no: 1,
    start: 1, end: 1, boxes: 1, units_per_box: 4, units: 4, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3",
  };
  const secondRange = {
    ...baseRange, order_id: LINK_SECOND, pk: "PK-B-LINK", sku: "TEST-B", line_id: LINK_LINE_B,
  };
  return ticketRead({
    id: LINK_TICKET, number: 1, inbound_order_id: null, state: "QUEUED",
    allocation: { number: 1, boxes: includeSecond ? 2 : 1, units: includeSecond ? 8 : 4, ranges: includeSecond ? [baseRange, secondRange] : [baseRange] },
    shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
    ...overrides,
  });
};

const linkedOp = (
  overrides: Partial<CreationOperation> = {},
  ticketOverrides: Partial<TicketRead> = {},
  includeSecond = true,
): CreationOperation => operation([linkedTicketRead(includeSecond, ticketOverrides)], {
  id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED", ...overrides,
});

const linkedTicket2Read = (includeSecond = false, overrides: Partial<TicketRead> = {}): TicketRead => {
  const baseRange = {
    order_id: LINK_MAIN, pk: "PK-A-LINK", sku: "TEST-A", box_version: 1, line_id: LINK_LINE_A, line_no: 1,
    start: 1, end: 1, boxes: 1, units_per_box: 4, units: 4, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3",
  };
  const secondRange = {
    ...baseRange, order_id: LINK_SECOND, pk: "PK-B-LINK", sku: "TEST-B", line_id: LINK_LINE_B,
  };
  return ticketRead({
    id: LINK_TICKET_2, number: 2, inbound_order_id: null, state: "QUEUED",
    allocation: { number: 2, boxes: includeSecond ? 2 : 1, units: includeSecond ? 8 : 4, ranges: includeSecond ? [baseRange, secondRange] : [baseRange] },
    shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
    ...overrides,
  });
};
const linkedMultiTicketOp = (
  secondIncludesSecond = false,
  overrides: Partial<CreationOperation> = {},
  ticketOverrides: Partial<TicketRead> = {},
  secondOverrides: Partial<TicketRead> = {},
): CreationOperation => operation([
  linkedTicketRead(true, ticketOverrides),
  linkedTicket2Read(secondIncludesSecond, secondOverrides),
], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED", ...overrides });
const linkedShipmentRowFor = (
  ticketId: string,
  overrides: Partial<BoardRow> = {},
  ticketOverrides: Partial<TicketRow> = {},
): BoardRow => linkedShipmentRow({ key: `ticket:${ticketId}`, ...overrides }, { ticket_id: ticketId, ...ticketOverrides });
const linkedTicketWithBRanges = (bLineIds: unknown[], overrides: Partial<TicketRead> = {}): TicketRead => {
  const baseRange = {
    order_id: LINK_MAIN, pk: "PK-A-LINK", sku: "TEST-A", box_version: 1, line_id: LINK_LINE_A, line_no: 1,
    start: 1, end: 1, boxes: 1, units_per_box: 4, units: 4, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3",
  };
  const ranges = [
    baseRange,
    ...bLineIds.map((lineId, index) => {
      const range: Record<string, unknown> = {
        ...baseRange, order_id: LINK_SECOND, pk: `PK-B-LINK-${index + 1}`, sku: "TEST-B",
        line_no: lineId === LINK_LINE_EXTRA ? 2 : 1,
      };
      if (lineId === undefined) delete range.line_id;
      else range.line_id = lineId;
      return range;
    }),
  ];
  return ticketRead({
    id: LINK_TICKET, number: 1, inbound_order_id: null, state: "QUEUED",
    allocation: { number: 1, boxes: 1 + bLineIds.length, units: 4 * (1 + bLineIds.length), ranges: ranges as TicketRead["allocation"]["ranges"] },
    shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
    ...overrides,
  });
};
const linkedOpWithTicket = (ticket: TicketRead, overrides: Partial<CreationOperation> = {}): CreationOperation =>
  operation([ticket], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED", ...overrides });

const NATIVE_MAIN = "6e68e1be-bfc6-482d-b2a7-c7ddec9a37a3";
const NATIVE_SECOND = "3b805415-f8d5-42ab-86bb-5c20a93924fa";
const NATIVE_OP = "87f6183b-ad7b-4c40-89ed-71b23cb3477d";
const NATIVE_TICKET1 = "4e9bf133-8ffe-4e28-ada5-ca9ab179d001";
const NATIVE_TICKET2 = "a86f2904-78cc-4e07-8ca6-08347f2c58b6";
const NATIVE_LINE_A = "880c40d9-c150-415b-b908-acdc58f2f6cd";
const NATIVE_LINE_B = "cccd23e4-669e-444a-b138-9140ec7f7556";
const linkedPendingBoxSet = (lines: { id: string; boxes: number; line_no?: number }[], version = 1) => ({
  id: "77326f85-1125-4559-a0ce-805f6777444d", version, total_qty: 12, variance_qty: 0, variance_reason: null,
  lines: lines.map((line, index) => ({
    box_type: "custom", packaging_mode: "original", carton_material_id: null, bag_material_id: null, bags_per_box: 0,
    boxes: line.boxes, units_per_box: 4, gross_weight_kg: "3.0000", length_cm: "58.0000", width_cm: "40.0000",
    height_cm: "45.0000", id: line.id, line_no: line.line_no ?? index + 1,
  })),
  completed_at: "2026-12-25T03:00:00Z", completed_by: "7", package_snapshot: null,
});
const baseLinkedRange = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  order_id: LINK_MAIN, pk: "PK-A-LINK", sku: "TEST-A", box_version: 1, line_id: LINK_LINE_A, line_no: 1,
  start: 1, end: 1, boxes: 1, units_per_box: 4, units: 4, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3",
  ...overrides,
});
const linkedTicketWithRanges = (
  ticketId: string,
  number: number,
  ranges: Record<string, unknown>[],
  overrides: Partial<TicketRead> = {},
): TicketRead => ticketRead({
  id: ticketId, number, inbound_order_id: null, state: "QUEUED",
  allocation: {
    number,
    boxes: ranges.reduce((sum, range) => sum + (typeof range.boxes === "number" ? range.boxes : 0), 0),
    units: ranges.reduce((sum, range) => sum + (typeof range.units === "number" ? range.units : 0), 0),
    ranges: ranges as unknown as TicketRead["allocation"]["ranges"],
  },
  shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
  ...overrides,
});
const nativeRange = (
  orderId: string,
  lineId: string,
  pk: string,
  sku: string,
  start: number,
  end: number,
  boxes: number,
  units: number,
  overrides: Record<string, unknown> = {},
): Record<string, unknown> => ({
  order_id: orderId, pk, sku, box_version: 1, line_id: lineId, line_no: 1, start, end, boxes,
  units_per_box: 4, units, length_cm: "58.0000", width_cm: "40.0000", height_cm: "45.0000", gross_weight_kg: "3.0000", ...overrides,
});
const nativeRangeA = (): Record<string, unknown> => nativeRange(NATIVE_MAIN, NATIVE_LINE_A, "PK-A-NATIVE", "TEST-A", 1, 1, 1, 4);
const nativeRangeB1 = (overrides: Record<string, unknown> = {}): Record<string, unknown> => nativeRange(NATIVE_SECOND, NATIVE_LINE_B, "PK-B-NATIVE", "TEST-B", 1, 1, 1, 4, overrides);
const nativeRangeB2 = (overrides: Record<string, unknown> = {}): Record<string, unknown> => nativeRange(NATIVE_SECOND, NATIVE_LINE_B, "PK-B-NATIVE", "TEST-B", 2, 2, 1, 4, overrides);
const nativePendingRow = (
  pendingOverrides: Record<string, unknown> = {},
  rowOverrides: Partial<BoardRow> = {},
  orderOverrides: Record<string, unknown> = {},
): BoardRow => linkedPendingRow(
  { key: `pending:${NATIVE_SECOND}`, order_id: NATIVE_SECOND, pk: "PK-B-NATIVE", sku: "TEST-B", ...rowOverrides },
  { occupied_boxes: 2, occupied_line_ids: [NATIVE_LINE_B], total_boxes: 3, available_boxes: 1, ...pendingOverrides },
  { id: NATIVE_SECOND, pk: "PK-B-NATIVE", box_set: linkedPendingBoxSet([{ id: NATIVE_LINE_B, boxes: 3 }]), ...orderOverrides },
);
const nativeShipmentRows = (): BoardRow[] => [
  linkedShipmentRow(
    { key: `ticket:${NATIVE_TICKET1}`, pk: "PK-A-NATIVE", order_id: NATIVE_MAIN },
    { ticket_id: NATIVE_TICKET1, operation_id: NATIVE_OP, order_id: NATIVE_MAIN },
  ),
  linkedShipmentRow(
    { key: `ticket:${NATIVE_TICKET2}`, pk: "PK-A-NATIVE-2", order_id: NATIVE_MAIN },
    { ticket_id: NATIVE_TICKET2, operation_id: NATIVE_OP, order_id: NATIVE_MAIN },
  ),
];

const defaults: CreationDefaults = {
  source_account_ref: "acct", store_id: "9900000001", transport: "LTL", ship_date_offset: 15,
  pallet_boxes: 16, mixed_boxes: 0, carrier_opt: "own", its: false,
  return_address: { address_line1: "1 Main St", city: "LA", state_code: "CA", postal_code: "90001", country_code: "US" },
  level: "default", expected_delivery_date: "2026-12-30",
};
const previewOne: AllocationPreview = {
  order_id: ORDER_2, order_version: 1, box_version: 1, available_boxes: 2, remaining_boxes: 0,
  tickets: [{ number: 1, boxes: 2, units: 10, ranges: [] }], preview_hash: "a".repeat(64),
};

interface DetailSpec { data?: CreationOperation; meta?: BoardMeta | null; error?: unknown }
interface ApiState {
  meta?: BoardMeta;
  rows?: BoardRowList;
  rowsError?: unknown;
  defaults?: CreationDefaults;
  defaultsMeta?: BoardMeta | null;
  defaultsError?: unknown;
  recordsListMeta?: BoardMeta;
  records?: CreationOperation[];
  details?: Record<string, DetailSpec>;
  action?: (id: string, action: RecoverAction) => unknown;
  actionError?: unknown;
  actionCalls?: { id: string; action: RecoverAction }[];
  preview?: AllocationPreview;
  previewError?: unknown;
  createError?: unknown;
}

function mockApi(state: ApiState = {}) {
  const rowsMeta = state.meta ?? baseMeta();
  const rows = state.rows ?? list();
  const records = state.records ?? [];
  const requests: { url: string; method: string; body?: string; path: string }[] = [];
  const detailRequests: string[] = [];
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? init.body : undefined;
    const [path] = url.split("?");
    requests.push({ url, method, body, path });
    if (path === "/api/pmc/wfs/pending-packing/rows") {
      if (state.rowsError) throw state.rowsError;
      return { data: rows, meta: rowsMeta };
    }
    if (path === "/api/pmc/wfs/pending-packing/options") {
      return { data: { stores: [{ value: "9900000001", label: "测试店 A" }, { value: "9900000002", label: "测试店 B" }], overdue_days: 3 }, meta: rowsMeta };
    }
    if (path.endsWith("/shipping-addresses")) return { data: { total: 1, items: [{ address_id: "a1", address: {
      ...defaults.return_address, address_line1: url.includes("9900000002") ? "2 New Store St" : "1 Main St",
    }, use_count: 2 }] } };
    if (path === "/api/pmc/wfs/pending-packing/creation-defaults") {
      if (state.defaultsError) throw state.defaultsError;
      const meta = state.defaultsMeta === null ? baseMeta() : (state.defaultsMeta ?? metaWithCaps());
      return { data: state.defaults ?? defaults, meta };
    }
    if (path === "/api/pmc/wfs/pending-packing/allocation-preview") {
      if (state.previewError) throw state.previewError;
      return { data: state.preview ?? previewOne, meta: baseMeta() };
    }
    const actionMatch = /^\/api\/pmc\/wfs\/pending-packing\/creation-operations\/([^/]+)\/actions$/.exec(path);
    if (actionMatch) {
      const action = JSON.parse(String(body)).action as RecoverAction;
      state.actionCalls?.push({ id: actionMatch[1], action });
      if (state.action) return await state.action(actionMatch[1], action);
      if (state.actionError) throw state.actionError;
      // actions 响应 meta 不含 capabilities。
      return { data: operation([ticketRead()]), meta: baseMeta() };
    }
    const detailMatch = /^\/api\/pmc\/wfs\/pending-packing\/creation-operations\/([^/]+)$/.exec(path);
    if (detailMatch && method === "GET") {
      const id = detailMatch[1];
      detailRequests.push(id);
      const spec = state.details?.[id];
      if (spec?.error) throw spec.error;
      const listOp = records.find((op) => op.id === id);
      const data = spec?.data ?? listOp ?? operation([ticketRead()]);
      const meta = spec && "meta" in spec
        ? (spec.meta === null ? baseMeta() : (spec.meta ?? metaWithCaps()))
        : metaWithCaps();
      return { data, meta };
    }
    if (path === "/api/pmc/wfs/pending-packing/creation-operations" && method === "POST") {
      if (state.createError) throw state.createError;
      return { data: operation([ticketRead({ state: "QUEUED", delivery_state: "NOT_SENT_PROVEN", retry_allowed: false })]), meta: baseMeta() };
    }
    if (path === "/api/pmc/wfs/pending-packing/creation-operations") {
      // 列表响应 meta 不含 capabilities；tickets 带权威字段。
      return { data: { items: records, total: records.length }, meta: state.recordsListMeta ?? baseMeta() };
    }
    if (path.includes("/labels/")) return { data: {}, meta: baseMeta() };
    return { data: rows, meta: rowsMeta };
  }) as never);
  return { requests, detailRequests };
}

const renderPage = (permissions: string[] = ["*"]) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter initialEntries={["/pmc/wfs/pending-packing"]}>
      <Routes>
        <Route path="/pmc/wfs/pending-packing" element={<PendingCreationPage page={page} scope="tester" permissions={permissions} />} />
        <Route path="/pmc/settings/wfs/stores" element={<div>店铺设置页</div>} />
        <Route path="/pmc/wfs/shipments" element={<div>货件看板页</div>} />
      </Routes>
    </MemoryRouter>
  </QueryClientProvider>,
);

const openRecords = async () => {
  fireEvent.click((await screen.findAllByRole("button", { name: "创建记录" }))[0]);
  return screen.findByRole("dialog");
};
const openRecordsForPk = async (pk: string) => {
  // 同一打包单可按箱规展示多行，每行都应有唯一的整单记录入口。
  const cells = await screen.findAllByText(pk);
  const buttons = cells.map(cell => {
    const row = cell.closest("tr");
    expect(row).toBeTruthy();
    return within(row!).getByRole("button", { name: "创建记录" });
  });
  fireEvent.click(buttons[buttons.length - 1]);
  return screen.findByRole("dialog");
};
const openCreateDialog = async (pk = "PK-TEST-0002") => {
  fireEvent.click(await screen.findByRole("checkbox", { name: `选择${pk}` }));
  const button = screen.getByRole("button", { name: "创建 WFS 货件" });
  fireEvent.click(button);
  await screen.findByText(`创建 WFS 货件 · ${pk}`);
};
const waitButtonEnabled = async (name: string) => {
  await vi.waitFor(() => expect(screen.getByRole("button", { name })).toBeEnabled());
  return screen.getByRole("button", { name });
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const expectZeroActions = (calls: { action: RecoverAction }[]) => {
  expect(calls.filter((c) => c.action === "retry")).toHaveLength(0);
  expect(calls.filter((c) => c.action === "reconcile")).toHaveLength(0);
  expect(calls.filter((c) => c.action === "labels")).toHaveLength(0);
  expect(calls).toHaveLength(0);
};
const actionRequestCounts = (requests: { method: string; path: string; body?: string }[]) => {
  const counts = { retry: 0, reconcile: 0, labels: 0 };
  for (const request of requests) {
    if (request.method === "POST" && request.path.endsWith("/actions")) {
      const parsed = JSON.parse(request.body ?? "{}") as { action?: keyof typeof counts };
      if (parsed.action && parsed.action in counts) counts[parsed.action] += 1;
    }
  }
  return counts;
};
const expectNoActionPosts = (requests: { method: string; path: string; body?: string }[]) => {
  expect(actionRequestCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
};

test("row query repeats statuses and only sends filters that are set", () => {
  const q = new URLSearchParams(rowQuery({ keyword: "PK", only_test: false, statuses: ["pending", "failed"], only_overdue: true }, 2, 50));
  expect(q.getAll("statuses")).toEqual(["pending", "failed"]);
  expect(q.get("only_overdue")).toBe("true");
  expect(q.get("page")).toBe("2");
  expect(q.has("store_id")).toBe(false);
});

test("lists rows read-only, flags overdue, and hides create/settings without view actions", async () => {
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true), pendingRow(false)], { pending: 2, overdue: 1 }) });
  renderPage([VIEW]);
  expect(await screen.findByText("PK-TEST-0002")).toBeInTheDocument();
  const rows = screen.getAllByRole("row").filter((r) => within(r).queryByText(/PK-TEST-/));
  expect(within(rows[0]).getByText("打包完成 4 天未建货件")).toBeInTheDocument();
  expect(within(rows[1]).queryByText(/天未建货件/)).not.toBeInTheDocument();
  expect(screen.getByText("超 3 天未建")).toBeInTheDocument();
  expect(screen.getByText(/只列 2026-11-01 及以后打包完成的单/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "创建 WFS 货件" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /WFS 店铺设置/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /选择/ })).not.toBeInTheDocument();
});

test("rows/options meta has no capabilities: page button follows permissions + selection and opens the dialog", async () => {
  mockApi({ meta: baseMeta({ creation_enabled: false, creation_reason: "旧开关关闭", can_create: false }), rows: list([pendingRow(true)]) });
  renderPage(permissionsFor("create", "preview", "batch"));
  const checkbox = await screen.findByRole("checkbox", { name: "选择PK-TEST-0002" });
  const create = screen.getByRole("button", { name: "创建 WFS 货件" });
  expect(create).toBeDisabled();
  expect(screen.getByText("请先在表格左边勾选要建货件的打包单（同一家店铺）")).toBeInTheDocument();
  fireEvent.click(checkbox);
  expect(create).toBeEnabled();
  fireEvent.click(create);
  expect(await screen.findByText("创建 WFS 货件 · PK-TEST-0002")).toBeInTheDocument();
  expect(await screen.findByText("已按系统默认值带出预计到仓日期（今天 + 15 天）和 ITS；这里改只影响这一次，不改 WFS 店铺设置。")).toBeInTheDocument();
});

test("preview-only: can tick and preview, shows the preview-only reason beside the button, and cannot confirm create", async () => {
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), defaultsMeta: metaWithCaps({ create: { enabled: false, reason_code: "FORBIDDEN" } }) });
  renderPage(permissionsFor("preview"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "选择PK-TEST-0002" }));
  expect(screen.getByText("仅可预览：提交货件需要创建权限")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "创建 WFS 货件" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "创建 WFS 货件" }));
  expect(await screen.findByText("创建 WFS 货件 · PK-TEST-0002")).toBeInTheDocument();
  expect(await screen.findByText("仅可预览，提交货件需要创建权限")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "核对分箱" })).toBeEnabled();
});

test("create permission without batch shows the batch reason in the dialog", async () => {
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]) });
  renderPage(permissionsFor("create"));
  await openCreateDialog();
  expect(await screen.findByText("创建多票货件需要批量权限")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
});

test("defaults meta.capabilities.create=false disables confirm with reason, without disabling preview", async () => {
  const { requests } = mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]),
    defaultsMeta: metaWithCaps({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }),
  });
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText("当前已暂停创建货件/写入")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  const previewButton = screen.getByRole("button", { name: "核对分箱" });
  expect(previewButton).toBeEnabled();
  fireEvent.click(previewButton);
  await vi.waitFor(() => expect(requests.some((r) => r.path === "/api/pmc/wfs/pending-packing/allocation-preview")).toBe(true));
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
});

test("defaults meta missing capabilities is fail-closed: confirm disabled with CAPABILITY_MISSING_TEXT, preview allowed", async () => {
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), defaultsMeta: null });
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText(CAPABILITY_MISSING_TEXT)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "核对分箱" })).toBeEnabled();
});

test("defaults request failure is fail-closed: confirm disabled with loading/error feedback, preview allowed", async () => {
  const { requests } = mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]),
    defaultsError: new BackendRequestError(503, "WFS_GATEWAY_UNAVAILABLE"),
  });
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText("创建默认值加载失败，暂不能确认创建")).toBeInTheDocument();
  expect(screen.getByText(/Walmart 公共网关暂不可用/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "核对分箱" })).toBeEnabled();
  expect(requests.some((r) => r.method === "POST" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
});

test("loading defaults keeps confirm disabled until defaults and capabilities arrive", async () => {
  let resolveDefaults!: (value: unknown) => void;
  const pendingDefaults = new Promise((resolve) => { resolveDefaults = resolve; });
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]) });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    if (String(url).includes("/creation-defaults")) return await pendingDefaults;
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText("正在读取创建默认值与能力，暂不能确认创建")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  resolveDefaults({ data: defaults, meta: metaWithCaps() });
  expect(await screen.findByText(/已按系统默认值带出/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
});

test("reopening dialog while defaults is refetching stays fail-closed despite cached enabled capabilities", async () => {
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), preview: previewOne });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let defaultsCalls = 0;
  let resolveSecond!: (value: unknown) => void;
  const second = new Promise((resolve) => { resolveSecond = resolve; });
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    if (String(url).includes("/creation-defaults")) {
      defaultsCalls += 1;
      if (defaultsCalls === 1) return { data: defaults, meta: metaWithCaps() };
      return await second;
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText(/已按系统默认值带出/)).toBeInTheDocument();
  await vi.waitFor(() => expect(screen.getByText(/1 Main St/)).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "核对分箱" }));
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "确认创建" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
  expect(screen.queryByText("创建 WFS 货件 · PK-TEST-0002")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "创建 WFS 货件" }));
  expect(await screen.findByText("创建 WFS 货件 · PK-TEST-0002")).toBeInTheDocument();
  expect(await screen.findByText("正在读取创建默认值与能力，暂不能确认创建")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "核对分箱" })).toBeEnabled();
  resolveSecond({ data: defaults, meta: metaWithCaps({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) });
  expect(await screen.findByText("当前已暂停创建货件/写入")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(requests.some((r) => r.method === "POST" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
});

test.each([
  { field: "store_id", defaultsData: { ...defaults, store_id: "9900000002" } },
  { field: "source_account_ref", defaultsData: { ...defaults, source_account_ref: "other-acct" } },
])("defaults response identity mismatch ($field) keeps confirm disabled and never submits create", async ({ defaultsData }) => {
  const { requests } = mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]), preview: previewOne,
    defaults: defaultsData, defaultsMeta: metaWithCaps(),
  });
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText("创建默认值与当前店铺或来源账号不一致，暂不能确认创建")).toBeInTheDocument();
  expect(screen.queryByText(/已按系统默认值带出/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "核对分箱" }));
  await vi.waitFor(() => expect(requests.some((r) => r.path === "/api/pmc/wfs/pending-packing/allocation-preview")).toBe(true));
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(requests.some((r) => r.method === "POST" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
});

test("switching from enabled store to disabled store isolates query/state; a late old-store response cannot enable or overwrite it", async () => {
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true), pendingRow(false)]) });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let resolveOld!: (value: unknown) => void;
  const oldResponse = new Promise((resolve) => { resolveOld = resolve; });
  const defaultsCalls: string[] = [];
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    if (String(url).includes("/creation-defaults")) {
      const store = new URL(String(url), "http://x").searchParams.get("store_id") ?? "";
      defaultsCalls.push(store);
      if (store === "9900000001") return await oldResponse;
      return {
        data: {
          ...defaults, store_id: "9900000002",
          return_address: { ...defaults.return_address, address_line1: "2 New Store St" },
        },
        meta: metaWithCaps({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }),
      };
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("preview", "create", "batch"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "选择PK-TEST-0002" }));
  fireEvent.click(screen.getByRole("button", { name: "创建 WFS 货件" }));
  expect(await screen.findByText("创建 WFS 货件 · PK-TEST-0002")).toBeInTheDocument();
  expect(await screen.findByText("正在读取创建默认值与能力，暂不能确认创建")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: "选择PK-TEST-0002" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "选择PK-TEST-0001" }));
  fireEvent.click(screen.getByRole("button", { name: "创建 WFS 货件" }));
  expect(await screen.findByText("创建 WFS 货件 · PK-TEST-0001")).toBeInTheDocument();
  expect(await screen.findByText("当前已暂停创建货件/写入")).toBeInTheDocument();
  await vi.waitFor(() => expect(screen.getByText(/2 New Store St/)).toBeInTheDocument());
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  resolveOld({
    data: {
      ...defaults, store_id: "9900000001",
      return_address: { ...defaults.return_address, address_line1: "1 Old Store St" },
    },
    meta: metaWithCaps(),
  });
  await vi.waitFor(() => expect(defaultsCalls).toEqual(["9900000001", "9900000002"]));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByText(/2 New Store St/)).toBeInTheDocument();
  expect(screen.getByText("当前已暂停创建货件/写入")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(requests.some((r) => r.method === "POST" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
});

test("store settings button works via meta or page permission", async () => {
  mockApi({ meta: baseMeta({ can_view_store_settings: true }), rows: list([pendingRow(true)]) });
  renderPage([VIEW]);
  fireEvent.click(await screen.findByRole("button", { name: /WFS 店铺设置/ }));
  expect(await screen.findByText("店铺设置页")).toBeInTheDocument();
  cleanup();
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]) });
  renderPage([VIEW, "page:pmc:wfs-store-settings:view"]);
  expect(await screen.findByRole("button", { name: /WFS 店铺设置/ })).toBeInTheDocument();
});

test("capability create disabled in details does not block read-only reconcile on already-sent/unresolved tickets", async () => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const detailOp = operation([ticketRead({ delivery_state: "UNRESOLVED", retry_allowed: false })], { state: "UNKNOWN" });
  mockApi({
    meta: baseMeta(), actionCalls,
    records: [detailOp],
    details: {
      [OP_1]: {
        data: detailOp,
        meta: metaWithCaps({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" }, reconcile: { enabled: true, reason_code: null } }),
      },
    },
  });
  renderPage(permissionsFor("create", "preview", "reconcile"));
  await openRecords();
  const reconcile = await waitButtonEnabled("立即回查");
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: OP_1, action: "reconcile" }]));
});

test("view + reconcile only, create disabled: UNRESOLVED ticket detail reconcile.enabled=true still shows usable 立即回查", async () => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const detailOp = operation([ticketRead({ delivery_state: "UNRESOLVED", retry_allowed: false })], { state: "UNKNOWN" });
  mockApi({
    meta: baseMeta(), actionCalls,
    records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" }, reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile"));
  expect(screen.queryByRole("button", { name: "创建 WFS 货件" })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /选择/ })).not.toBeInTheDocument();
  await openRecords();
  const reconcile = await waitButtonEnabled("立即回查");
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: OP_1, action: "reconcile" }]));
});

test("reconcile capability disabled in detail shows a disabled button and its reason", async () => {
  const detailOp = operation([ticketRead({ delivery_state: "UNRESOLVED", retry_allowed: false })]);
  mockApi({
    meta: baseMeta(), records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps({ reconcile: { enabled: false, reason_code: "WFS_READBACK_UNAVAILABLE" } }) } },
  });
  renderPage(permissionsFor("create", "reconcile"));
  await openRecords();
  expect(await screen.findByText("货件回查任务尚未就绪/回查不可用")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "立即回查" })).toBeDisabled();
});

test("labels capability disabled in detail forbids re-fetching failed labels and shows the reason", async () => {
  const detailOp = operation([ticketRead({
    shipments: [{ shipment_id: "S1", label_state: "FAILED", fc: "FC-1", prints: 0, platform_status: null }],
  })]);
  mockApi({
    meta: baseMeta(), records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps({ labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) } },
  });
  renderPage(permissionsFor("create", "labels", "download", "print"));
  await openRecords();
  expect(await screen.findByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(screen.getByText("当前已暂停创建货件/写入")).toBeInTheDocument();
});

test("multiple operations use their own detail meta.capabilities and authoritative tickets", async () => {
  const op1 = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "UNRESOLVED", retry_allowed: false, shipments: [
      { shipment_id: "S1", label_state: "FAILED", fc: "FC-1", prints: 0, platform_status: null },
    ] }),
  ], { id: OP_1 });
  const op2 = operation([
    ticketRead({ id: "t2", number: 1, delivery_state: "UNRESOLVED", retry_allowed: false, shipments: [
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ] }),
  ], { id: OP_2 });
  const { detailRequests } = mockApi({
    meta: baseMeta(), recordsListMeta: baseMeta({}), records: [op1, op2],
    details: {
      [OP_1]: { data: op1, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null }, labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) },
      [OP_2]: { data: op2, meta: metaWithCaps({ reconcile: { enabled: false, reason_code: "WFS_READBACK_UNAVAILABLE" }, labels: { enabled: true, reason_code: null } }) },
    },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  await openRecords();
  await vi.waitFor(() => expect(detailRequests).toEqual([OP_1, OP_2]));
  await screen.findByText("当前已暂停创建货件/写入");
  await screen.findByText("货件回查任务尚未就绪/回查不可用");
  const reconciles = await screen.findAllByRole("button", { name: "立即回查" });
  expect(reconciles[0]).toBeEnabled();
  expect(reconciles[1]).toBeDisabled();
  const labels = await screen.findAllByRole("button", { name: "补取箱唛" });
  expect(labels[0]).toBeDisabled();
  expect(labels[1]).toBeEnabled();
});

test("detail missing capabilities fails closed for that operation while READY PDF download/print remain available", async () => {
  const detailOp = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ] }),
  ], { state: "PARTIAL" });
  mockApi({
    meta: baseMeta(), records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: null } },
  });
  renderPage(permissionsFor("create", "retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await screen.findByText(CAPABILITY_MISSING_TEXT)).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "重试" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "立即回查" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  expect(within(dialog).getByRole("button", { name: "打印箱唛" })).toBeEnabled();
});

test("detail request failure disables write entries for that operation while READY PDF download/print remain usable", async () => {
  const listOp = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ] }),
  ], { state: "PARTIAL" });
  mockApi({
    meta: baseMeta(), records: [listOp],
    details: { [OP_1]: { error: new BackendRequestError(503, "WFS_GATEWAY_UNAVAILABLE") } },
  });
  renderPage(permissionsFor("create", "retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await screen.findByText(/操作详情加载失败，暂不能重试、回查或补取箱唛/)).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "重试" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "立即回查" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  expect(within(dialog).getByRole("button", { name: "打印箱唛" })).toBeEnabled();
});

test("ready PDF download and print stay independent of capabilities and stop state", async () => {
  const stopped = metaWithCaps({
    create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" },
    reconcile: { enabled: false, reason_code: "WFS_WRITE_PAUSED" },
    labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" },
  });
  const detailOp = operation([ticketRead({
    shipments: [{ shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 2, platform_status: null }],
  })]);
  mockApi({
    meta: baseMeta(), records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: stopped } },
  });
  renderPage(permissionsFor("download"));
  await openRecords();
  const download = await screen.findByRole("button", { name: "下载箱唛" });
  expect(download).toBeEnabled();
  expect(screen.queryByRole("button", { name: "打印箱唛" })).not.toBeInTheDocument();
  fireEvent.click(download);
  await vi.waitFor(() => expect(vi.mocked(backendDownload)).toHaveBeenCalledTimes(1));
  expect(vi.mocked(backendDownload).mock.calls[0][0]).toBe(`/api/pmc/wfs/pending-packing/creation-operations/${OP_1}/labels/S1`);
  expect(vi.mocked(backendDownload).mock.calls[0][2]).toBeUndefined();
  cleanup();
  vi.mocked(backendRequest).mockReset();
  vi.mocked(backendDownload).mockReset();
  vi.mocked(backendDownload).mockResolvedValue(undefined);
  mockApi({ meta: baseMeta(), records: [detailOp], details: { [OP_1]: { data: detailOp, meta: stopped } } });
  renderPage(permissionsFor("print"));
  await openRecords();
  const print = await screen.findByRole("button", { name: "打印箱唛" });
  expect(print).toBeEnabled();
  expect(screen.queryByRole("button", { name: "下载箱唛" })).not.toBeInTheDocument();
  fireEvent.click(print);
  await vi.waitFor(() => expect(vi.mocked(backendDownload)).toHaveBeenCalledTimes(1));
  expect(vi.mocked(backendDownload).mock.calls[0][0]).toBe(`/api/pmc/wfs/pending-packing/creation-operations/${OP_1}/labels/S1/print`);
  expect(vi.mocked(backendDownload).mock.calls[0][2]).toEqual({ method: "POST" });
});

test("main table rows without new fields only guide to creation records, never infer delivery state/retry, and show platform placeholder", async () => {
  const items = [
    shipmentRow({ key: "r1" }, { ticket_id: "t1" }),
    shipmentRow({ key: "r2", pk: "PK-TEST-0002", status: "submitting", status_label: "提交中" }, { ticket_id: "t2", state: "RUNNING", status_label: "提交中", error_code: null, error_message: null }),
    shipmentRow({ key: "r3", pk: "PK-TEST-0003", status: "created", status_label: "已创建待发货确认", shipment_id: "S1", label_state: "READY" }, { ticket_id: "t3", state: "SUCCEEDED" }),
  ];
  mockApi({ meta: baseMeta(), rows: list(items, { failed: 1, submitting: 1, created: 1 }) });
  renderPage(permissionsFor("create", "retry", "reconcile", "labels", "download", "print"));
  expect((await screen.findAllByText("投递状态未提供，请查看创建记录或人工核实")).length).toBe(2);
  expect(screen.queryByText("未发送（已证实）")).not.toBeInTheDocument();
  expect(screen.queryByText(/可重试/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(screen.getAllByText(/平台状态：—/).length).toBeGreaterThan(0);
});

test("defensive main table: even if /rows carries REJECTED + retry_allowed=true it never shows retry", async () => {
  const items = [shipmentRow({ key: "r1" }, { ticket_id: "t1", delivery_state: "REJECTED", retry_allowed: true, retry_block_code: "WFS_RETRY_UNSAFE" })];
  mockApi({ meta: baseMeta(), rows: list(items, { failed: 1 }) });
  renderPage(permissionsFor("create", "retry", "reconcile", "labels"));
  expect(await screen.findByText(/Walmart 已明确拒绝，禁止重试；暂未确认原请求是否已发送，请先核实，禁止直接重试/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
});

test("operation-level retry uses detail capabilities/tickets, counts only retryable tickets, and refetches list + detail after action", async () => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const detailOp = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
    ticketRead({ id: "t2", number: 2, delivery_state: "REJECTED", retry_allowed: true }),
  ], { state: "PARTIAL" });
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), actionCalls, records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry"));
  await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  expect(screen.getByText(/已明确拒绝，禁止重试；/)).toBeInTheDocument();
  const retry = await waitButtonEnabled("重试");
  const listGetsBefore = requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations").length;
  const detailGetsBefore = detailRequests.filter((id) => id === OP_1).length;
  fireEvent.click(retry);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: OP_1, action: "retry" }]));
  const request = vi.mocked(backendRequest).mock.calls.find(([url]) => String(url).endsWith("/actions"));
  expect(JSON.parse(String(request?.[1]?.body))).toEqual({ action: "retry" });
  await vi.waitFor(() => {
    expect(requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations").length).toBeGreaterThan(listGetsBefore);
    expect(detailRequests.filter((id) => id === OP_1).length).toBeGreaterThan(detailGetsBefore);
  });
});

test("REJECTED with retry_allowed=true never shows a retry entry even when it is the only ticket", async () => {
  const detailOp = operation([ticketRead({
    state: "FAILED", delivery_state: "REJECTED", retry_allowed: true, retry_block_code: "WFS_RETRY_UNSAFE",
  })]);
  mockApi({
    meta: baseMeta(), records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("create", "retry", "reconcile", "labels"));
  const dialog = await openRecords();
  expect(await within(dialog).findByText("已明确拒绝，禁止重试；暂未确认原请求是否已发送，请先核实，禁止直接重试")).toBeInTheDocument();
  expect(within(dialog).queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
});

test("operation-level retry hides the retry entry without retry permission", async () => {
  const detailOp = operation([ticketRead({ delivery_state: "NOT_SENT_PROVEN", retry_allowed: true })]);
  mockApi({ meta: baseMeta(), records: [detailOp], details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } } });
  renderPage([VIEW]);
  await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  expect(screen.getByText("无重试权限")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
});

test("an unresolved ticket in the same batch blocks retry but keeps reconcile available", async () => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const detailOp = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
    ticketRead({ id: "t2", number: 2, delivery_state: "UNRESOLVED", retry_allowed: true }),
  ]);
  mockApi({
    meta: baseMeta(), actionCalls, records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile"));
  await openRecords();
  expect(await screen.findByText("同批还有未决票，保持占箱；请先回查或人工核实，暂不能重试")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  const reconcile = await waitButtonEnabled("立即回查");
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: OP_1, action: "reconcile" }]));
});

test("missing authoritative ticket fields in detail: guidance only, no retry/reconcile/labels writes, READY PDF still downloadable", async () => {
  const detailOp = operation([ticketRead({
    delivery_state: undefined, retry_allowed: undefined,
    shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ],
  })]);
  mockApi({
    meta: baseMeta(), records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("create", "retry", "reconcile", "labels", "download"));
  const dialog = await openRecords();
  expect(await screen.findByText("后端未返回投递状态或重试许可（delivery_state / retry_allowed），请更新后端或人工核实")).toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
});

test("partial success shows the partial tag, accepted tickets are not recreated, and only retryable tickets are counted", async () => {
  const detailOp = operation([
    ticketRead({ id: "t1", number: 1, state: "SUCCEEDED", delivery_state: "ACCEPTED", retry_allowed: false }),
    ticketRead({ id: "t2", number: 2, state: "FAILED", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
  ], { state: "PARTIAL" });
  mockApi({ meta: baseMeta(), records: [detailOp], details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } } });
  renderPage(permissionsFor("retry"));
  const dialog = await openRecords();
  expect(await within(dialog).findByText("部分成功")).toBeInTheDocument();
  expect(screen.getByText("可重试 1 票")).toBeInTheDocument();
  expect(screen.getByText("Walmart 已接收，禁止重建")).toBeInTheDocument();
  expect(screen.getAllByText("未发送已证实，可重试").length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: /重建/ })).not.toBeInTheDocument();
});

test("old backend without capabilities fails closed in dialog and records while READY PDF download/print stay available", async () => {
  const oldMeta = baseMeta();
  const detailOp = operation([ticketRead({
    shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ],
  })]);
  mockApi({
    meta: oldMeta, defaultsMeta: null, recordsListMeta: oldMeta, records: [detailOp],
    details: { [OP_1]: { data: detailOp, meta: null } },
    rows: list([pendingRow(true)]),
  });
  renderPage(permissionsFor("create", "preview", "batch", "retry", "reconcile", "labels", "download", "print"));
  await openCreateDialog();
  expect(await screen.findByText(CAPABILITY_MISSING_TEXT)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
  const dialog = await openRecords();
  expect(await screen.findByText(CAPABILITY_MISSING_TEXT)).toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  expect(within(dialog).getByRole("button", { name: "打印箱唛" })).toBeEnabled();
});

test("platform_status null renders a placeholder instead of guessing", async () => {
  const detailOp = operation([ticketRead({
    shipments: [{ shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null }],
  })]);
  const items = [shipmentRow({ key: "r1", status: "created", status_label: "已创建待发货确认", shipment_id: "S1", label_state: "READY" }, { ticket_id: "t1", state: "SUCCEEDED" })];
  mockApi({
    meta: baseMeta(), records: [detailOp], details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } },
    rows: list(items, { created: 1 }),
  });
  renderPage(permissionsFor("download"));
  expect((await screen.findAllByText(/平台状态：—/)).length).toBeGreaterThan(0);
  const dialog = await openRecords();
  expect(await within(dialog).findByText("平台状态：—")).toBeInTheDocument();
});

test("action errors are shown with action-specific wording (retry unsafe vs print permission)", async () => {
  const detailOp = operation([ticketRead({
    delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" }],
  })]);
  mockApi({
    meta: baseMeta(), records: [detailOp], details: { [OP_1]: { data: detailOp, meta: metaWithCaps() } },
    actionError: new BackendRequestError(409, "WFS_RETRY_UNSAFE"),
  });
  vi.mocked(backendDownload).mockRejectedValueOnce(new BackendRequestError(403, "FORBIDDEN"));
  renderPage(permissionsFor("retry", "print"));
  await openRecords();
  fireEvent.click(await waitButtonEnabled("重试"));
  expect(await screen.findByText("暂未确认原请求是否已发送，请先核实，禁止直接重试")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "打印箱唛" }));
  expect(await screen.findByText("没有打印箱唛的权限，或这个货件不在你的数据范围内")).toBeInTheDocument();
});

test("allocation preview errors use the preview action wording", async () => {
  mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]),
    previewError: new BackendRequestError(409, "WFS_NO_ELIGIBLE_BOXES"),
  });
  renderPage(permissionsFor("create", "preview", "batch"));
  await openCreateDialog();
  expect(await screen.findByText(/已按系统默认值带出/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "核对分箱" }));
  expect(await screen.findByText("没有可创建货件的箱子，请先选择可创建的货件箱子")).toBeInTheDocument();
});

test("create + batch flow: defaults capabilities enable confirm after preview and posts preview_hash to creation-operations", async () => {
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), preview: previewOne, defaultsMeta: metaWithCaps() });
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText(/已按系统默认值带出/)).toBeInTheDocument();
  await vi.waitFor(() => expect(screen.getByText(/1 Main St/)).toBeInTheDocument());
  const confirm = screen.getByRole("button", { name: "确认创建" });
  expect(confirm).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "核对分箱" }));
  await vi.waitFor(() => expect(confirm).toBeEnabled());
  fireEvent.click(confirm);
  await vi.waitFor(() => {
    const call = requests.find((r) => r.method === "POST" && r.path === "/api/pmc/wfs/pending-packing/creation-operations");
    expect(call).toBeTruthy();
    const payload = JSON.parse(String(call?.body));
    expect(payload.preview_hash).toBe("a".repeat(64));
    expect(payload.address_id).toBe("a1");
    expect(payload.return_address).toEqual(defaults.return_address);
    expect(payload.order_id).toBe(ORDER_2);
    expect(payload.shipment_count).toBe(1);
  });
});

test("preview displays box dimensions and gross weight with two decimals and safe placeholders", async () => {
  const previewWithRanges: AllocationPreview = {
    order_id: ORDER_2, order_version: 1, box_version: 1, available_boxes: 2, remaining_boxes: 0,
    tickets: [{
      number: 1, boxes: 2, units: 10,
      ranges: [
        { order_id: ORDER_2, pk: "PK-TEST-0002", sku: "SKU-1", box_version: 1, line_id: "l1", line_no: 1, start: 1, end: 1, boxes: 1, units_per_box: 5, units: 5, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3" },
        { order_id: ORDER_2, pk: "PK-TEST-0002", sku: "SKU-1", box_version: 1, line_id: "l1", line_no: 1, start: 2, end: 2, boxes: 1, units_per_box: 5, units: 5, length_cm: "58.5", width_cm: "40.25", height_cm: "45.126", gross_weight_kg: "3.456" },
        { order_id: ORDER_2, pk: "PK-TEST-0002", sku: "SKU-1", box_version: 1, line_id: "l2", line_no: 2, start: 1, end: 1, boxes: 1, units_per_box: 5, units: 5, length_cm: "", width_cm: "40", height_cm: "45", gross_weight_kg: "2.5" },
        { order_id: ORDER_2, pk: "PK-TEST-0002", sku: "SKU-1", box_version: 1, line_id: "l3", line_no: 3, start: 1, end: 1, boxes: 1, units_per_box: 5, units: 5, length_cm: "NaN", width_cm: "40", height_cm: "45", gross_weight_kg: "abc" },
      ],
    }],
    preview_hash: "a".repeat(64),
  };
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), defaultsMeta: metaWithCaps(), preview: previewWithRanges });
  renderPage(permissionsFor("preview", "create", "batch"));
  await openCreateDialog();
  expect(await screen.findByText(/已按系统默认值带出/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "核对分箱" }));
  expect(await screen.findByText(/；58\.00×40\.00×45\.00 cm \/ 3\.00 kg/)).toBeInTheDocument();
  expect(screen.getByText(/；58\.50×40\.25×45\.13 cm \/ 3\.46 kg/)).toBeInTheDocument();
  expect(screen.getByText(/；— \/ 2\.50 kg/)).toBeInTheDocument();
  expect(screen.getByText(/；— \/ —/)).toBeInTheDocument();
  expect(screen.queryByText(/NaN|undefined|Infinity/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeEnabled();
});

test("refresh records: list may return first, but retry stays disabled while detail refetches and only fresh detail allows it", async () => {
  const detailPath = `/api/pmc/wfs/pending-packing/creation-operations/${OP_1}`;
  const allowOp = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
  ]);
  const blockedOp = operation([
    ticketRead({
      id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: false, retry_block_code: "WFS_RETRY_UNSAFE",
      shipments: [
        { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" },
        { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
      ],
    }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
  ]);
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [allowOp] });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let detailCalls = 0;
  const second = deferred<unknown>();
  const third = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === detailPath && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailCalls === 1) return { data: allowOp, meta: metaWithCaps() };
      if (detailCalls === 2) return await second.promise;
      if (detailCalls === 3) return await third.promise;
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download"));
  await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  const listPath = "/api/pmc/wfs/pending-packing/creation-operations";
  const listBefore = requests.filter((r) => r.method === "GET" && r.path === listPath).length;
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBe(2));
  await vi.waitFor(() => expect(requests.filter((r) => r.method === "GET" && r.path === listPath).length).toBeGreaterThan(listBefore));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  expectNoActionPosts(requests);
  second.resolve({ data: allowOp, meta: metaWithCaps() });
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBe(3));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeDisabled();
  third.resolve({ data: blockedOp, meta: metaWithCaps({ labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) });
  expect(await screen.findByText(/暂未确认原请求是否已发送，请先核实，禁止直接重试/)).toBeInTheDocument();
  await vi.waitFor(() => expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument());
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(screen.getByText("当前已暂停创建货件/写入")).toBeInTheDocument();
  expectNoActionPosts(requests);
});

test.each([
  { label: "503", error: new BackendRequestError(503, "WFS_GATEWAY_UNAVAILABLE"), text: /Walmart 公共网关暂不可用/ },
  { label: "network", error: new BackendRequestError(0, "NETWORK_ERROR", undefined, "network"), text: /网络异常/ },
])("refresh failure ($label) keeps write entries disabled despite old cached detail while READY PDF actions stay available", async ({ error, text }) => {
  const detailPath = `/api/pmc/wfs/pending-packing/creation-operations/${OP_1}`;
  const initialOp = operation([
    ticketRead({
      id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
      shipments: [
        { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" },
        { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
      ],
    }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
  ]);
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [initialOp] });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let detailCalls = 0;
  const refresh = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === detailPath && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailCalls === 1) return { data: initialOp, meta: metaWithCaps() };
      if (detailCalls === 2) return await refresh.promise;
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBe(2));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  refresh.reject(error);
  expect(await screen.findByText(/操作详情加载失败，暂不能重试、回查或补取箱唛/)).toBeInTheDocument();
  expect(screen.getByText(text)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "立即回查" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  fireEvent.click(screen.getByRole("button", { name: "立即回查" }));
  fireEvent.click(screen.getByRole("button", { name: "补取箱唛" }));
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  expect(within(dialog).getByRole("button", { name: "打印箱唛" })).toBeEnabled();
  expectNoActionPosts(requests);
});

test("permission revoke/restore isolates query keys: revoked writes disappear, restored pending blocks, late old-permission detail cannot override", async () => {
  const detailPath = `/api/pmc/wfs/pending-packing/creation-operations/${OP_1}`;
  const allowOp = operation([
    ticketRead({
      id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
      shipments: [
        { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" },
        { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
      ],
    }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
  ]);
  const oldPermOp = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: false, retry_block_code: "WFS_RETRY_UNSAFE", shipments: [] }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
  ]);
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [allowOp] });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let detailCalls = 0;
  const oldPerm = deferred<unknown>();
  const newPerm = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === detailPath && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailCalls === 1) return { data: allowOp, meta: metaWithCaps() };
      if (detailCalls === 2) return await oldPerm.promise;
      if (detailCalls === 3) return await newPerm.promise;
    }
    return await original(url, init);
  }) as never);
  const permsA = permissionsFor("retry", "reconcile", "labels", "download", "print");
  const permsB = [VIEW];
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (perms: string[]) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/pmc/wfs/pending-packing"]}>
        <Routes>
          <Route path="/pmc/wfs/pending-packing" element={<PendingCreationPage page={page} scope="tester" permissions={perms} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const { rerender } = render(tree(permsA));
  await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  expect(screen.getByRole("button", { name: "立即回查" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "补取箱唛" })).toBeEnabled();

  rerender(tree(permsB));
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "补取箱唛" })).not.toBeInTheDocument();
  await vi.waitFor(() => expect(detailCalls).toBe(2));

  rerender(tree(permsA));
  await vi.waitFor(() => expect(detailCalls).toBe(3));
  expect(await screen.findByText(/正在(获取|重新获取)操作详情与能力，暂不能重试、回查或补取箱唛/)).toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛"]) {
    for (const button of screen.queryAllByRole("button", { name })) expect(button).toBeDisabled();
  }
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();

  newPerm.resolve({ data: allowOp, meta: metaWithCaps() });
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  expect(screen.getByRole("button", { name: "立即回查" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "补取箱唛" })).toBeEnabled();

  oldPerm.resolve({ data: oldPermOp, meta: metaWithCaps({ labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByText("可重试 1 票")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "补取箱唛" })).toBeEnabled();
});

test("consecutive refreshes with out-of-order detail responses never re-enable writes from an older response", async () => {
  const detailPath = `/api/pmc/wfs/pending-packing/creation-operations/${OP_1}`;
  const allowOp = operation([ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true })]);
  const disallowOp = operation([ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: false, retry_block_code: "WFS_RETRY_UNSAFE" })]);
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [allowOp] });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let detailCalls = 0;
  const second = deferred<unknown>();
  const third = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === detailPath && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailCalls === 1) return { data: allowOp, meta: metaWithCaps() };
      if (detailCalls === 2) return await second.promise;
      if (detailCalls === 3) return await third.promise;
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry"));
  await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBe(2));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBe(3));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeDisabled();
  // 旧请求（第 2 次）晚到且内容为允许，但当前第 3 次仍未确认：不得重新启用重试。
  second.resolve({ data: allowOp, meta: metaWithCaps() });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeDisabled();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  // 只以当前 queryKey 的最新成功详情为准：第 3 次返回不允许，保持禁用并显示原因。
  third.resolve({ data: disallowOp, meta: metaWithCaps() });
  expect(await screen.findByText(/暂不可重试：暂未确认原请求是否已发送，请先核实，禁止直接重试/)).toBeInTheDocument();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expectNoActionPosts(requests);
});

test.each([
  { label: "id 返回另一操作", bad: badDetailWith({ id: OP_B }) },
  { label: "id 缺失", bad: omitIdentityField(badDetailWith({}), "id") },
  { label: "id 畸形(数字)", bad: badDetailWith({ id: 12345 }) },
  { label: "id 空串", bad: badDetailWith({ id: "" }) },
  { label: "id 空白串", bad: badDetailWith({ id: "   " }) },
  { label: "id 非 UUID bad", bad: badDetailWith({ id: "bad" }) },
  { label: "id 畸形 UUID", bad: badDetailWith({ id: "11111111-1111-1111-1111-11111111111" }) },
  { label: "order_id 缺失", bad: omitIdentityField(badDetailWith({}), "order_id") },
  { label: "order_id=null", bad: badDetailWith({ order_id: null }) },
  { label: "order_id 非字符串(数字)", bad: badDetailWith({ order_id: 123 }) },
  { label: "order_id 非字符串(对象)", bad: badDetailWith({ order_id: { id: ORDER_2 } }) },
  { label: "order_id 空串", bad: badDetailWith({ order_id: "" }) },
  { label: "order_id 空白串", bad: badDetailWith({ order_id: "   " }) },
  { label: "order_id bad 字符串", bad: badDetailWith({ order_id: "bad" }) },
  { label: "order_id 非 UUID 字符串", bad: badDetailWith({ order_id: "o-other" }) },
  { label: "order_id 畸形 UUID", bad: badDetailWith({ order_id: "22222222-2222-4222-8222-22222222222" }) },
  { label: "order_id 不一致", bad: badDetailWith({ order_id: ORDER_OTHER }) },
])("detail identity mismatch ($label) rejects mismatched tickets/capabilities with zero action requests and recovers on valid detail", async ({ bad }) => {
  const opA = mismatchOpA();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [opA], actionCalls });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let detailCalls = 0;
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_A}` && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailCalls === 1) return { data: bad, meta: metaWithCaps() };
      return { data: opA, meta: metaWithCaps() };
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await screen.findByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.queryByText("PMC-B-9999")).not.toBeInTheDocument();
  expect(screen.queryByText("SB-BAD")).not.toBeInTheDocument();
  expect(screen.queryByText(/结果未决/)).not.toBeInTheDocument();
  expect(screen.getByText("PMC-A-0001")).toBeInTheDocument();
  expect(screen.getByText("SA-READY")).toBeInTheDocument();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  const writeButtons = [
    ...screen.queryAllByRole("button", { name: "重试" }),
    ...screen.queryAllByRole("button", { name: "立即回查" }),
    ...screen.queryAllByRole("button", { name: "补取箱唛" }),
  ];
  expect(writeButtons.length).toBeGreaterThan(0);
  for (const button of writeButtons) {
    expect(button).toBeDisabled();
    fireEvent.click(button);
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  const download = within(dialog).getByRole("button", { name: "下载箱唛" });
  expect(download).toBeEnabled();
  fireEvent.click(download);
  await vi.waitFor(() => expect(vi.mocked(backendDownload)).toHaveBeenCalledTimes(1));
  expect(vi.mocked(backendDownload).mock.calls[0][0]).toContain("/labels/SA-READY");
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "刷新记录" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  expect(screen.queryByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).not.toBeInTheDocument();
  expect(await screen.findByText(/未发送已证实，可重试/)).toBeInTheDocument();
  await waitButtonEnabled("重试");
  expectZeroActions(actionCalls);
});

test("detail refresh pending hides old retry prompts; returned identity mismatch stays blocked with zero actions; valid detail restores", async () => {
  const opA = mismatchOpA();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests } = mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [opA], actionCalls });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let detailCalls = 0;
  const second = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_A}` && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailCalls === 1) return { data: opA, meta: metaWithCaps() };
      if (detailCalls === 2) return await second.promise;
      return { data: opA, meta: metaWithCaps() };
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  await openRecords();
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  expect(await screen.findByText(/未发送已证实，可重试/)).toBeInTheDocument();
  await waitButtonEnabled("重试");
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBe(2));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重试" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expectZeroActions(actionCalls);
  second.resolve({ data: mismatchOpB(), meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) });
  expect(await screen.findByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.queryByText("PMC-B-9999")).not.toBeInTheDocument();
  expect(screen.queryByText("SB-BAD")).not.toBeInTheDocument();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛"]) {
    for (const button of screen.queryAllByRole("button", { name })) {
      expect(button).toBeDisabled();
      fireEvent.click(button);
    }
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(await screen.findByText("可重试 1 票")).toBeInTheDocument();
  expect(screen.queryByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).not.toBeInTheDocument();
  await waitButtonEnabled("重试");
});

test("switching operation IDs isolates detail queries: late previous-operation response does not leak or enable current operation", async () => {
  const op1 = operation([
    ticketRead({
      id: "tOld", number: 1, inbound_order_id: "PMC-OLD-1", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
      shipments: [{ shipment_id: "S-OLD", label_state: "READY", fc: "FCO", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: OP_1, order_id: ORDER_2 });
  const op2 = operation([
    ticketRead({
      id: "tNew", number: 2, inbound_order_id: "PMC-NEW-2", delivery_state: "NOT_SENT_PROVEN", retry_allowed: false, retry_block_code: "WFS_RETRY_UNSAFE",
      shipments: [{ shipment_id: "S-NEW", label_state: "READY", fc: "FCN", prints: 0, platform_status: null }],
    }),
  ], { id: OP_2, order_id: ORDER_2 });
  const ops = [op1];
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: ops, actionCalls });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  const oldDetail = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if ((init?.method ?? "GET") === "GET" && path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_1}`) return await oldDetail.promise;
    if ((init?.method ?? "GET") === "GET" && path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_2}`) return { data: op2, meta: metaWithCaps() };
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download"));
  await openRecords();
  expect(await screen.findByText(/正在获取操作详情与能力/)).toBeInTheDocument();
  ops.splice(0, ops.length, op2);
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(await screen.findByText(/暂不可重试：暂未确认原请求是否已发送，请先核实，禁止直接重试/)).toBeInTheDocument();
  expect(screen.getByText("S-NEW")).toBeInTheDocument();
  expect(screen.queryByText("S-OLD")).not.toBeInTheDocument();
  oldDetail.resolve({ data: op1, meta: metaWithCaps() });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByText("PMC-OLD-1")).not.toBeInTheDocument();
  expect(screen.queryByText("S-OLD")).not.toBeInTheDocument();
  expect(screen.queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  expect(screen.queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
});

test("one operation refreshing its detail does not hide another confirmed operation's retry entry", async () => {
  const op1 = operation([
    ticketRead({ id: "t1", number: 1, inbound_order_id: "PMC-1", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
  ], { id: OP_1, order_id: ORDER_2 });
  const op2 = operation([
    ticketRead({ id: "t2", number: 1, inbound_order_id: "PMC-2", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
  ], { id: OP_2, order_id: ORDER_2 });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({ meta: baseMeta(), rows: list([pendingRow(true)]), records: [op1, op2], actionCalls });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let op1DetailCalls = 0;
  const op1Second = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if ((init?.method ?? "GET") === "GET" && path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_1}`) {
      op1DetailCalls += 1;
      if (op1DetailCalls === 1) return { data: op1, meta: metaWithCaps() };
      return await op1Second.promise;
    }
    if ((init?.method ?? "GET") === "GET" && path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_2}`) {
      return { data: op2, meta: metaWithCaps() };
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download"));
  await openRecords();
  await vi.waitFor(() => expect(screen.getAllByText("可重试 1 票").length).toBe(2));
  await vi.waitFor(() => expect(screen.getAllByRole("button", { name: "重试" }).every((b) => !b.hasAttribute("disabled"))).toBe(true));
  const retryButtons = screen.getAllByRole("button", { name: "重试" });
  fireEvent.click(retryButtons[0]);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: OP_1, action: "retry" }]));
  await vi.waitFor(() => expect(op1DetailCalls).toBe(2));
  expect(await screen.findByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeInTheDocument();
  expect(screen.getAllByText("可重试 1 票").length).toBe(1);
  const during = screen.getAllByRole("button", { name: "重试" });
  expect(during.some((b) => b.hasAttribute("disabled"))).toBe(true);
  expect(during.some((b) => !b.hasAttribute("disabled"))).toBe(true);
  op1Second.resolve({ data: op1, meta: metaWithCaps() });
  await vi.waitFor(() => expect(screen.getAllByText("可重试 1 票").length).toBe(2));
  await vi.waitFor(() => expect(screen.getAllByRole("button", { name: "重试" }).every((b) => !b.hasAttribute("disabled"))).toBe(true));
});

test.each(listBadVariants)("invalid list operation ($label) is filtered: no tickets/shipments shown, no detail or action request, valid operation still works", async ({ bad, restricted }) => {
  const valid = listValidOp();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]), records: [bad, valid],
    actionCalls,
    details: {
      [OP_VALID]: { data: valid, meta: metaWithCaps() },
      [OP_BAD]: { data: { ...listBadOpBase(), order_id: (bad as unknown as Record<string, unknown>).order_id } as unknown as CreationOperation, meta: metaWithCaps() },
    },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download"));
  const dialog = await openRecords();
  if (restricted) {
    expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
    expect(within(dialog).getByText(/以下候选关联记录已拒绝展示与操作/)).toBeInTheDocument();
  } else {
    expect(await within(dialog).findByText("部分操作记录身份信息不完整或与当前打包单不一致，已拒绝展示与操作")).toBeInTheDocument();
  }
  expect(await within(dialog).findByText(/可重试 1 票/)).toBeInTheDocument();
  expect(within(dialog).getByText("PMC-VALID-0001")).toBeInTheDocument();
  expect(within(dialog).getByText("SV-READY")).toBeInTheDocument();
  expect(screen.queryByText("PMC-B-9999")).not.toBeInTheDocument();
  expect(screen.queryByText("SB-BAD")).not.toBeInTheDocument();
  expect(detailRequests).toEqual([OP_VALID]);
  await waitButtonEnabled("重试");
  expect(screen.getByText("可重试 1 票")).toBeInTheDocument();
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("selected orderId prop is authoritative: list and detail both replaced with the same other valid order UUID are rejected", async () => {
  const ORDER_A = "20ad9f4b-a4ad-4383-b03d-76253bc5ca5a";
  const ORDER_B = "e4e1d2a8-3b6f-4a8e-9f1d-7c2b5a6d8e90";
  const OP_A = "c7d2a1f3-5e4b-4a9c-8f2d-1b3c5e7a9f01";
  const OP_B = "1b5028df-a1fe-4583-81b7-00f713c709f5";
  const validA = operation([
    ticketRead({
      id: "tA", number: 1, inbound_order_id: "PMC-A-VALID", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
      shipments: [{ shipment_id: "SA-VALID", label_state: "READY", fc: "FCA", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: OP_A, order_id: ORDER_A, state: "PARTIAL" });
  const opB = operation([
    ticketRead({
      id: "tB", number: 9, inbound_order_id: "PMC-B-9999", delivery_state: "UNRESOLVED", retry_allowed: true,
      shipments: [{ shipment_id: "SB-BAD", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: OP_B, order_id: ORDER_B, state: "UNKNOWN" });
  const ops = [opB];
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const rowBase = { ...pendingRow(true), order_id: ORDER_A, pk: "PK-A" };
  const rowPending = rowBase.pending as unknown as Record<string, unknown>;
  const selectedRow = {
    ...rowBase,
    pending: { ...rowPending, order: { ...(rowPending.order as Record<string, unknown>), id: ORDER_A } },
  } as BoardRow;
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([selectedRow], { pending: 1 }),
    records: ops,
    actionCalls,
    details: {
      [OP_A]: { data: validA, meta: metaWithCaps() },
      [OP_B]: { data: opB, meta: metaWithCaps() },
    },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(within(dialog).getByText(/以下候选关联记录已拒绝展示与操作/)).toBeInTheDocument();
  expect(within(dialog).queryByText("PMC-B-9999")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("SB-BAD")).not.toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "补取箱唛" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  const listRequests = requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations");
  expect(listRequests.length).toBeGreaterThan(0);
  for (const request of listRequests) {
    expect(new URL(request.url, "http://x").searchParams.get("order_id")).toBe(ORDER_A);
  }
  ops.splice(0, ops.length, validA);
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  expect(await within(dialog).findByText("PMC-A-VALID")).toBeInTheDocument();
  expect(within(dialog).getByText("SA-VALID")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  await waitButtonEnabled("重试");
  expectZeroActions(actionCalls);
});

test.each([
  { label: "非 UUID bad", orderId: "bad" },
  { label: "含空白 UUID", orderId: ` ${ORDER_2}` },
  { label: "畸形 UUID", orderId: "11111111-1111-1111-1111-11111111111" },
])("selected orderId prop invalid ($label): no list/detail/action requests, fails closed with reason", async ({ orderId }) => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const baseRow = pendingRow(true);
  const basePending = baseRow.pending as unknown as Record<string, unknown>;
  const badOrderRow = {
    ...baseRow, order_id: orderId, pk: "PK-BAD-ORDER",
    pending: { ...basePending, order: { ...(basePending.order as Record<string, unknown>), id: orderId } },
  } as BoardRow;
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([badOrderRow], { pending: 1 }),
    records: [mismatchOpB()],
    actionCalls,
    details: { [OP_B]: { data: mismatchOpB(), meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await within(dialog).findByText("当前所选订单身份无效，已拒绝加载与操作创建记录")).toBeInTheDocument();
  expect(screen.queryByText("PMC-B-9999")).not.toBeInTheDocument();
  expect(screen.queryByText("SB-BAD")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "补取箱唛" })).not.toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  expect(requests.some((r) => r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
});

test("CreationRecords orderId prop empty string: no list/detail/action requests and shows identity reason", async () => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]), records: [mismatchOpA()], actionCalls,
    details: { [OP_A]: { data: mismatchOpA(), meta: metaWithCaps() } },
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <CreationRecords
        orderId="" storeId="9900000001" scope="tester"
        canRecover={() => true} onClose={() => {}} onRefresh={async () => undefined}
      />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("当前所选订单身份无效，已拒绝加载与操作创建记录")).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  expect(requests.some((r) => r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
  expect(screen.queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
});

test("list operation with non-UUID id 'bad' is filtered before detail requests; valid UUID operation still loads and actions normally", async () => {
  const badIdOp = { ...listBadOpBase(), id: "bad", order_id: ORDER_2 } as unknown as CreationOperation;
  const badOp = listBadOpBase();
  const valid = listValidOp();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list([pendingRow(true)]), records: [badIdOp, valid], actionCalls,
    details: {
      [OP_VALID]: { data: valid, meta: metaWithCaps() },
      bad: { data: badOp, meta: metaWithCaps() },
    },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecords();
  expect(await within(dialog).findByText("部分操作记录身份信息不完整或与当前打包单不一致，已拒绝展示与操作")).toBeInTheDocument();
  expect(within(dialog).queryByText("PMC-B-9999")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("SB-BAD")).not.toBeInTheDocument();
  expect(within(dialog).getByText("PMC-VALID-0001")).toBeInTheDocument();
  expect(within(dialog).getByText("SV-READY")).toBeInTheDocument();
  await waitButtonEnabled("重试");
  expect(detailRequests).toEqual([OP_VALID]);
  expect(requests.some((r) => r.path.includes("/creation-operations/bad"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: OP_VALID, action: "retry" }]));
  await vi.waitFor(() => expect(requests.some((r) => r.method === "POST" && r.path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_VALID}/actions` && (r.body ?? "").includes('"action":"retry"'))).toBe(true));
  expect(requests.some((r) => r.path.includes("/creation-operations/bad"))).toBe(false);
});

test("valid selected order A→B→A switch loads each order's own records; late old A response does not leak into B", async () => {
  const ORDER_A = "20ad9f4b-a4ad-4383-b03d-76253bc5ca5a";
  const ORDER_B = "e4e1d2a8-3b6f-4a8e-9f1d-7c2b5a6d8e90";
  const OP_A = "c7d2a1f3-5e4b-4a9c-8f2d-1b3c5e7a9f01";
  const OP_B = "1b5028df-a1fe-4583-81b7-00f713c709f5";
  const validA = operation([
    ticketRead({
      id: "tA", number: 1, inbound_order_id: "PMC-A-VALID", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
      shipments: [{ shipment_id: "SA-VALID", label_state: "READY", fc: "FCA", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: OP_A, order_id: ORDER_A, state: "PARTIAL" });
  const validB = operation([
    ticketRead({
      id: "tB", number: 1, inbound_order_id: "PMC-B-VALID", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
      shipments: [{ shipment_id: "SB-VALID", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: OP_B, order_id: ORDER_B, state: "PARTIAL" });
  mockApi({
    meta: baseMeta(),
    rows: list([
      { ...pendingRow(true), order_id: ORDER_A, pk: "PK-A" },
      { ...pendingRow(false), order_id: ORDER_B, pk: "PK-B" },
    ], { pending: 2 }),
  });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let opADetailCalls = 0;
  const oldA = deferred<unknown>();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const parsed = new URL(String(url), "http://x");
    if (parsed.pathname === "/api/pmc/wfs/pending-packing/creation-operations" && (init?.method ?? "GET") === "GET") {
      const orderId = parsed.searchParams.get("order_id");
      const items = orderId === ORDER_A ? [validA] : orderId === ORDER_B ? [validB] : [];
      return { data: { items, total: items.length }, meta: baseMeta() };
    }
    if (parsed.pathname === `/api/pmc/wfs/pending-packing/creation-operations/${OP_A}` && (init?.method ?? "GET") === "GET") {
      opADetailCalls += 1;
      if (opADetailCalls === 1) return await oldA.promise;
      return { data: validA, meta: metaWithCaps() };
    }
    if (parsed.pathname === `/api/pmc/wfs/pending-packing/creation-operations/${OP_B}` && (init?.method ?? "GET") === "GET") {
      return { data: validB, meta: metaWithCaps() };
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const buttons = await screen.findAllByRole("button", { name: "创建记录" });
  expect(buttons.length).toBe(2);
  fireEvent.click(buttons[0]);
  expect(await screen.findByText(/正在获取操作详情与能力/)).toBeInTheDocument();
  fireEvent.click(buttons[1]);
  expect(await screen.findByText("PMC-B-VALID")).toBeInTheDocument();
  expect(screen.getByText("SB-VALID")).toBeInTheDocument();
  expect(screen.queryByText("PMC-A-VALID")).not.toBeInTheDocument();
  expect(screen.queryByText("SA-VALID")).not.toBeInTheDocument();
  await waitButtonEnabled("重试");
  oldA.resolve({ data: validA, meta: metaWithCaps() });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.getByText("PMC-B-VALID")).toBeInTheDocument();
  expect(screen.queryByText("PMC-A-VALID")).not.toBeInTheDocument();
  expect(screen.queryByText("SA-VALID")).not.toBeInTheDocument();
  await waitButtonEnabled("重试");
  fireEvent.click(buttons[0]);
  expect(await screen.findByText("PMC-A-VALID")).toBeInTheDocument();
  expect(screen.getByText("SA-VALID")).toBeInTheDocument();
  expect(screen.queryByText("PMC-B-VALID")).not.toBeInTheDocument();
  expect(screen.queryByText("SB-VALID")).not.toBeInTheDocument();
  await waitButtonEnabled("重试");
  expect(opADetailCalls).toBeGreaterThanOrEqual(2);
});

test("linked secondary order B with fresh rows/list/shipment/range evidence is verified by detail, then displayed and actions/download use full operation identity and detail capabilities", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const opList = linkedOp({}, { shipments: shipmentDetail });
  const opDetail = linkedOp({}, { shipments: shipmentDetail });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [opList],
    actionCalls,
    details: {
      [LINK_OP]: {
        data: opDetail,
        meta: metaWithCaps({
          create: { enabled: false, reason_code: "FORBIDDEN" },
          reconcile: { enabled: true, reason_code: null },
          labels: { enabled: false, reason_code: "FORBIDDEN" },
        }),
      },
    },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await vi.waitFor(() => expect(detailRequests).toEqual([LINK_OP]));
  const reconcile = await waitButtonEnabled("立即回查");
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "补取箱唛" })).not.toBeInTheDocument();
  expect(within(dialog).getByText("1 / 1")).toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  const download = within(dialog).getByRole("button", { name: "下载箱唛" });
  expect(download).toBeEnabled();
  expect(within(dialog).getByRole("button", { name: "打印箱唛" })).toBeEnabled();
  fireEvent.click(download);
  await vi.waitFor(() => expect(vi.mocked(backendDownload)).toHaveBeenCalledTimes(1));
  expect(vi.mocked(backendDownload).mock.calls[0][0]).toBe(`/api/pmc/wfs/pending-packing/creation-operations/${LINK_OP}/labels/SB-LINK`);
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
  expect(requests.some((r) => r.method === "POST" && r.path === `/api/pmc/wfs/pending-packing/creation-operations/${LINK_OP}/actions` && r.body === JSON.stringify({ action: "reconcile" }))).toBe(true);
});

test("primary main order A entry remains unchanged when rows also contain secondary pending order B", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOp({}, { shipments: shipmentDetail });
  mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [op],
    details: {
      [LINK_OP]: {
        data: op,
        meta: metaWithCaps({
          create: { enabled: false, reason_code: "FORBIDDEN" },
          reconcile: { enabled: true, reason_code: null },
          labels: { enabled: false, reason_code: "FORBIDDEN" },
        }),
      },
    },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-A-LINK");
  await waitButtonEnabled("立即回查");
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
});

test("selected secondary order B with empty list returns no linked candidate, no detail/action requests and no record display", async () => {
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow({}, { occupied_boxes: 0, occupied_line_ids: [] })], { pending: 1, submitting: 1 }),
    records: [],
    actionCalls,
    details: { [LINK_OP]: { data: linkedOp(), meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await vi.waitFor(() => expect(requests.some((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations" && new URL(r.url, "http://x").searchParams.get("order_id") === LINK_SECOND)).toBe(true));
  expect(detailRequests).toEqual([]);
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "补取箱唛" })).not.toBeInTheDocument();
});

test("released order loses current occupancy and then list candidate: linked record is hidden without extra detail/action requests; stale list cannot keep it", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOp({}, { shipments: shipmentDetail });
  const rowsList = list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 });
  const records = [op];
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: rowsList, records, actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  rowsList.items.splice(0, rowsList.items.length,
    linkedShipmentRow(),
    linkedPendingRow({}, { occupied_boxes: 0, occupied_line_ids: [] }));
  fireEvent.click(screen.getByRole("button", { name: /^刷\s*新$/ }));
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/列表或当前占箱证据不足/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "下载箱唛" })).not.toBeInTheDocument();
  expect(detailRequests).toEqual([LINK_OP]);
  records.splice(0, records.length);
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument());
  expect(detailRequests).toEqual([LINK_OP]);
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("linked candidate with missing independent shipment row is restricted with zero detail/actions and no ticket/file; restoring row allows verification, download and actions", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOp({}, { shipments: shipmentDetail });
  const rowsList = list([linkedPendingRow()], { pending: 1 });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: rowsList, records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/缺少该操作的独立货件行/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "下载箱唛" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "补取箱唛" })).not.toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
  rowsList.items.splice(0, rowsList.items.length, linkedShipmentRow(), linkedPendingRow());
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailRequests).toEqual([LINK_OP]));
  const reconcile = await waitButtonEnabled("立即回查");
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  const download = within(dialog).getByRole("button", { name: "下载箱唛" });
  expect(download).toBeEnabled();
  fireEvent.click(download);
  await vi.waitFor(() => expect(vi.mocked(backendDownload)).toHaveBeenCalledTimes(1));
  expect(vi.mocked(backendDownload).mock.calls[0][0]).toBe(`/api/pmc/wfs/pending-packing/creation-operations/${LINK_OP}/labels/SB-LINK`);
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
});

test.each([
  {
    label: "range 不含所选副单",
    make: () => ({ rows: [linkedShipmentRow(), linkedPendingRow()], op: linkedOp({}, {}, false) }),
  },
  {
    label: "分箱行与当前占箱不一致",
    make: () => ({ rows: [linkedShipmentRow(), linkedPendingRow({}, { occupied_line_ids: [ORDER_OTHER] })], op: linkedOp() }),
  },
  {
    label: "缺少所选待创建行",
    make: () => ({ rows: [linkedShipmentRow({ order_id: LINK_SECOND })], op: linkedOp() }),
  },
  {
    label: "所选待创建行重复",
    make: () => ({ rows: [linkedShipmentRow(), linkedPendingRow(), linkedPendingRow({ key: "pending:duplicate", pk: "PK-B-LINK-2" })], op: linkedOp() }),
  },
  {
    label: "独立货件行重复冲突",
    make: () => ({
      rows: [
        linkedShipmentRow(),
        linkedShipmentRow({ key: "ticket:duplicate" }, { ticket_id: "99999999-9999-4999-8999-999999999999" }),
        linkedPendingRow(),
      ],
      op: linkedOp(),
    }),
  },
  {
    label: "货件行店铺与所选行不一致",
    make: () => ({ rows: [linkedShipmentRow({}, { store_id: "other-store" }), linkedPendingRow()], op: linkedOp() }),
  },
  {
    label: "货件行来源账号与所选行不一致",
    make: () => ({ rows: [linkedShipmentRow({}, { source_account_ref: "other-source" }), linkedPendingRow()], op: linkedOp() }),
  },
  {
    label: "货件行票据主单与操作主单不一致",
    make: () => ({ rows: [linkedShipmentRow({}, { order_id: ORDER_OTHER }), linkedPendingRow()], op: linkedOp() }),
  },
  {
    label: "所选待创建行来源账号与货件行不一致",
    make: () => ({
      rows: [linkedShipmentRow(), linkedPendingRow({}, {}, { source_account_ref: "other-source" })],
      op: linkedOp(),
    }),
  },
])("linked evidence conflict ($label): restricted without detail/action requests or ticket/file display", async ({ make }) => {
  const { rows, op } = make();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list(rows), records: [op], actionCalls,
    details: { [LINK_OP]: { data: linkedOp({}, { shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }] }), meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk(rows.some((r) => r.kind === "pending" && r.order_id === LINK_SECOND) ? "PK-B-LINK" : "PK-A-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("linked detail revalidation gate: pending detail hides linked record; detail mismatch or failure keeps it restricted with no ticket/file/actions", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const opList = linkedOp({}, { shipments: shipmentDetail });
  const opDetail = linkedOp({}, { shipments: shipmentDetail });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [opList], actionCalls,
    details: { [LINK_OP]: { data: opDetail, meta: metaWithCaps() } },
  });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  const detailPath = `/api/pmc/wfs/pending-packing/creation-operations/${LINK_OP}`;
  const gate = deferred<unknown>();
  let detailCalls = 0;
  let detailMode: "gate" | "mismatch" | "error" = "gate";
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (path === detailPath && (init?.method ?? "GET") === "GET") {
      detailCalls += 1;
      if (detailMode === "gate") return await gate.promise;
      if (detailMode === "mismatch") return { data: linkedOp({}, { shipments: shipmentDetail }, false), meta: metaWithCaps() };
      throw new BackendRequestError(503, "WFS_GATEWAY_UNAVAILABLE");
    }
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText(/正在获取关联操作详情与能力，关联记录暂不能确认/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  gate.resolve({ data: opDetail, meta: metaWithCaps() });
  await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  // 刷新记录触发详情重取：返回 range 不含 B 的详情 → 关联记录隐藏并受限
  detailMode = "mismatch";
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBeGreaterThanOrEqual(2));
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "下载箱唛" })).not.toBeInTheDocument();
  // 再刷新：详情 503 仍 fail-closed
  detailMode = "error";
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailCalls).toBeGreaterThanOrEqual(3));
  expect(await within(dialog).findByText(/关联操作详情加载失败，关联记录暂不能确认/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
});

test("linked record respects full-operation batch rules and detail capabilities/permissions", async () => {
  const secondTicket = ticketRead({ id: "22222222-2222-4222-8222-222222222222", number: 2, delivery_state: "UNRESOLVED", retry_allowed: true });
  const opList = operation([linkedTicketRead(), secondTicket], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
  const opDetail = operation([linkedTicketRead(), secondTicket], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [opList], actionCalls,
    details: { [LINK_OP]: { data: opDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null }, labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  const reconcile = await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("同批还有未决票，保持占箱；请先回查或人工核实，暂不能重试")).toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
});

test("rows error/staleness makes linked evidence unconfirmed without extra detail requests; restoring rows restores linked display", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOp({}, { shipments: shipmentDetail });
  const state: ApiState = {
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [op], details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  };
  const { detailRequests } = mockApi(state);
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  state.rowsError = new BackendRequestError(503, "WFS_GATEWAY_UNAVAILABLE");
  fireEvent.click(screen.getByRole("button", { name: /^刷\s*新$/ }));
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/当前待创建货件列表加载失败或已过期/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(detailRequests).toEqual([LINK_OP]);
  state.rowsError = undefined;
  fireEvent.click(screen.getByRole("button", { name: /^刷\s*新$/ }));
  await vi.waitFor(() => expect(detailRequests.length).toBeGreaterThanOrEqual(2));
  await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
});

test("list query error/staleness after prior success makes linked evidence unconfirmed; restoring list restores linked display", async () => {
  const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOp({}, { shipments: shipmentDetail });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { detailRequests } = mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  const original = vi.mocked(backendRequest).getMockImplementation()!;
  let failList = false;
  let listAttempts = 0;
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
    const [path] = String(url).split("?");
    if (failList && path === "/api/pmc/wfs/pending-packing/creation-operations" && (init?.method ?? "GET") === "GET") {
      listAttempts += 1;
      throw new BackendRequestError(503, "WFS_GATEWAY_UNAVAILABLE");
    }
    if (path === "/api/pmc/wfs/pending-packing/creation-operations" && (init?.method ?? "GET") === "GET") listAttempts += 1;
    return await original(url, init);
  }) as never);
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  const attemptsBeforeFailure = listAttempts;
  failList = true;
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/创建记录列表正在刷新或加载失败/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "下载箱唛" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  await vi.waitFor(() => expect(within(dialog).getByText(/Walmart 公共网关暂不可用|创建记录加载失败/)).toBeInTheDocument());
  const attemptsAfterFailure = listAttempts;
  expect(attemptsAfterFailure).toBeGreaterThan(attemptsBeforeFailure);
  failList = false;
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(listAttempts).toBeGreaterThan(attemptsAfterFailure));
  await vi.waitFor(() => expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument());
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  await waitButtonEnabled("立即回查");
  expect(detailRequests.length).toBeGreaterThanOrEqual(2);
});

test.each([
  { label: "其它票无独立货件行", otherRowPresent: false },
  { label: "其它票有合法独立货件行", otherRowPresent: true },
])("linked multi-ticket operation ($label): other ticket without selected-B range or row does not block; linked ticket verifies and displays", async ({ otherRowPresent }) => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const opList = linkedMultiTicketOp(false, {}, { shipments });
  const opDetail = linkedMultiTicketOp(false, {}, { shipments });
  const rows = [
    linkedShipmentRow(),
    linkedPendingRow(),
    ...(otherRowPresent ? [linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" })] : []),
  ];
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { detailRequests } = mockApi({
    meta: baseMeta(), rows: list(rows, { pending: 1, submitting: 1 }),
    records: [opList], actionCalls,
    details: { [LINK_OP]: { data: opDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  await vi.waitFor(() => expect(detailRequests).toEqual([LINK_OP]));
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(within(dialog).getByText("2 / 1")).toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  expectZeroActions(actionCalls);
});

test("multiple consistent current shipment rows for the same linked ticket (multi-shipment) are allowed", async () => {
  const shipments = [
    { shipment_id: "SB-LINK-1", label_state: "READY" as const, fc: "FCB1", prints: 0, platform_status: "DELIVERED" },
    { shipment_id: "SB-LINK-2", label_state: "READY" as const, fc: "FCB2", prints: 0, platform_status: "DELIVERED" },
  ];
  const op = linkedOp({}, { shipments });
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([
      linkedShipmentRow({ key: "ticket:multi-1", pk: "PK-A-LINK-1" }),
      linkedShipmentRow({ key: "ticket:multi-2", pk: "PK-A-LINK-2" }),
      linkedPendingRow(),
    ], { pending: 1, submitting: 2 }),
    records: [op],
    details: { [LINK_OP]: { data: op, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(within(dialog).getByText("1 / 2")).toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK-1")).toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK-2")).toBeInTheDocument();
});

test("overlapping same-line same-box two-ticket ranges conflict with zero detail/action requests", async () => {
  const op = linkedMultiTicketOp(true);
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([
      linkedShipmentRow(),
      linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }),
      linkedPendingRow(),
    ], { pending: 1, submitting: 2 }),
    records: [op],
    actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/副单分箱箱段重叠或重复/)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

const otherTicketConflictRows: { label: string; row: BoardRow }[] = [
  { label: "错主单", row: linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2", order_id: ORDER_OTHER }) },
  { label: "错店", row: linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }, { store_id: "other-store" }) },
  { label: "错来源", row: linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }, { source_account_ref: "other-source" }) },
  { label: "畸形 UUID", row: linkedShipmentRowFor("bad", { key: "ticket:bad", pk: "PK-A-LINK-2" }) },
  { label: "ticket 不在 op.tickets", row: linkedShipmentRowFor("99999999-9999-4999-8999-999999999999", { pk: "PK-A-LINK-2" }) },
];

test.each(otherTicketConflictRows)("other ticket shipment row conflict ($label): conflict with zero detail/action requests", async ({ row }) => {
  const op = linkedMultiTicketOp(false);
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), row, linkedPendingRow()], { pending: 1, submitting: 2 }),
    records: [op],
    actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/该操作的独立货件行.*不一致/)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("other ticket shipment row conflict restores to a consistent row: linked record confirms, requests detail and displays", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedMultiTicketOp(false, {}, { shipments });
  const rowsList = list([
    linkedShipmentRow(),
    linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }, { store_id: "other-store" }),
    linkedPendingRow(),
  ], { pending: 1, submitting: 2 });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { detailRequests } = mockApi({
    meta: baseMeta(), rows: rowsList, records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  rowsList.items.splice(0, rowsList.items.length,
    linkedShipmentRow(),
    linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }),
    linkedPendingRow());
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await vi.waitFor(() => expect(detailRequests).toEqual([LINK_OP]));
  await waitButtonEnabled("立即回查");
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  expectZeroActions(actionCalls);
});

const detailLineVariants: { label: string; bLineIds: unknown[] }[] = [
  { label: "改为另一 UUID", bLineIds: [LINK_LINE_EXTRA] },
  { label: "新增异 line_id", bLineIds: [LINK_LINE_B, LINK_LINE_EXTRA] },
  { label: "缺失", bLineIds: [undefined] },
  { label: "null", bLineIds: [null] },
  { label: "空串", bLineIds: [""] },
  { label: "空白串", bLineIds: ["   "] },
  { label: "非 UUID", bLineIds: ["bad"] },
];

test.each(detailLineVariants)("detail secondary range line_id mismatch ($label): detail rejected, no ticket/retry prompts, zero action requests", async ({ bLineIds }) => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const opList = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B]));
  const badDetail = linkedOpWithTicket(linkedTicketWithBRanges(bLineIds, { shipments }));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [opList], actionCalls,
    details: { [LINK_OP]: { data: badDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(within(dialog).queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("detail secondary line_id mismatch recovers after valid detail refetch and actions work again", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const validOp = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B], { shipments }));
  const badDetail = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_EXTRA], { shipments }));
  const details: Record<string, DetailSpec> = {
    [LINK_OP]: { data: badDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) },
  };
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [validOp], actionCalls, details,
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  details[LINK_OP] = { data: validOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) };
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  const reconcile = await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
});

const preflightLineVariants: { label: string; bLineIds: unknown[]; reason: RegExp }[] = [
  { label: "列表与详情同时缺失 line_id", bLineIds: [undefined], reason: /line_id 缺失或非法/ },
  { label: "列表与详情同时 null line_id", bLineIds: [null], reason: /line_id 缺失或非法/ },
  { label: "列表与详情同时空串 line_id", bLineIds: [""], reason: /line_id 缺失或非法/ },
  { label: "列表与详情同时非 UUID line_id", bLineIds: ["bad"], reason: /line_id 缺失或非法/ },
  { label: "列表与详情同时空白 line_id", bLineIds: ["   "], reason: /line_id 缺失或非法/ },
  { label: "列表副单 range line_id 不在 occupied_line_ids", bLineIds: [LINK_LINE_EXTRA], reason: /分箱行不在当前所选订单占箱行内/ },
];

test.each(preflightLineVariants)("preflight secondary range line_id invalid ($label): zero detail GET, restricted, zero action requests", async ({ bLineIds, reason }) => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOpWithTicket(linkedTicketWithBRanges(bLineIds, { shipments }));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(reason)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

const occupancyVariants: { label: string; pending: Record<string, unknown> }[] = [
  { label: "occupied_boxes 与 occupied_line_ids 同时缺失", pending: { occupied_boxes: undefined, occupied_line_ids: undefined } },
  { label: "occupied_boxes 缺失", pending: { occupied_boxes: undefined } },
  { label: "occupied_boxes=0", pending: { occupied_boxes: 0 } },
  { label: "occupied_boxes 负数", pending: { occupied_boxes: -2 } },
  { label: "occupied_boxes 非数字", pending: { occupied_boxes: "1" } },
  { label: "occupied_boxes=NaN", pending: { occupied_boxes: Number.NaN } },
  { label: "occupied_line_ids 缺失", pending: { occupied_line_ids: undefined } },
  { label: "occupied_line_ids 空数组", pending: { occupied_line_ids: [] } },
  { label: "occupied_line_ids null", pending: { occupied_line_ids: null } },
  { label: "occupied_line_ids 非数组", pending: { occupied_line_ids: LINK_LINE_B } },
  { label: "occupied_line_ids 含非 UUID 项", pending: { occupied_line_ids: [LINK_LINE_B, "bad"] } },
  { label: "occupied_line_ids 含非字符串项", pending: { occupied_line_ids: [LINK_LINE_B, 123] } },
];

test.each(occupancyVariants)("pending occupancy evidence invalid ($label): zero detail GET, restricted, zero action requests", async ({ pending }) => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const op = linkedOp({}, { shipments });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow({}, pending)], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/列表或当前占箱证据不足/)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("linked ticket with multiple secondary ranges uses exact line_id set in detail revalidation; refresh cannot bypass mismatch", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const pending = linkedPendingRow({}, { occupied_boxes: 2, occupied_line_ids: [LINK_LINE_B, LINK_LINE_EXTRA] });
  const opList = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B, LINK_LINE_EXTRA]));
  const opDetail = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B, LINK_LINE_EXTRA], { shipments }));
  const details: Record<string, DetailSpec> = {
    [LINK_OP]: { data: opDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) },
  };
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({
    meta: baseMeta(), rows: list([linkedShipmentRow(), pending], { pending: 1, submitting: 1 }),
    records: [opList], actionCalls, details,
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  details[LINK_OP] = {
    data: linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B], { shipments })),
    meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }),
  };
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  details[LINK_OP] = { data: opDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) };
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
});

test("QA native [2,1] split: two linked tickets with non-overlapping same-line box ordinals verify, display both tickets/shipments, and allow actions", async () => {
  const shipment1 = [{ shipment_id: "SB-N1", label_state: "READY" as const, fc: "FC1", prints: 0, platform_status: "DELIVERED" }];
  const shipment2 = [{ shipment_id: "SB-N2", label_state: "READY" as const, fc: "FC2", prints: 0, platform_status: "DELIVERED" }];
  const opList = operation([
    linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()]),
    linkedTicketWithRanges(NATIVE_TICKET2, 2, [nativeRangeB2()]),
  ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" });
  const opDetail = operation([
    linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()], { shipments: shipment1 }),
    linkedTicketWithRanges(NATIVE_TICKET2, 2, [nativeRangeB2()], { shipments: shipment2 }),
  ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" });
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([...nativeShipmentRows(), nativePendingRow()], { pending: 1, submitting: 2 }),
    records: [opList],
    actionCalls,
    details: {
      [NATIVE_OP]: {
        data: opDetail,
        meta: metaWithCaps({
          create: { enabled: false, reason_code: "FORBIDDEN" },
          reconcile: { enabled: true, reason_code: null },
          labels: { enabled: false, reason_code: "FORBIDDEN" },
        }),
      },
    },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-NATIVE");
  const reconcile = await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([NATIVE_OP]);
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(within(dialog).getByText("2 / 2")).toBeInTheDocument();
  expect(await within(dialog).findByText("SB-N1")).toBeInTheDocument();
  expect(await within(dialog).findByText("SB-N2")).toBeInTheDocument();
  const downloads = within(dialog).getAllByRole("button", { name: "下载箱唛" });
  expect(downloads.length).toBe(2);
  expect(downloads.every((button) => !button.hasAttribute("disabled"))).toBe(true);
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: NATIVE_OP, action: "reconcile" }]));
});

const nativeCounterexampleCases: { label: string; reason: RegExp; make: () => { rows: BoardRow[]; op: CreationOperation } }[] = [
  {
    label: "同线同箱序重叠",
    reason: /副单分箱箱段重叠或重复/,
    make: () => {
      const op = operation([
        linkedTicketWithRanges(NATIVE_TICKET1, 1, [
          nativeRangeA(),
          nativeRange(NATIVE_SECOND, NATIVE_LINE_B, "PK-B-NATIVE", "TEST-B", 1, 2, 2, 8),
        ]),
        linkedTicketWithRanges(NATIVE_TICKET2, 2, [
          nativeRange(NATIVE_SECOND, NATIVE_LINE_B, "PK-B-NATIVE", "TEST-B", 2, 3, 2, 8),
        ]),
      ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" });
      return {
        rows: [...nativeShipmentRows(), nativePendingRow({ occupied_boxes: 3, total_boxes: 3, available_boxes: 0 })],
        op,
      };
    },
  },
  {
    label: "某关联票缺一致独立行",
    reason: /缺少该操作的独立货件行/,
    make: () => ({
      rows: [nativeShipmentRows()[0], nativePendingRow()],
      op: operation([
        linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()]),
        linkedTicketWithRanges(NATIVE_TICKET2, 2, [nativeRangeB2()]),
      ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "occupied_line_ids 缺失",
    reason: /occupied_line_ids 缺失或含非法行/,
    make: () => ({
      rows: [...nativeShipmentRows(), nativePendingRow({ occupied_line_ids: undefined })],
      op: operation([
        linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()]),
        linkedTicketWithRanges(NATIVE_TICKET2, 2, [nativeRangeB2()]),
      ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "副单范围混入未占用行",
    reason: /不在当前所选订单占箱行内/,
    make: () => ({
      rows: [
        ...nativeShipmentRows(),
        nativePendingRow(
          { occupied_boxes: 2, occupied_line_ids: [NATIVE_LINE_B] },
          {},
          { box_set: linkedPendingBoxSet([{ id: NATIVE_LINE_B, boxes: 3 }, { id: LINK_LINE_EXTRA, boxes: 3 }]) },
        ),
      ],
      op: operation([
        linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()]),
        linkedTicketWithRanges(NATIVE_TICKET2, 2, [
          nativeRange(NATIVE_SECOND, LINK_LINE_EXTRA, "PK-B-NATIVE", "TEST-B", 1, 1, 1, 4),
        ]),
      ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" }),
    }),
  },
];

test.each(nativeCounterexampleCases)("QA native [2,1] counterexample ($label): independently rejected with zero detail GET and zero actions", async ({ make, reason }) => {
  const { rows, op } = make();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(), rows: list(rows, { pending: 1, submitting: 2 }),
    records: [op], actionCalls,
    details: { [NATIVE_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-NATIVE");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(reason)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-N1")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("SB-N2")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

const linkedBRange = (overrides: Record<string, unknown> = {}): Record<string, unknown> =>
  baseLinkedRange({ order_id: LINK_SECOND, pk: "PK-B-LINK", sku: "TEST-B", line_id: LINK_LINE_B, ...overrides });
const rangeBoundaryVariants: {
  label: string;
  rangeOverrides: Record<string, unknown>;
  pendingOverrides?: Record<string, unknown>;
  orderOverrides?: Record<string, unknown>;
  reason: RegExp;
}[] = [
  { label: "start=0", rangeOverrides: { start: 0 }, reason: /start\/end\/boxes 非法/ },
  { label: "start 负数", rangeOverrides: { start: -1 }, reason: /start\/end\/boxes 非法/ },
  { label: "end=0", rangeOverrides: { end: 0 }, reason: /start\/end\/boxes 非法/ },
  { label: "boxes=0", rangeOverrides: { boxes: 0 }, reason: /start\/end\/boxes 非法/ },
  { label: "start 非整数", rangeOverrides: { start: 1.5 }, reason: /start\/end\/boxes 非法/ },
  { label: "end 非整数", rangeOverrides: { end: 2.5 }, reason: /start\/end\/boxes 非法/ },
  { label: "boxes 非整数", rangeOverrides: { boxes: 1.5 }, reason: /start\/end\/boxes 非法/ },
  { label: "start 缺失", rangeOverrides: { start: undefined }, reason: /start\/end\/boxes 非法/ },
  { label: "start>end", rangeOverrides: { start: 3, end: 2, boxes: 1 }, reason: /start 大于 end/ },
  { label: "boxes 与 start/end 不一致", rangeOverrides: { start: 1, end: 2, boxes: 1 }, reason: /boxes 与 start\/end 不一致/ },
  {
    label: "end 超出行内箱数",
    rangeOverrides: { start: 1, end: 3, boxes: 3 },
    orderOverrides: { box_set: linkedPendingBoxSet([{ id: LINK_LINE_B, boxes: 2 }, { id: LINK_LINE_EXTRA, boxes: 3 }]) },
    reason: /超出所选订单行内箱数/,
  },
  { label: "box_version 不匹配", rangeOverrides: { box_version: 2 }, reason: /分箱版本与所选订单箱规不一致/ },
  { label: "line_id 不在 occupied_line_ids", rangeOverrides: { line_id: LINK_LINE_EXTRA }, reason: /不在当前所选订单占箱行内/ },
  {
    label: "line_id 不在 box_set.lines",
    rangeOverrides: { line_id: LINK_LINE_EXTRA },
    pendingOverrides: { occupied_line_ids: [LINK_LINE_B, LINK_LINE_EXTRA] },
    orderOverrides: { box_set: linkedPendingBoxSet([{ id: LINK_LINE_B, boxes: 3 }]) },
    reason: /不在所选订单箱规行内/,
  },
  { label: "line_id 非法 UUID", rangeOverrides: { line_id: "bad" }, reason: /line_id 缺失或非法/ },
];

test.each(rangeBoundaryVariants)("secondary range boundary/type invalid ($label): zero detail GET, restricted, zero actions", async ({ rangeOverrides, pendingOverrides, orderOverrides, reason }) => {
  const ticket = linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(rangeOverrides)]);
  const op = linkedOpWithTicket(ticket);
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow({}, pendingOverrides ?? {}, orderOverrides ?? {})], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(reason)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("dedup secondary box count over occupied_boxes is rejected with zero detail/actions", async () => {
  const ticket = linkedTicketWithRanges(LINK_TICKET, 1, [
    baseLinkedRange(),
    linkedBRange({ start: 1, end: 2, boxes: 2, units: 8 }),
  ]);
  const op = linkedOpWithTicket(ticket);
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/副单分箱箱数超过当前所选订单占箱数/)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("dedup secondary box count below occupied_boxes with valid non-overlapping ranges is allowed", async () => {
  const ticket = linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]);
  const op = linkedOpWithTicket(ticket);
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow({}, { occupied_boxes: 2, total_boxes: 3, available_boxes: 1 })], { pending: 1, submitting: 1 }),
    records: [op],
    details: { [LINK_OP]: { data: op, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
});

const FOREIGN_TICKET = "f0f0f0f0-f0f0-4f0f-8f0f-f0f0f0f0f0f0";
const REPLACED_TICKET = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
const singleListOp = (): CreationOperation => operation([
  linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
const twoTicketListOp = (): CreationOperation => operation([
  linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
  linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange()]),
], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
const detailMutationVariants: {
  label: string;
  forbidden?: string[];
  make: () => { listOp: CreationOperation; detailOp: CreationOperation };
}[] = [
  {
    label: "追加复制范围的 FOREIGN-DETAIL 异票",
    forbidden: ["FOREIGN-DETAIL", "SB-FOREIGN"],
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
        linkedTicketWithRanges(FOREIGN_TICKET, 2, [linkedBRange({ pk: "PK-FOREIGN" })], {
          inbound_order_id: "FOREIGN-DETAIL",
          shipments: [{ shipment_id: "SB-FOREIGN", label_state: "READY", fc: "FCF", prints: 0, platform_status: "DELIVERED" }],
        }),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情缺列表中的票",
    make: () => ({
      listOp: twoTicketListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情替换票 UUID",
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(REPLACED_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改票号",
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 9, [baseLinkedRange(), linkedBRange()]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改 range order_id",
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ order_id: LINK_MAIN })]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改 range line_id",
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ line_id: LINK_LINE_EXTRA })]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改 range start/end/boxes",
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ start: 1, end: 2, boxes: 2, units: 8 })]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改 range units_per_box",
    make: () => ({
      listOp: singleListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ units_per_box: 5 })]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改非关联票 range",
    make: () => ({
      listOp: twoTicketListOp(),
      detailOp: operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
        linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange({ start: 2, end: 2, boxes: 1 })]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }),
    }),
  },
  {
    label: "详情改 allocation boxes",
    make: () => {
      const ticket = linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]);
      const changed: TicketRead = { ...ticket, allocation: { ...ticket.allocation, boxes: ticket.allocation.boxes + 1 } };
      return { listOp: singleListOp(), detailOp: operation([changed], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }) };
    },
  },
  {
    label: "详情改 allocation units",
    make: () => {
      const ticket = linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]);
      const changed: TicketRead = { ...ticket, allocation: { ...ticket.allocation, units: ticket.allocation.units + 1 } };
      return { listOp: singleListOp(), detailOp: operation([changed], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" }) };
    },
  },
];

test.each(detailMutationVariants)("detail ticket/allocation mismatch ($label): detail rejected, no foreign ticket/ticket/retry text, zero actions", async ({ make, forbidden = [] }) => {
  const { listOp, detailOp } = make();
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp], actionCalls,
    details: { [LINK_OP]: { data: detailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const marker of forbidden) {
    expect(within(dialog).queryByText(marker)).not.toBeInTheDocument();
  }
  expect(within(dialog).queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(within(dialog).queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("detail foreign ticket rejection recovers after refresh returns list-consistent detail and actions work", async () => {
  const listOp = singleListOp();
  const validDetail = operation([
    linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
      shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
  const foreignDetail = operation([
    linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
    linkedTicketWithRanges(FOREIGN_TICKET, 2, [linkedBRange({ pk: "PK-FOREIGN" })], {
      inbound_order_id: "FOREIGN-DETAIL",
      shipments: [{ shipment_id: "SB-FOREIGN", label_state: "READY", fc: "FCF", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
  const details: Record<string, DetailSpec> = {
    [LINK_OP]: { data: foreignDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) },
  };
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp], actionCalls, details,
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(within(dialog).queryByText("FOREIGN-DETAIL")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("SB-FOREIGN")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "立即回查" })).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  details[LINK_OP] = { data: validDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) };
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  const reconcile = await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("FOREIGN-DETAIL")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
});

test("detail dynamic ticket fields may change when static identity/allocation matches list", async () => {
  const listOp = singleListOp();
  const detailOp = operation([
    linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
      state: "SUCCEEDED",
      delivery_state: "UNRESOLVED",
      retry_allowed: true,
      retry_block_code: null,
      error_code: "DYNAMIC_ERROR",
      error_message: "dynamic message",
      submissions: 2,
      polls: 1,
      max_polls: 10,
      next_poll_at: "2026-12-26T00:00:00Z",
      shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
    }),
  ], { id: LINK_OP, order_id: LINK_MAIN, state: "SUCCEEDED" });
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp],
    details: { [LINK_OP]: { data: detailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
});

const secondaryIdentitySyncVariants: { label: string; rangeOverrides: Record<string, unknown>; reason: RegExp }[] = [
  { label: "line_no=99", rangeOverrides: { line_no: 99 }, reason: /行号与所选订单箱规行不一致/ },
  { label: "line_no 改为同订单另一行号", rangeOverrides: { line_no: 2 }, reason: /行号与所选订单箱规行不一致/ },
  { label: "line_no 缺失", rangeOverrides: { line_no: undefined }, reason: /行号与所选订单箱规行不一致/ },
  { label: "line_no 非整数", rangeOverrides: { line_no: 1.5 }, reason: /行号与所选订单箱规行不一致/ },
  { label: "line_no 字符串 1", rangeOverrides: { line_no: "1" }, reason: /行号与所选订单箱规行不一致/ },
  { label: "line_no=0", rangeOverrides: { line_no: 0 }, reason: /行号与所选订单箱规行不一致/ },
  { label: "sku=WRONG-SKU", rangeOverrides: { sku: "WRONG-SKU" }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 使用 msku", rangeOverrides: { sku: "TEST-MSKU-B" }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 拼接", rangeOverrides: { sku: "TEST-B / TEST-A" }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 尾部带空白", rangeOverrides: { sku: "TEST-B " }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 首部带空白", rangeOverrides: { sku: " TEST-B" }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 大小写差异", rangeOverrides: { sku: "test-b" }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 缺失", rangeOverrides: { sku: undefined }, reason: /SKU 与所选订单不一致/ },
  { label: "sku 非字符串", rangeOverrides: { sku: 123 }, reason: /SKU 与所选订单不一致/ },
];

test.each(secondaryIdentitySyncVariants)("list+detail synchronized secondary range sku/line_no mismatch ($label): zero detail GET, restricted, zero actions", async ({ rangeOverrides, reason }) => {
  const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(rangeOverrides)]));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(reason)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

const pendingSkuVariants: { label: string; sku: unknown }[] = [
  { label: "pending sku 缺失", sku: undefined },
  { label: "pending sku 空串", sku: "" },
  { label: "pending sku 仅空白", sku: "   " },
  { label: "pending sku 非字符串", sku: 123 },
  { label: "pending sku null", sku: null },
];

test.each(pendingSkuVariants)("selected pending SKU invalid ($label): zero detail GET, restricted, zero actions", async ({ sku }) => {
  const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow({}, {}, { sku })], { pending: 1, submitting: 1 }),
    records: [op], actionCalls,
    details: { [LINK_OP]: { data: op, meta: metaWithCaps() } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/所选订单待创建行 SKU 缺失或非法/)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

const detailSecondaryIdentityVariants: { label: string; rangeOverrides: Record<string, unknown> }[] = [
  { label: "line_no=99", rangeOverrides: { line_no: 99 } },
  { label: "line_no 改为另一行号", rangeOverrides: { line_no: 2 } },
  { label: "line_no 缺失", rangeOverrides: { line_no: undefined } },
  { label: "sku=WRONG-SKU", rangeOverrides: { sku: "WRONG-SKU" } },
  { label: "sku 使用 msku", rangeOverrides: { sku: "TEST-MSKU-B" } },
  { label: "sku 拼接", rangeOverrides: { sku: "TEST-B / TEST-A" } },
  { label: "sku 尾部带空白", rangeOverrides: { sku: "TEST-B " } },
];

test.each(detailSecondaryIdentityVariants)("detail-only secondary range sku/line_no mismatch ($label): detail GET >=1 rejected, zero actions, no ticket/retry text", async ({ rangeOverrides }) => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const listOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
  const detailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(rangeOverrides)], { shipments }));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp], actionCalls,
    details: { [LINK_OP]: { data: detailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expect(within(dialog).queryByText(/未发送已证实，可重试/)).not.toBeInTheDocument();
  expect(within(dialog).queryByText(/可重试 \d+ 票/)).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("detail-only sku mismatch recovers after refresh returns valid detail and actions work", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const listOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
  const badDetail = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ sku: "WRONG-SKU" })], { shipments }));
  const validDetail = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], { shipments }));
  const details: Record<string, DetailSpec> = {
    [LINK_OP]: { data: badDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) },
  };
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp], actionCalls, details,
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  expectZeroActions(actionCalls);
  details[LINK_OP] = { data: validDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) };
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  const reconcile = await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
});

test("multi-SKU operation and multi-line box_set validate SKU and line_no by line_id mapping (not array position)", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const opList = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [
    baseLinkedRange(),
    linkedBRange({ line_no: 3 }),
  ]));
  const opDetail = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [
    baseLinkedRange(),
    linkedBRange({ line_no: 3 }),
  ], { shipments }));
  const pending = linkedPendingRow(
    {}, { occupied_boxes: 1, occupied_line_ids: [LINK_LINE_B] },
    { box_set: linkedPendingBoxSet([{ id: LINK_LINE_EXTRA, boxes: 3, line_no: 7 }, { id: LINK_LINE_B, boxes: 3, line_no: 3 }]) },
  );
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), pending], { pending: 1, submitting: 1 }),
    records: [opList],
    details: { [LINK_OP]: { data: opDetail, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
});

const listOnlyIdentityVariants: { label: string; rangeOverrides: Record<string, unknown>; reason: RegExp }[] = [
  { label: "仅列表 line_no=2", rangeOverrides: { line_no: 2 }, reason: /行号与所选订单箱规行不一致/ },
  { label: "仅列表 line_no=99", rangeOverrides: { line_no: 99 }, reason: /行号与所选订单箱规行不一致/ },
  { label: "仅列表 sku=WRONG-SKU", rangeOverrides: { sku: "WRONG-SKU" }, reason: /SKU 与所选订单不一致/ },
  { label: "仅列表 sku 使用 msku", rangeOverrides: { sku: "TEST-MSKU-B" }, reason: /SKU 与所选订单不一致/ },
  { label: "仅列表 sku 拼接", rangeOverrides: { sku: "TEST-B / TEST-A" }, reason: /SKU 与所选订单不一致/ },
];

test.each(listOnlyIdentityVariants)("list-only secondary range sku/line_no mismatch ($label) with valid detail: preflight rejects with zero detail GET and zero actions", async ({ rangeOverrides, reason }) => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const badListOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(rangeOverrides)]));
  const validDetailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], { shipments }));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [badListOp], actionCalls,
    details: { [LINK_OP]: { data: validDetailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("retry", "reconcile", "labels", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(reason)).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("list-only sku/line_no conflict recovers after list refresh returns valid list and valid detail", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const badListOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ sku: "WRONG-SKU" })]));
  const validDetailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], { shipments }));
  const ops = [badListOp];
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: ops, actionCalls,
    details: { [LINK_OP]: { data: validDetailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(detailRequests).toEqual([]);
  expectZeroActions(actionCalls);
  ops.splice(0, ops.length, validDetailOp);
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新记录" }));
  const reconcile = await waitButtonEnabled("立即回查");
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
  expect(detailRequests).toEqual([LINK_OP]);
  fireEvent.click(reconcile);
  await vi.waitFor(() => expect(actionCalls).toEqual([{ id: LINK_OP, action: "reconcile" }]));
});

test.each(["retry", "labels", "reconcile"])("single permission %s fault matrix: detail-only sku/line_no mismatch yields zero actions of all three kinds", async (permission) => {
  const ticketOverrides: Partial<TicketRead> = permission === "retry"
    ? { state: "FAILED", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }
    : permission === "labels"
      ? { shipments: [{ shipment_id: "SB-LINK", label_state: "FAILED", fc: "FCB", prints: 0, platform_status: null }] }
      : { delivery_state: "UNRESOLVED", retry_allowed: false };
  const badRange = permission === "labels" ? { sku: "WRONG-SKU" } : { line_no: 99 };
  const listOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], ticketOverrides));
  const detailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(badRange)], ticketOverrides));
  const actionCalls: { id: string; action: RecoverAction }[] = [];
  const { requests, detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp], actionCalls,
    details: { [LINK_OP]: { data: detailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null }, labels: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor(permission));
  const dialog = await openRecordsForPk("PK-B-LINK");
  expect(await within(dialog).findByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeInTheDocument();
  expect(await within(dialog).findByText(/关联票或分箱范围与当前关联不一致/)).toBeInTheDocument();
  expect(detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
  expect(within(dialog).queryByText("SB-LINK")).not.toBeInTheDocument();
  for (const name of ["重试", "立即回查", "补取箱唛"]) {
    expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
  }
  expectZeroActions(actionCalls);
  expectNoActionPosts(requests);
});

test("ticket order and ranges order differences between list and detail remain valid (normalized static comparison)", async () => {
  const shipments = [{ shipment_id: "SB-LINK", label_state: "READY" as const, fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
  const listOp = operation([
    linkedTicketWithRanges(LINK_TICKET, 1, [linkedBRange(), baseLinkedRange()]),
    linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange()]),
  ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
  const detailOp = operation([
    linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange()]),
    linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], { shipments }),
  ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
  const { detailRequests } = mockApi({
    meta: baseMeta(),
    rows: list([linkedShipmentRow(), linkedPendingRow()], { pending: 1, submitting: 1 }),
    records: [listOp],
    details: { [LINK_OP]: { data: detailOp, meta: metaWithCaps({ reconcile: { enabled: true, reason_code: null } }) } },
  });
  renderPage(permissionsFor("reconcile", "download", "print"));
  const dialog = await openRecordsForPk("PK-B-LINK");
  await waitButtonEnabled("立即回查");
  expect(detailRequests).toEqual([LINK_OP]);
  expect(await within(dialog).findByText("SB-LINK")).toBeInTheDocument();
  expect(within(dialog).queryByText("关联未确认 / 关联证据不足（已限制展示与操作）")).not.toBeInTheDocument();
});

test("clicking the overdue card asks only for overdue pending rows", async () => {
  mockApi({ meta: baseMeta(), rows: list() });
  renderPage([VIEW]);
  await screen.findByText("PK-TEST-0002");
  fireEvent.click(screen.getByText("超 3 天未建"));
  await vi.waitFor(() => {
    const last = String(vi.mocked(backendRequest).mock.calls.filter(([url]) => String(url).includes("/rows?")).at(-1)?.[0]);
    const q = new URLSearchParams(last.split("?")[1]);
    expect(q.get("only_overdue")).toBe("true");
    expect(q.getAll("statuses")).toEqual(["pending"]);
  });
});
