import { expect, test, type Locator, type Page } from "@playwright/test";

/** WM-SSH-02：待创建货件在 01 实际端点契约下的页面验收。
 * 能力仅在 GET /creation-defaults 与 GET /creation-operations/{id} 的 meta 中返回；
 * 列表 / rows / options / allocation-preview / actions / confirm 的 meta 不含 capabilities。
 * 全部 mock `/api/**`，只拦截 `/api/` 路径，不连真实后端、不联网、不建真实货件。 */

const VIEW = "page:pmc:wfs-pending-packing:view";
const ACT = (action: string) => `action:pmc:wfs-pending-packing:${action}`;
const ORDER_DEFAULT = "00000000-0000-4000-8000-000000000001";
const ORDER_OTHER = "00000000-0000-4000-8000-000000000009";
const OP_DEFAULT = "11111111-1111-4111-8111-111111111111";
const OP_2 = "22222222-2222-4222-8222-222222222222";
const OP_OTHER = "44444444-4444-4444-8444-444444444444";
const OP_VALID = "55555555-5555-4555-8555-555555555555";
const OP_BAD = "66666666-6666-4666-8666-666666666666";

type Caps = Record<"create" | "reconcile" | "labels", { enabled: boolean; reason_code: string | null }>;
const caps = (overrides: Partial<Caps> = {}): Caps => ({
  create: { enabled: true, reason_code: null },
  reconcile: { enabled: true, reason_code: null },
  labels: { enabled: true, reason_code: null },
  ...overrides,
});
const baseMeta = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  pending_from: "2026-11-01", can_view_store_settings: false, ...overrides,
});
const capsMeta = (overrides: Partial<Caps> = {}, base: Record<string, unknown> = {}): Record<string, unknown> =>
  baseMeta({ ...base, capabilities: caps(overrides) });

interface DetailSpec {
  meta?: Record<string, unknown> | null;
  data?: Record<string, unknown>;
  error?: { status: number; code: string };
}
interface DetailSequenceStep extends DetailSpec {
  gate?: Promise<void>;
}

interface ApiState {
  permissions?: string[];
  rows?: Record<string, unknown>[];
  rowsMeta?: Record<string, unknown>;
  rowsGate?: Promise<void>;
  rowsError?: { status: number; code: string };
  counts?: Record<string, number>;
  defaults?: Record<string, unknown>;
  defaultsMeta?: Record<string, unknown> | null;
  defaultsError?: { status: number; code: string };
  defaultsGate?: Promise<void>;
  inbound?: (ticket: number) => { status?: number; data?: unknown; code?: string };
  records?: Record<string, unknown>[];
  recordsListMeta?: Record<string, unknown>;
  recordsError?: { status: number; code: string };
  details?: Record<string, DetailSpec>;
  detailSequences?: Record<string, DetailSequenceStep[]>;
  preview?: Record<string, unknown>;
  action?: (id: string, action: string) => { status?: number; data?: unknown; code?: string };
  labelsError?: { status: number; code: string };
  labelRequests?: { path: string; method: string }[];
}

const pendingRow = (pk = "PK-TEST-0001"): Record<string, unknown> => ({
  key: `pending:${pk}`, kind: "pending", status: "pending", status_label: "待创建", detail: "可建 2 箱 / 10 件",
  sort_at: "2026-12-25T03:00:00Z", order_id: ORDER_DEFAULT, pk, store_id: "9900000001", store_name: "测试店 A",
  sku: "TEST-SKU", product_name: "测试商品", item_id: "123456", gtin: "00000000000001", business_test: false,
  ticket: null, shipment_id: null, fc: null, label_state: null, print_count: 0, printed_at: null, printed_by: null,
  pending: {
    order: {
      id: ORDER_DEFAULT, pk, version: 1, source_account_ref: "acct", store_id: "9900000001",
      box_set: { version: 1, completed_by: "7", completed_at: "2026-12-25T03:00:00Z" },
    },
    business_test: false, occupied_line_ids: [], available_line_ids: ["l1"], blocked_reasons: [],
    total_boxes: 2, occupied_boxes: 0, available_boxes: 2, available_units: 10, packed_days: 1, overdue: false,
    completed_by_name: "仓库测试",
  },
});

/** /rows 的 row.ticket 按 01 实际 board.py 不含 delivery_state / retry_allowed / retry_block_code / platform_status。 */
const ticketView = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  operation_id: OP_DEFAULT, order_id: ORDER_DEFAULT, ticket_id: "t1", number: 1, inbound_order_id: "PMC-A-20261225-001",
  state: "FAILED", status_label: "创建失败", pks: ["PK-TEST-0001"], skus: ["TEST-SKU"],
  store_id: "9900000001", store_name: "测试店 A", source_account_ref: "acct", boxes: 1, units: 10,
  error_code: "WFS_RESULT_TIMEOUT", error_message: "查询超时", expected_delivery_at: null,
  created_at: "2026-12-25T03:00:00Z", created_by: "7", created_by_name: "运营测试",
  ...overrides,
});

const shipmentRow = (ticket: Record<string, unknown>, overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...pendingRow(), pending: null, kind: "shipment", key: `ticket:${ticket.ticket_id}:${overrides.shipment_id ?? "x"}`,
  status: "failed", status_label: "创建失败", detail: "查询超时", order_id: ORDER_DEFAULT, pk: "PK-TEST-0001",
  business_test: false, ticket: ticketView(ticket), shipment_id: null, fc: null, label_state: null,
  ...overrides,
});

/** operations 列表 / 详情 / actions / confirm 的权威票：含 delivery_state / retry_allowed / retry_block_code 与 shipments[].platform_status。 */
const ticketRead = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  id: "t1", number: 1, inbound_order_id: "PMC-A-20261225-001", state: "SUCCEEDED",
  allocation: { number: 1, boxes: 1, units: 10, ranges: [] },
  shipments: [{ shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" }],
  error_code: null, error_message: null, submissions: 1, polls: null, max_polls: null, next_poll_at: null,
  delivery_state: "ACCEPTED", retry_allowed: false, retry_block_code: null, ...overrides,
});

const operation = (tickets: Record<string, unknown>[], overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  id: OP_DEFAULT, order_id: ORDER_DEFAULT, state: "SUCCEEDED", created_at: "2026-12-25T03:00:00Z",
  created_by: "7", created_by_name: "运营测试", tickets, ...overrides,
});

const identityOpA = (): Record<string, unknown> => operation([
  ticketRead({
    id: "tA1", number: 1, inbound_order_id: "PMC-A-0001", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [
      { shipment_id: "SA-READY", label_state: "READY", fc: "FCA", prints: 0, platform_status: "DELIVERED" },
      { shipment_id: "SA-FAIL", label_state: "FAILED", fc: "FCA2", prints: 0, platform_status: null },
    ],
  }),
  ticketRead({ id: "tA2", number: 2, inbound_order_id: "PMC-A-0002", delivery_state: "ACCEPTED", retry_allowed: false, shipments: [] }),
], { id: OP_DEFAULT, order_id: ORDER_DEFAULT, state: "PARTIAL" });
const identityOpB = (): Record<string, unknown> => operation([
  ticketRead({
    id: "tB1", number: 9, inbound_order_id: "PMC-B-9999", delivery_state: "UNRESOLVED", retry_allowed: true,
    shipments: [{ shipment_id: "SB-BAD", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_OTHER, order_id: ORDER_OTHER, state: "UNKNOWN" });
const omitKey = (value: Record<string, unknown>, key: string): Record<string, unknown> => {
  const copy = { ...value };
  delete copy[key];
  return copy;
};
const badIdentityDetail = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...identityOpB(), id: OP_DEFAULT, order_id: ORDER_DEFAULT, ...overrides,
});
const identityMismatchVariants = [
  { label: "id 返回另一操作", bad: badIdentityDetail({ id: OP_OTHER }) },
  { label: "id 缺失", bad: omitKey(badIdentityDetail(), "id") },
  { label: "id 畸形(数字)", bad: badIdentityDetail({ id: 12345 }) },
  { label: "id 空串", bad: badIdentityDetail({ id: "" }) },
  { label: "id 空白串", bad: badIdentityDetail({ id: "   " }) },
  { label: "id 非 UUID bad", bad: badIdentityDetail({ id: "bad" }) },
  { label: "id 畸形 UUID", bad: badIdentityDetail({ id: "11111111-1111-1111-1111-11111111111" }) },
  { label: "order_id 缺失", bad: omitKey(badIdentityDetail(), "order_id") },
  { label: "order_id=null", bad: badIdentityDetail({ order_id: null }) },
  { label: "order_id 非字符串(数字)", bad: badIdentityDetail({ order_id: 123 }) },
  { label: "order_id 非字符串(对象)", bad: badIdentityDetail({ order_id: { id: ORDER_DEFAULT } }) },
  { label: "order_id 空串", bad: badIdentityDetail({ order_id: "" }) },
  { label: "order_id 空白串", bad: badIdentityDetail({ order_id: "   " }) },
  { label: "order_id bad 字符串", bad: badIdentityDetail({ order_id: "bad" }) },
  { label: "order_id 非 UUID 字符串", bad: badIdentityDetail({ order_id: "o-other" }) },
  { label: "order_id 畸形 UUID", bad: badIdentityDetail({ order_id: "22222222-2222-4222-8222-22222222222" }) },
  { label: "order_id 不一致", bad: badIdentityDetail({ order_id: ORDER_OTHER }) },
];
const listBadOp = (): Record<string, unknown> => operation([
  ticketRead({
    id: "tBad", number: 7, inbound_order_id: "PMC-BAD-LIST", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "SBAD-LIST", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_BAD, order_id: ORDER_DEFAULT });
const listValidOp = (): Record<string, unknown> => operation([
  ticketRead({
    id: "tValid", number: 1, inbound_order_id: "PMC-VALID-0001", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "SV-READY", label_state: "READY", fc: "FCV", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_VALID, order_id: ORDER_DEFAULT, state: "PARTIAL" });
const listInvalidVariants: { label: string; bad: Record<string, unknown>; restricted?: boolean }[] = [
  { label: "order_id 缺失", bad: omitKey(listBadOp(), "order_id") },
  { label: "order_id=null", bad: { ...listBadOp(), order_id: null } },
  { label: "order_id 空串", bad: { ...listBadOp(), order_id: "" } },
  { label: "order_id 空白串", bad: { ...listBadOp(), order_id: "   " } },
  { label: "order_id bad 字符串", bad: { ...listBadOp(), order_id: "bad" } },
  { label: "order_id 非字符串(数字)", bad: { ...listBadOp(), order_id: 123 } },
  { label: "order_id 非字符串(对象)", bad: { ...listBadOp(), order_id: { id: ORDER_DEFAULT } } },
  { label: "order_id 非 UUID 字符串", bad: { ...listBadOp(), order_id: "o-other" } },
  { label: "order_id 畸形 UUID", bad: { ...listBadOp(), order_id: "22222222-2222-4222-8222-22222222222" } },
  { label: "order_id 不一致", bad: { ...listBadOp(), order_id: ORDER_OTHER }, restricted: true },
  { label: "op.id 缺失", bad: omitKey(listBadOp(), "id") },
  { label: "op.id 非字符串", bad: { ...listBadOp(), id: 123 } },
  { label: "op.id 空白串", bad: { ...listBadOp(), id: "   " } },
  { label: "op.id 非 UUID bad", bad: { ...listBadOp(), id: "bad" } },
  { label: "op.id 畸形 UUID", bad: { ...listBadOp(), id: "11111111-1111-1111-1111-11111111111" } },
];
const actionPostCounts = (requests: { method: string; path: string; body?: unknown }[]) => {
  const counts = { retry: 0, reconcile: 0, labels: 0 };
  for (const request of requests) {
    if (request.method === "POST" && request.path.endsWith("/actions")) {
      const action = (request.body as { action?: keyof typeof counts } | undefined)?.action;
      if (action && action in counts) counts[action] += 1;
    }
  }
  return counts;
};

const defaults = {
  source_account_ref: "acct", store_id: "9900000001", transport: "LTL", ship_date_offset: 15,
  pallet_boxes: 16, mixed_boxes: 0, carrier_opt: "own", its: false,
  return_address: { address_line1: "1 Main St", city: "LA", state_code: "CA", postal_code: "90001", country_code: "US" },
  level: "default", expected_delivery_date: "2026-12-30",
};

async function installApi(page: Page, state: ApiState) {
  const user = {
    id: 16, username: "wfs-creation-fixture", display_name: "WFS 验收", is_super_admin: true,
    role_keys: [], role_names: [], permissions: state.permissions ?? [VIEW],
  };
  const rows = state.rows ?? [pendingRow()];
  const counts = state.counts ?? { pending: rows.length, submitting: 0, failed: 0, created: 0, shipped: 0, overdue: 0 };
  const records = state.records ?? [];
  const requests: { path: string; url: string; method: string; body?: unknown }[] = [];
  const detailRequests: string[] = [];
  const detailCallCounts = new Map<string, number>();
  const labelRequests = state.labelRequests ?? [];

  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-wfs-creation"));
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    // Vite also serves /src/api/... modules; only mock the backend prefix.
    if (!path.startsWith("/api/")) return route.fallback();
    let body: unknown;
    if (method !== "GET" && method !== "HEAD") {
      try { body = request.postDataJSON(); } catch { body = undefined; }
    }
    requests.push({ path, url: request.url(), method, body });
    const json = async (data: unknown, status = 200, code = "FORBIDDEN", responseMeta: Record<string, unknown> = baseMeta()) => {
      await route.fulfill({
        status, contentType: "application/json",
        body: JSON.stringify({ success: status < 400, data: status < 400 ? data : null, error: status < 400 ? null : { code }, meta: responseMeta, request_id: "synthetic-wfs" }),
      });
    };

    if (path === "/api/auth/me") return json(user);
    if (path.endsWith("/label-batch")) return route.fulfill({ contentType: "application/octet-stream", body: "%PDF-test" });
    if (path.endsWith("/rebox")) return json({ version: 2 });
    if (path === "/api/pmc/wfs/pending-packing/rows") {
      if (url.searchParams.get("created_only")) {
        const items = rows.filter(r => !url.searchParams.has("dispatch_filter") || r.status === url.searchParams.get("dispatch_filter"));
        return json({ items, total: items.length, counts, created_counts: { all: 3, linked: 1, unlinked: 1, shipped: 1, attention: 1 }, destinations: ["LAX2T", "ONT8T", "DFW1T"] });
      }
      if (state.rowsGate) await state.rowsGate;
      if (state.rowsError) return json(null, state.rowsError.status, state.rowsError.code);
      return json({ items: rows, total: rows.length, counts }, 200, "FORBIDDEN", state.rowsMeta ?? baseMeta());
    }
    if (path === "/api/pmc/wfs/pending-packing/options") return json({ stores: [{ value: "9900000001", label: "测试店 A" }], overdue_days: 3 });
    if (path.endsWith("/shipping-addresses") && route.request().method() === "POST") {
      return json({ address_id: "a2", address: { ...defaults.return_address, address_line1: "20 Main St", address_line2: "Unit B" }, use_count: 0 });
    }
    if (path.endsWith("/shipping-addresses")) return json({ total: 1, items: [{ address_id: "a1", address: defaults.return_address, use_count: 3 }] });
    if (path === "/api/pmc/wfs/pending-packing/creation-defaults") {
      if (state.defaultsGate) await state.defaultsGate;
      if (state.defaultsError) return json(null, state.defaultsError.status, state.defaultsError.code);
      const meta = state.defaultsMeta === null ? baseMeta() : (state.defaultsMeta ?? capsMeta());
      return json(state.defaults ?? defaults, 200, "FORBIDDEN", meta);
    }
    if (path.endsWith("/inbound-preview")) {
      const reply = state.inbound?.((body as { ticket_number: number }).ticket_number);
      return json(reply?.data, reply?.status ?? 200, reply?.code);
    }
    if (path === "/api/pmc/wfs/pending-packing/allocation-preview") {
      return json(state.preview ?? {
        order_id: "o-PK-TEST-0001", order_version: 1, box_version: 1, available_boxes: 2, remaining_boxes: 0,
        tickets: [{ number: 1, boxes: 2, units: 10, ranges: [] }], preview_hash: "a".repeat(64),
      });
    }
    const actionMatch = /^\/api\/pmc\/wfs\/pending-packing\/creation-operations\/([^/]+)\/actions$/.exec(path);
    if (actionMatch) {
      const action = String((body as { action?: string } | undefined)?.action ?? "");
      const outcome = state.action?.(actionMatch[1], action) ?? { data: operation([ticketRead()]) };
      // actions 响应 meta 不含 capabilities。
      return json(outcome.data, outcome.status ?? 200, outcome.code ?? "FORBIDDEN", baseMeta());
    }
    const labelMatch = /^\/api\/pmc\/wfs\/pending-packing\/creation-operations\/([^/]+)\/labels\/([^/]+)(\/print)?$/.exec(path);
    if (labelMatch) {
      labelRequests.push({ path, method });
      if (state.labelsError) {
        const { status, code } = state.labelsError;
        return route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ success: false, data: null, error: { code }, meta: baseMeta(), request_id: "synthetic-wfs" }) });
      }
      return route.fulfill({
        status: 200, contentType: "application/octet-stream",
        headers: { "Content-Disposition": 'attachment; filename="wfs-label.pdf"', "Cache-Control": "no-store" },
        body: Buffer.from("%PDF-1.4 synthetic label"),
      });
    }
    const detailMatch = /^\/api\/pmc\/wfs\/pending-packing\/creation-operations\/([^/]+)$/.exec(path);
    if (detailMatch && method === "GET") {
      const id = detailMatch[1];
      detailRequests.push(id);
      const sequence = state.detailSequences?.[id];
      if (sequence && sequence.length > 0) {
        const index = detailCallCounts.get(id) ?? 0;
        detailCallCounts.set(id, index + 1);
        const step = sequence[Math.min(index, sequence.length - 1)];
        if (step.gate) await step.gate;
        if (step.error) return json(null, step.error.status, step.error.code);
        const data = step.data ?? records.find((op) => op.id === id) ?? operation([ticketRead()]);
        const meta = step.meta === null ? baseMeta() : (step.meta ?? capsMeta());
        return json(data, 200, "FORBIDDEN", meta);
      }
      const spec = state.details?.[id];
      if (spec?.error) return json(null, spec.error.status, spec.error.code);
      const listOp = records.find((op) => op.id === id);
      const data = spec?.data ?? listOp ?? operation([ticketRead()]);
      const meta = spec && "meta" in spec
        ? (spec.meta === null ? baseMeta() : (spec.meta ?? capsMeta()))
        : capsMeta();
      return json(data, 200, "FORBIDDEN", meta);
    }
    if (path === "/api/pmc/wfs/pending-packing/creation-operations" && method === "POST") {
      return json(operation([ticketRead({ state: "QUEUED", delivery_state: "NOT_SENT_PROVEN", retry_allowed: false })]));
    }
    if (path === "/api/pmc/wfs/pending-packing/creation-operations") {
      // 列表响应 meta 不含 capabilities；tickets 含权威字段。
      if (state.recordsError) return json(null, state.recordsError.status, state.recordsError.code);
      return json({ items: records, total: records.length }, 200, "FORBIDDEN", state.recordsListMeta ?? baseMeta());
    }
    return json({ items: [], total: 0 });
  });
  return { requests, detailRequests };
}

test("分仓仅有回执时说明缺少方案且不提交货件", async ({ page }) => {
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("create")],
    inbound: () => ({ status: 502, code: "WFS_PREVIEW_RECEIPT_ONLY" }),
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await dialog.getByRole("button", { name: "预览分仓" }).click();
  await expect(page.getByText(/网关只返回了回执，未收到分仓方案/)).toBeVisible();
  expect(requests.filter(r => r.path.endsWith("/inbound-preview"))).toHaveLength(1);
  expect(requests.some(r => r.method === "POST" && r.path.endsWith("/creation-operations"))).toBe(false);
});

async function openCreateDialog(page: Page, pk = "PK-TEST-0001") {
  await page.getByRole("checkbox", { name: `选择${pk}` }).click();
  await page.getByRole("button", { name: "创建 WFS 货件" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(`创建 WFS 货件 · ${pk}`)).toBeVisible();
  return dialog;
}

test("仅预览：rows/options 无 capabilities 也能勾选并打开弹窗，确认创建被禁用且原因常显", async ({ page }) => {
  await installApi(page, {
    permissions: [VIEW, ACT("preview")],
    defaultsMeta: capsMeta({ create: { enabled: false, reason_code: "FORBIDDEN" } }),
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByRole("button", { name: "创建 WFS 货件" })).toBeDisabled();
  await page.getByRole("checkbox", { name: "选择PK-TEST-0001" }).click();
  await expect(page.getByText("仅可预览：提交货件需要创建权限")).toBeVisible();
  await expect(page.getByRole("button", { name: "创建 WFS 货件" })).toBeEnabled();
  await page.getByRole("button", { name: "创建 WFS 货件" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("创建 WFS 货件 · PK-TEST-0001")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByText("仅可预览，提交货件需要创建权限")).toBeVisible();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
});

test("装箱修正仅提交仓库原单并保持数量和精度", async ({ page }) => {
  const row = pendingRow();
  const pending = row.pending as { order: Record<string, unknown> };
  pending.order.box_set = { version: 3, lines: [{ id: "l1", line_no: 1, packaging_mode: "original",
    boxes: 2, units_per_box: 5, length_cm: "20.1234", width_cm: 30, height_cm: 50, gross_weight_kg: "2.3456" }] };
  const { requests } = await installApi(page, { rows: [row], permissions: [VIEW, "action:pmc:domestic-warehouse-board:packing-rebox"] });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: /修\s*改/ }).click();
  await page.getByLabel("单箱毛重 (kg)").fill("2.4567");
  await page.getByText("保存并同步").click();
  await expect(page.getByText("已同步修正仓库打包单")).toBeVisible();
  expect(requests.filter((r) => r.method === "POST" && r.path.endsWith("/rebox"))).toMatchObject([{
    path: "/api/pmc/domestic/packing-warehouse/orders/" + ORDER_DEFAULT + "/rebox",
    body: { expected_version: 1, expected_box_version: 3, lines: [{ boxes: 2, units_per_box: 5, length_cm: 20.1234, gross_weight_kg: 2.4567 }] },
  }]);
});

test("逐单拆箱限制与装箱汇总", async ({ page }) => {
  const row = pendingRow();
  const pending = row.pending as { order: Record<string, unknown>; available_by_line?: Record<string, number> };
  pending.available_by_line = { l1: 2 };
  pending.order.box_set = { version: 1, lines: [{ id: "l1", line_no: 1, boxes: 2, units_per_box: 5, length_cm: 20, width_cm: 30, height_cm: 50, gross_weight_kg: "2.3456" }] };
  await installApi(page, { rows: [row], permissions: [VIEW, ACT("create"), ACT("preview")] });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: /拆\s*箱/ }).click();
  const input = page.getByLabel("本次发货箱数");
  await input.fill("2");
  await expect(page.getByRole("button", { name: "确认拆箱" })).toBeDisabled();
  await input.fill("1");
  await expect(page.getByText("本次 1 箱 / 5 件", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "确认拆箱" }).click();
  await openCreateDialog(page);
  await expect(page.getByText("毛重 2.35 kg", { exact: true })).toBeVisible();
  await expect(page.getByText("体积 0.03 m³")).toBeVisible();
});

test("真实端点形状：rows/options 无 capabilities 时可打开创建弹窗，defaults 能力启用后自动核对后即可确认", async ({ page }) => {
  await installApi(page, { permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")] });
  await page.goto("/#/pmc/wfs/pending-packing");
  await openCreateDialog(page);
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/已按系统默认值带出/)).toBeVisible();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
  await dialog.getByRole("button", { name: /取\s*消/ }).click();
  await expect(dialog).toHaveCount(0);
});

test("defaults create 能力关闭：弹窗禁确认并显示原因，核对分箱仍可用", async ({ page }) => {
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")],
    defaultsMeta: capsMeta({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }),
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText("当前已暂停创建货件/写入")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect.poll(() => requests.some((r) => r.path === "/api/pmc/wfs/pending-packing/allocation-preview" && r.method === "POST")).toBe(true);
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
});

test("defaults 缺 capabilities：确认创建 fail-closed 禁确认并显示原因，核对分箱仍可用", async ({ page }) => {
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")],
    defaultsMeta: null,
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText("后端未提供安全能力信息，请更新后端或联系管理员")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
});

test("defaults 请求失败：确认创建 fail-closed 禁确认并显示加载/错误", async ({ page }) => {
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")],
    defaultsError: { status: 503, code: "WFS_GATEWAY_UNAVAILABLE" },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText("创建默认值加载失败，暂不能确认创建")).toBeVisible();
  await expect(dialog.getByText(/Walmart 公共网关暂不可用/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
});

test("defaults 挂起时确认创建禁用并提示读取中，核对分箱仍可用；返回后才允许继续", async ({ page }) => {
  let releaseDefaults!: () => void;
  const defaultsGate = new Promise<void>((resolve) => { releaseDefaults = resolve; });
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")],
    defaultsGate,
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText("正在读取创建默认值与能力，暂不能确认创建")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  releaseDefaults();
  await expect(dialog.getByText(/已按系统默认值带出/)).toBeVisible();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
});

test("defaults 响应身份与当前行不匹配：确认创建禁确认且不提交创建", async ({ page }) => {
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")],
    defaults: { ...defaults, store_id: "9900000002" },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText("创建默认值与当前店铺或来源账号不一致，暂不能确认创建")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  expect(requests.some((r) => r.method === "POST" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
});

test("核对分箱：箱规与毛重固定两位小数显示，缺失/非法值使用安全占位", async ({ page }) => {
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")],
    preview: {
      order_id: "o-PK-TEST-0001", order_version: 1, box_version: 1, available_boxes: 2, remaining_boxes: 0,
      tickets: [{
        number: 1, boxes: 2, units: 10,
        ranges: [
          { order_id: "o-PK-TEST-0001", pk: "PK-TEST-0001", sku: "TEST-SKU", box_version: 1, line_id: "l1", line_no: 1, start: 1, end: 1, boxes: 1, units_per_box: 5, units: 5, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3" },
          { order_id: "o-PK-TEST-0001", pk: "PK-TEST-0001", sku: "TEST-SKU", box_version: 1, line_id: "l1", line_no: 1, start: 2, end: 2, boxes: 1, units_per_box: 5, units: 5, length_cm: "58.5", width_cm: "40.25", height_cm: "45.126", gross_weight_kg: "3.456" },
          { order_id: "o-PK-TEST-0001", pk: "PK-TEST-0001", sku: "TEST-SKU", box_version: 1, line_id: "l2", line_no: 2, start: 1, end: 1, boxes: 1, units_per_box: 5, units: 5, length_cm: "", width_cm: "40", height_cm: "45", gross_weight_kg: "2.5" },
          { order_id: "o-PK-TEST-0001", pk: "PK-TEST-0001", sku: "TEST-SKU", box_version: 1, line_id: "l3", line_no: 3, start: 1, end: 1, boxes: 1, units_per_box: 5, units: 5, length_cm: "NaN", width_cm: "40", height_cm: "45", gross_weight_kg: "abc" },
        ],
      }],
      preview_hash: "a".repeat(64),
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText(/已按系统默认值带出/)).toBeVisible();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect(dialog.getByText(/；58\.00×40\.00×45\.00 cm \/ 3\.00 kg/)).toBeVisible();
  await expect(dialog.getByText(/；58\.50×40\.25×45\.13 cm \/ 3\.46 kg/)).toBeVisible();
  await expect(dialog.getByText(/；— \/ 2\.50 kg/)).toBeVisible();
  await expect(dialog.getByText(/；— \/ —/)).toBeVisible();
  await expect(dialog.getByText(/NaN|undefined|Infinity/)).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
});

test("停创建：defaults 禁确认但不挡创建记录详情里的立即回查", async ({ page }) => {
  const op = operation([ticketRead({ delivery_state: "UNRESOLVED", retry_allowed: false })], { state: "UNKNOWN" });
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch"), ACT("reconcile")],
    defaultsMeta: capsMeta({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }),
    records: [op],
    details: { [OP_DEFAULT]: { data: op, meta: capsMeta({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" }, reconcile: { enabled: true, reason_code: null } }) } },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const createDialog = await openCreateDialog(page);
  await expect(createDialog.getByText("当前已暂停创建货件/写入")).toBeVisible();
  await expect(createDialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await createDialog.getByRole("button", { name: /取\s*消/ }).click();
  await page.getByRole("button", { name: "创建记录" }).first().click();
  const dialog = page.getByRole("dialog");
  const reconcile = dialog.getByRole("button", { name: "立即回查" });
  await expect(reconcile).toBeEnabled();
  const request = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${OP_DEFAULT}/actions`) && r.method() === "POST");
  await reconcile.click();
  expect((await request).postDataJSON()).toEqual({ action: "reconcile" });
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(true);
});

test("仅 view+reconcile、停发 create、UNRESOLVED 票：详情 reconcile 放行仍可立即回查", async ({ page }) => {
  const op = operation([ticketRead({ delivery_state: "UNRESOLVED", retry_allowed: false })], { state: "UNKNOWN" });
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("reconcile")],
    rows: [shipmentRow(ticketView())],
    counts: { pending: 0, failed: 1, submitting: 0, created: 0, shipped: 0, overdue: 0 },
    records: [op],
    details: { [OP_DEFAULT]: { data: op, meta: capsMeta({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" }, reconcile: { enabled: true, reason_code: null } }) } },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByRole("button", { name: "创建 WFS 货件" })).toHaveCount(0);
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  const reconcile = dialog.getByRole("button", { name: "立即回查" });
  await expect(reconcile).toBeEnabled();
  const request = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${OP_DEFAULT}/actions`) && r.method() === "POST");
  await reconcile.click();
  expect((await request).postDataJSON()).toEqual({ action: "reconcile" });
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(true);
});

test("旧后端缺 capabilities：弹窗与记录 fail-closed，已存 READY 箱唛仍按 download/print 权限可用", async ({ page }) => {
  const readyRowTicket = ticketView({ ticket_id: "t3", state: "SUCCEEDED", status_label: "已创建待发货确认" });
  const detailOp = operation([ticketRead({
    shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: "DELIVERED" },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ],
  })]);
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch"), ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
    defaultsMeta: null, recordsListMeta: baseMeta(), records: [detailOp],
    details: { [OP_DEFAULT]: { data: detailOp, meta: null } },
    rows: [
      pendingRow(),
      shipmentRow(readyRowTicket, { key: "ship-1", status: "created", status_label: "已创建待发货确认", shipment_id: "S1", label_state: "READY" }),
    ],
    counts: { pending: 1, created: 1, failed: 0, submitting: 0, shipped: 0, overdue: 0 },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByText(/平台状态：—/).first()).toBeVisible();
  const createDialog = await openCreateDialog(page);
  await expect(createDialog.getByText("后端未提供安全能力信息，请更新后端或联系管理员")).toBeVisible();
  await expect(createDialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await createDialog.getByRole("button", { name: /取\s*消/ }).click();
  await page.getByRole("button", { name: "创建记录" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("后端未提供安全能力信息，请更新后端或联系管理员").first()).toBeVisible();
  await expect(dialog.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  await expect(dialog.getByRole("button", { name: "打印箱唛" })).toBeEnabled();
  const printRequest = page.waitForRequest((r) => r.url().endsWith("/labels/S1/print") && r.method() === "POST");
  await dialog.getByRole("button", { name: "打印箱唛" }).click();
  await printRequest;
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(false);
});

test("创建记录逐操作请求详情并按各自详情 capabilities 判定", async ({ page }) => {
  const op1 = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "UNRESOLVED", retry_allowed: false, shipments: [
      { shipment_id: "S1", label_state: "FAILED", fc: "FC-1", prints: 0, platform_status: null },
    ] }),
  ], { id: OP_DEFAULT });
  const op2 = operation([
    ticketRead({ id: "t2", number: 1, delivery_state: "UNRESOLVED", retry_allowed: false, shipments: [
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ] }),
  ], { id: OP_2 });
  const { requests, detailRequests } = await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
    rows: [pendingRow()],
    counts: { pending: 1, failed: 0, submitting: 0, created: 0, shipped: 0, overdue: 0 },
    records: [op1, op2],
    details: {
      [OP_DEFAULT]: { data: op1, meta: capsMeta({ reconcile: { enabled: true, reason_code: null }, labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) },
      [OP_2]: { data: op2, meta: capsMeta({ reconcile: { enabled: false, reason_code: "WFS_READBACK_UNAVAILABLE" }, labels: { enabled: true, reason_code: null } }) },
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect.poll(() => detailRequests.filter((id) => id === OP_DEFAULT || id === OP_2).length).toBe(2);
  await expect(dialog.getByText("当前已暂停创建货件/写入")).toBeVisible();
  await expect(dialog.getByText("货件回查任务尚未就绪/回查不可用")).toBeVisible();
  const reconciles = dialog.getByRole("button", { name: "立即回查" });
  await expect(reconciles.nth(0)).toBeEnabled();
  await expect(reconciles.nth(1)).toBeDisabled();
  const labels = dialog.getByRole("button", { name: "补取箱唛" });
  await expect(labels.nth(0)).toBeDisabled();
  await expect(labels.nth(1)).toBeEnabled();
  expect(requests.some((r) => r.method === "GET" && r.path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_DEFAULT}`)).toBe(true);
  expect(requests.some((r) => r.method === "GET" && r.path === `/api/pmc/wfs/pending-packing/creation-operations/${OP_2}`)).toBe(true);
});

test("详情缺 capabilities 或详情失败：该操作写入口禁用，READY PDF 下载/打印仍可用", async ({ page }) => {
  const readyAndFailed = [
    { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
    { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: "CANCELLED" },
  ];
  const op1 = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
    ticketRead({ id: "t2", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: readyAndFailed }),
  ], { id: OP_DEFAULT, state: "PARTIAL" });
  const op2 = operation([
    ticketRead({ id: "t3", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
    ticketRead({ id: "t4", number: 2, delivery_state: "ACCEPTED", retry_allowed: false, shipments: readyAndFailed }),
  ], { id: OP_2, state: "PARTIAL" });
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
    rows: [pendingRow()],
    counts: { pending: 1, failed: 0, submitting: 0, created: 0, shipped: 0, overdue: 0 },
    records: [op1, op2],
    details: {
      [OP_DEFAULT]: { data: op1, meta: null },
      [OP_2]: { error: { status: 503, code: "WFS_GATEWAY_UNAVAILABLE" } },
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("后端未提供安全能力信息，请更新后端或联系管理员")).toBeVisible();
  await expect(dialog.getByText(/操作详情加载失败，暂不能重试、回查或补取箱唛/)).toBeVisible();
  const retries = dialog.getByRole("button", { name: "重试" });
  await expect(retries.nth(0)).toBeDisabled();
  await expect(retries.nth(1)).toBeDisabled();
  const reconciles = dialog.getByRole("button", { name: "立即回查" });
  await expect(reconciles.nth(0)).toBeDisabled();
  await expect(reconciles.nth(1)).toBeDisabled();
  const labels = dialog.getByRole("button", { name: "补取箱唛" });
  await expect(labels.nth(0)).toBeDisabled();
  await expect(labels.nth(1)).toBeDisabled();
  const downloads = dialog.getByRole("button", { name: "下载箱唛" });
  const prints = dialog.getByRole("button", { name: "打印箱唛" });
  await expect(downloads.nth(0)).toBeEnabled();
  await expect(downloads.nth(1)).toBeEnabled();
  await expect(prints.nth(0)).toBeEnabled();
  await expect(prints.nth(1)).toBeEnabled();
});

test("主表 rows 无新字段只引导查记录、不推断不显示重试；创建记录展示部分成功与可重试票数", async ({ page }) => {
  const { requests, detailRequests } = await installApi(page, {
    permissions: [VIEW, ACT("retry"), ACT("reconcile")],
    rows: [
      shipmentRow(ticketView({ ticket_id: "t1" })),
      shipmentRow(ticketView({ ticket_id: "t2", state: "RUNNING", status_label: "提交中" }), { pk: "PK-TEST-0002", key: "row-2", status: "submitting", status_label: "提交中" }),
      shipmentRow(ticketView({ ticket_id: "t3", state: "SUCCEEDED", status_label: "已创建待发货确认" }), { pk: "PK-TEST-0003", key: "row-3", status: "created", status_label: "已创建待发货确认", shipment_id: "S3", label_state: "READY" }),
    ],
    counts: { pending: 0, failed: 1, submitting: 1, created: 1, shipped: 0, overdue: 0 },
    records: [operation([
      ticketRead({ id: "t1", number: 1, delivery_state: "ACCEPTED", retry_allowed: false }),
      ticketRead({ id: "t2", number: 2, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true }),
      ticketRead({ id: "t3", number: 3, state: "FAILED", delivery_state: "REJECTED", retry_allowed: true, retry_block_code: "WFS_RETRY_UNSAFE", shipments: [] }),
    ], { state: "PARTIAL" })],
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByText("投递状态未提供，请查看创建记录或人工核实").first()).toBeVisible();
  await expect(page.getByText(/平台状态：—/).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "重试" })).toHaveCount(0);
  await expect(page.getByText("未发送（已证实）")).toHaveCount(0);

  await page.getByRole("button", { name: "创建记录" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("部分成功")).toBeVisible();
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  await expect(dialog.getByText("Walmart 已接收，禁止重建")).toBeVisible();
  await expect(dialog.getByText("已明确拒绝，禁止重试；暂未确认原请求是否已发送，请先核实，禁止直接重试")).toBeVisible();
  const retry = dialog.getByRole("button", { name: "重试" });
  await expect(retry).toBeEnabled();
  const listGetsBefore = requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations").length;
  const detailGetsBefore = detailRequests.filter((id) => id === OP_DEFAULT).length;
  const request = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${OP_DEFAULT}/actions`) && r.method() === "POST");
  await retry.click();
  expect((await request).postDataJSON()).toEqual({ action: "retry" });
  await expect.poll(() => requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations").length).toBeGreaterThan(listGetsBefore);
  await expect.poll(() => detailRequests.filter((id) => id === OP_DEFAULT).length).toBeGreaterThan(detailGetsBefore);
});

test("REJECTED 即使 retry_allowed=true 也不显示重试入口", async ({ page }) => {
  const op = operation([ticketRead({
    state: "FAILED", delivery_state: "REJECTED", retry_allowed: true, retry_block_code: "WFS_RETRY_UNSAFE",
  })]);
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("retry"), ACT("reconcile"), ACT("labels")],
    rows: [shipmentRow(ticketView())],
    counts: { pending: 0, failed: 1, submitting: 0, created: 0, shipped: 0, overdue: 0 },
    records: [op],
    details: { [OP_DEFAULT]: { data: op, meta: capsMeta() } },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("已明确拒绝，禁止重试；暂未确认原请求是否已发送，请先核实，禁止直接重试")).toBeVisible();
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
});

test("同批未决禁重试；全停写禁补唛；回查与已存 READY PDF 下载打印仍按权限可用", async ({ page }) => {
  const labelRequests: { path: string; method: string }[] = [];
  const op = operation([
    ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }),
    ticketRead({ id: "t2", number: 2, delivery_state: "UNRESOLVED", retry_allowed: true, shipments: [] }),
    ticketRead({ id: "t3", number: 3, delivery_state: "ACCEPTED", retry_allowed: false, shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ] }),
  ], { state: "PARTIAL" });
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
    rows: [pendingRow()],
    labelRequests,
    records: [op],
    details: { [OP_DEFAULT]: { data: op, meta: capsMeta({ create: { enabled: false, reason_code: "WFS_WRITE_PAUSED" }, labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) } },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("同批还有未决票，保持占箱；请先回查或人工核实，暂不能重试")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
  await expect(dialog.getByText("当前已暂停创建货件/写入")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  await expect(dialog.getByText("平台状态：—").first()).toBeVisible();
  const reconcile = dialog.getByRole("button", { name: "立即回查" });
  await expect(reconcile).toBeEnabled();
  const reconcileRequest = page.waitForRequest((r) => r.url().endsWith("/actions") && r.method() === "POST");
  await reconcile.click();
  expect((await reconcileRequest).postDataJSON()).toEqual({ action: "reconcile" });

  const download = dialog.getByRole("button", { name: "下载箱唛" });
  const print = dialog.getByRole("button", { name: "打印箱唛" });
  await expect(download).toBeEnabled();
  await expect(print).toBeEnabled();
  const downloadRequest = page.waitForRequest((r) => r.url().endsWith("/labels/S1") && r.method() === "GET");
  await download.click();
  await downloadRequest;
  const printRequest = page.waitForRequest((r) => r.url().endsWith("/labels/S1/print") && r.method() === "POST");
  await print.click();
  await printRequest;
  expect(labelRequests).toEqual(expect.arrayContaining([
    { path: `/api/pmc/wfs/pending-packing/creation-operations/${OP_DEFAULT}/labels/S1`, method: "GET" },
    { path: `/api/pmc/wfs/pending-packing/creation-operations/${OP_DEFAULT}/labels/S1/print`, method: "POST" },
  ]));
});

test("缺权威明细只引导：详情 tickets 缺字段时不开放重试/回查/补唛写入口，READY PDF 下载仍可用", async ({ page }) => {
  const listOp = operation([ticketRead({ delivery_state: "ACCEPTED", retry_allowed: false })]);
  const detailOp = operation([ticketRead({
    delivery_state: undefined, retry_allowed: undefined,
    shipments: [
      { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
      { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
    ],
  })]);
  await installApi(page, {
    permissions: [VIEW, ACT("create"), ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download")],
    rows: [shipmentRow(ticketView())],
    counts: { pending: 0, failed: 1, submitting: 0, created: 0, shipped: 0, overdue: 0 },
    records: [listOp],
    details: { [OP_DEFAULT]: { data: detailOp, meta: capsMeta() } },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByText("投递状态未提供，请查看创建记录或人工核实")).toBeVisible();
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("后端未返回投递状态或重试许可（delivery_state / retry_allowed），请更新后端或人工核实")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "下载箱唛" })).toBeEnabled();
});

test("错误码按动作提示：重试禁止直接重试；打印无权限不误报成创建权限", async ({ page }) => {
  const op = operation([ticketRead({ delivery_state: "NOT_SENT_PROVEN", retry_allowed: true })]);
  await installApi(page, {
    permissions: [VIEW, ACT("retry"), ACT("print")],
    rows: [pendingRow()],
    records: [op],
    details: { [OP_DEFAULT]: { data: op, meta: capsMeta() } },
    action: (_id, action) => action === "retry"
      ? { status: 409, code: "WFS_RETRY_UNSAFE" }
      : { data: operation([ticketRead()]) },
    labelsError: { status: 403, code: "FORBIDDEN" },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "重试" }).click();
  await expect(dialog.getByText("暂未确认原请求是否已发送，请先核实，禁止直接重试")).toBeVisible();
  await dialog.getByRole("button", { name: "打印箱唛" }).click();
  await expect(dialog.getByText("没有打印箱唛的权限，或这个货件不在你的数据范围内")).toBeVisible();
  await expect(dialog.getByText(/没有「创建 WFS 货件」权限/)).toHaveCount(0);
});

test("刷新记录：列表先回而详情重取挂起时重试禁用，只有当前详情成功才按新结果判定", async ({ page }) => {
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
  let releaseSecond!: () => void;
  const secondGate = new Promise<void>((resolve) => { releaseSecond = resolve; });
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download")],
    rows: [pendingRow()],
    records: [allowOp],
    detailSequences: {
      [OP_DEFAULT]: [
        { data: allowOp, meta: capsMeta() },
        { data: allowOp, meta: capsMeta(), gate: secondGate },
        { data: blockedOp, meta: capsMeta({ labels: { enabled: false, reason_code: "WFS_WRITE_PAUSED" } }) },
      ],
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  const retry = dialog.getByRole("button", { name: "重试" });
  await expect(retry).toBeEnabled();
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect(dialog.getByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeVisible();
  await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
  await expect(retry).toBeDisabled();
  await retry.dispatchEvent("click");
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(false);
  releaseSecond();
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect(dialog.getByText(/暂未确认原请求是否已发送，请先核实，禁止直接重试/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  await expect(dialog.getByText("当前已暂停创建货件/写入")).toBeVisible();
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(false);
});

test("连续刷新乱序：旧详情晚到不得在当前详情未确认时重新启用写入口", async ({ page }) => {
  const allowOp = operation([ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: true })]);
  const disallowOp = operation([ticketRead({ id: "t1", number: 1, delivery_state: "NOT_SENT_PROVEN", retry_allowed: false, retry_block_code: "WFS_RETRY_UNSAFE" })]);
  let releaseSecond!: () => void;
  let releaseThird!: () => void;
  const secondGate = new Promise<void>((resolve) => { releaseSecond = resolve; });
  const thirdGate = new Promise<void>((resolve) => { releaseThird = resolve; });
  const { requests, detailRequests } = await installApi(page, {
    permissions: [VIEW, ACT("retry")],
    rows: [pendingRow()],
    records: [allowOp],
    detailSequences: {
      [OP_DEFAULT]: [
        { data: allowOp, meta: capsMeta() },
        { data: allowOp, meta: capsMeta(), gate: secondGate },
        { data: disallowOp, meta: capsMeta(), gate: thirdGate },
      ],
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect(dialog.getByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeVisible();
  await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect.poll(() => detailRequests.filter((id) => id === OP_DEFAULT).length).toBeGreaterThanOrEqual(3);
  await expect(dialog.getByRole("button", { name: "重试" })).toBeDisabled();
  await dialog.getByRole("button", { name: "重试" }).dispatchEvent("click");
  releaseSecond();
  await expect(dialog.getByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toBeDisabled();
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  releaseThird();
  await expect(dialog.getByText(/暂不可重试：暂未确认原请求是否已发送，请先核实，禁止直接重试/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(false);
});

test("详情刷新失败（503）即使有旧缓存也禁写并显示失败原因，READY PDF 下载/打印仍按权限可用", async ({ page }) => {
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
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
    rows: [pendingRow()],
    records: [initialOp],
    detailSequences: {
      [OP_DEFAULT]: [
        { data: initialOp, meta: capsMeta() },
        { error: { status: 503, code: "WFS_GATEWAY_UNAVAILABLE" } },
      ],
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect(dialog.getByText(/操作详情加载失败，暂不能重试、回查或补取箱唛/)).toBeVisible();
  await expect(dialog.getByText(/Walmart 公共网关暂不可用/)).toBeVisible();
  await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "重试" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "立即回查" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "补取箱唛" })).toBeDisabled();
  for (const name of ["重试", "立即回查", "补取箱唛"]) {
    await dialog.getByRole("button", { name }).dispatchEvent("click");
  }
  await expect(dialog.getByRole("button", { name: "下载箱唛" })).toBeEnabled();
  await expect(dialog.getByRole("button", { name: "打印箱唛" })).toBeEnabled();
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(false);
});

test("刷新挂起后返回身份错配：无残留重试提示且零动作请求，合法详情恢复", async ({ page }) => {
  const opA = identityOpA();
  const bad = identityOpB();
  let releaseSecond!: () => void;
  const secondGate = new Promise<void>((resolve) => { releaseSecond = resolve; });
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
    rows: [pendingRow()],
    records: [opA],
    detailSequences: {
      [OP_DEFAULT]: [
        { data: opA, meta: capsMeta() },
        { data: bad, meta: capsMeta(), gate: secondGate },
        { data: opA, meta: capsMeta() },
      ],
    },
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  await expect(dialog.getByText(/未发送已证实，可重试/)).toBeVisible();
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect(dialog.getByText("正在重新获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeVisible();
  await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  const pendingRetry = dialog.getByRole("button", { name: "重试" });
  await expect(pendingRetry).toBeDisabled();
  await pendingRetry.dispatchEvent("click");
  releaseSecond();
  await expect(dialog.getByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).toBeVisible();
  await expect(dialog.getByText("PMC-B-9999")).toHaveCount(0);
  await expect(dialog.getByText("SB-BAD")).toHaveCount(0);
  await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
  await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
  for (const name of ["重试", "立即回查", "补取箱唛"]) {
    const button = dialog.getByRole("button", { name });
    await expect(button).toBeDisabled();
    await button.dispatchEvent("click");
  }
  await expect.poll(() => requests.filter((r) => r.method === "POST" && r.path.endsWith("/actions")).length).toBe(0);
  await page.getByRole("button", { name: "刷新记录" }).click();
  await expect(dialog.getByText("可重试 1 票")).toBeVisible();
  await expect(dialog.getByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
  expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/actions"))).toBe(false);
});

const ORDER_A = "20ad9f4b-a4ad-4383-b03d-76253bc5ca5a";
const ORDER_B = "e4e1d2a8-3b6f-4a8e-9f1d-7c2b5a6d8e90";
const OP_A_ID = "c7d2a1f3-5e4b-4a9c-8f2d-1b3c5e7a9f01";
const OP_B_ID = "1b5028df-a1fe-4583-81b7-00f713c709f5";
const rowForOrder = (pk: string, orderId: string): Record<string, unknown> => {
  const base = pendingRow(pk);
  const pending = base.pending as Record<string, unknown>;
  const order = pending.order as Record<string, unknown>;
  return { ...base, order_id: orderId, pending: { ...pending, order: { ...order, id: orderId } } };
};
const opAValid = (): Record<string, unknown> => operation([
  ticketRead({
    id: "tA", number: 1, inbound_order_id: "PMC-A-VALID", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "SA-VALID", label_state: "READY", fc: "FCA", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_A_ID, order_id: ORDER_A, state: "PARTIAL" });
const opBValid = (): Record<string, unknown> => operation([
  ticketRead({
    id: "tB", number: 1, inbound_order_id: "PMC-B-VALID", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true,
    shipments: [{ shipment_id: "SB-VALID", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
  }),
], { id: OP_B_ID, order_id: ORDER_B, state: "PARTIAL" });

const LINK_MAIN = "93bbc2cc-b438-42df-94c2-0c25aa519ce0";
const LINK_SECOND = "20ad9f4b-a4ad-4383-b03d-76253bc5ca5a";
const LINK_OP = "1b5028df-a1fe-4583-81b7-00f713c709f5";
const LINK_TICKET = "ca660d8b-26ba-41db-9147-f6245e47b5a2";
const LINK_TICKET_2 = "d1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d";
const LINK_STORE = "fixture-store";
const LINK_SOURCE = "packing-fee-fixture-67cd95e9156646b1b451218b64d17f06";
const LINK_LINE_A = "f5defd45-e07a-4696-b20b-5771c2d9ac75";
const LINK_LINE_B = "04376662-caef-4389-a2da-67f07d72c4f5";
const LINK_LINE_EXTRA = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const linkedTicketRead = (includeSecond = true, overrides: Record<string, unknown> = {}): Record<string, unknown> => {
  const baseRange = {
    order_id: LINK_MAIN, pk: "PK-A-LINK", sku: "TEST-A", box_version: 1, line_id: LINK_LINE_A, line_no: 1,
    start: 1, end: 1, boxes: 1, units_per_box: 4, units: 4, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3",
  };
  const secondRange = { ...baseRange, order_id: LINK_SECOND, pk: "PK-B-LINK", sku: "TEST-B", line_id: LINK_LINE_B };
  return ticketRead({
    id: LINK_TICKET, number: 1, inbound_order_id: null, state: "QUEUED",
    allocation: { number: 1, boxes: includeSecond ? 2 : 1, units: includeSecond ? 8 : 4, ranges: includeSecond ? [baseRange, secondRange] : [baseRange] },
    shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
    ...overrides,
  });
};
const linkedOp = (
  overrides: Record<string, unknown> = {},
  ticketOverrides: Record<string, unknown> = {},
  includeSecond = true,
): Record<string, unknown> => operation([linkedTicketRead(includeSecond, ticketOverrides)], {
  id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED", ...overrides,
});
const linkedTicket2Read = (includeSecond = false, overrides: Record<string, unknown> = {}): Record<string, unknown> => {
  const baseRange = {
    order_id: LINK_MAIN, pk: "PK-A-LINK", sku: "TEST-A", box_version: 1, line_id: LINK_LINE_A, line_no: 1,
    start: 1, end: 1, boxes: 1, units_per_box: 4, units: 4, length_cm: "58", width_cm: "40", height_cm: "45", gross_weight_kg: "3",
  };
  const secondRange = { ...baseRange, order_id: LINK_SECOND, pk: "PK-B-LINK", sku: "TEST-B", line_id: LINK_LINE_B };
  return ticketRead({
    id: LINK_TICKET_2, number: 2, inbound_order_id: null, state: "QUEUED",
    allocation: { number: 2, boxes: includeSecond ? 2 : 1, units: includeSecond ? 8 : 4, ranges: includeSecond ? [baseRange, secondRange] : [baseRange] },
    shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
    ...overrides,
  });
};
const linkedMultiTicketOp = (
  secondIncludesSecond = false,
  overrides: Record<string, unknown> = {},
  ticketOverrides: Record<string, unknown> = {},
  secondOverrides: Record<string, unknown> = {},
): Record<string, unknown> => operation([
  linkedTicketRead(true, ticketOverrides),
  linkedTicket2Read(secondIncludesSecond, secondOverrides),
], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED", ...overrides });
const linkedShipmentRow = (overrides: Record<string, unknown> = {}, ticketOverrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...pendingRow(), key: `ticket:${LINK_TICKET}`, kind: "shipment", status: "submitting", status_label: "提交中",
  detail: "已确认待提交", order_id: LINK_MAIN, pk: "PK-A-LINK", store_id: LINK_STORE, store_name: "测试店",
  sku: "TEST-A", business_test: true, pending: null, ticket: {
    ...ticketView(), operation_id: LINK_OP, order_id: LINK_MAIN, ticket_id: LINK_TICKET, number: 1, inbound_order_id: null,
    state: "QUEUED", status_label: "已确认待提交", pks: ["PK-A-LINK", "PK-B-LINK"], skus: ["TEST-A", "TEST-B"],
    store_id: LINK_STORE, store_name: "测试店", source_account_ref: LINK_SOURCE, boxes: 2, units: 8,
    error_code: null, error_message: null, ...ticketOverrides,
  }, ...overrides,
});
const linkedPendingRow = (
  overrides: Record<string, unknown> = {},
  pendingOverrides: Record<string, unknown> = {},
  orderOverrides: Record<string, unknown> = {},
): Record<string, unknown> => {
  const base = pendingRow();
  const pending = base.pending as Record<string, unknown>;
  const order = pending.order as Record<string, unknown>;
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
        ...order, id: LINK_SECOND, pk: "PK-B-LINK", store_id: LINK_STORE, source_account_ref: LINK_SOURCE,
        sku: "TEST-B", msku: "TEST-MSKU-B", ...orderOverrides,
        box_set: orderOverrides.box_set ?? defaultBoxSet,
      },
      occupied_line_ids: [LINK_LINE_B], occupied_boxes: 1, total_boxes: 2, available_boxes: 1, available_units: 6,
      ...pendingOverrides,
    },
    ...overrides,
  };
};
const linkedShipmentRowFor = (
  ticketId: string,
  overrides: Record<string, unknown> = {},
  ticketOverrides: Record<string, unknown> = {},
): Record<string, unknown> => linkedShipmentRow({ key: `ticket:${ticketId}`, ...overrides }, { ticket_id: ticketId, ...ticketOverrides });
const linkedTicketWithBRanges = (bLineIds: unknown[], overrides: Record<string, unknown> = {}): Record<string, unknown> => {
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
    allocation: { number: 1, boxes: 1 + bLineIds.length, units: 4 * (1 + bLineIds.length), ranges },
    shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
    ...overrides,
  });
};
const linkedOpWithTicket = (ticket: Record<string, unknown>, overrides: Record<string, unknown> = {}): Record<string, unknown> =>
  operation([ticket], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED", ...overrides });

const NATIVE_MAIN = "6e68e1be-bfc6-482d-b2a7-c7ddec9a37a3";
const NATIVE_SECOND = "3b805415-f8d5-42ab-86bb-5c20a93924fa";
const NATIVE_OP = "87f6183b-ad7b-4c40-89ed-71b23cb3477d";
const NATIVE_TICKET1 = "4e9bf133-8ffe-4e28-ada5-ca9ab179d001";
const NATIVE_TICKET2 = "a86f2904-78cc-4e07-8ca6-08347f2c58b6";
const NATIVE_LINE_A = "880c40d9-c150-415b-b908-acdc58f2f6cd";
const NATIVE_LINE_B = "cccd23e4-669e-444a-b138-9140ec7f7556";
const linkedPendingBoxSet = (lines: { id: string; boxes: number; line_no?: number }[], version = 1): Record<string, unknown> => ({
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
const linkedBRange = (overrides: Record<string, unknown> = {}): Record<string, unknown> =>
  baseLinkedRange({ order_id: LINK_SECOND, pk: "PK-B-LINK", sku: "TEST-B", line_id: LINK_LINE_B, ...overrides });
const linkedTicketWithRanges = (
  ticketId: string,
  number: number,
  ranges: Record<string, unknown>[],
  overrides: Record<string, unknown> = {},
): Record<string, unknown> => ticketRead({
  id: ticketId, number, inbound_order_id: null, state: "QUEUED",
  allocation: {
    number,
    boxes: ranges.reduce((sum, range) => sum + (typeof range.boxes === "number" ? range.boxes : 0), 0),
    units: ranges.reduce((sum, range) => sum + (typeof range.units === "number" ? range.units : 0), 0),
    ranges,
  },
  shipments: [], delivery_state: "UNRESOLVED", retry_allowed: false, retry_block_code: "WFS_RESULT_UNKNOWN",
  ...overrides,
});
const nativeRange = (
  orderId: string, lineId: string, pk: string, sku: string, start: number, end: number, boxes: number, units: number,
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
  rowOverrides: Record<string, unknown> = {},
  orderOverrides: Record<string, unknown> = {},
): Record<string, unknown> => linkedPendingRow(
  { key: `pending:${NATIVE_SECOND}`, order_id: NATIVE_SECOND, pk: "PK-B-NATIVE", sku: "TEST-B", ...rowOverrides },
  { occupied_boxes: 2, occupied_line_ids: [NATIVE_LINE_B], total_boxes: 3, available_boxes: 1, ...pendingOverrides },
  { id: NATIVE_SECOND, pk: "PK-B-NATIVE", box_set: linkedPendingBoxSet([{ id: NATIVE_LINE_B, boxes: 3 }]), ...orderOverrides },
);
const nativeShipmentRows = (): Record<string, unknown>[] => [
  linkedShipmentRow(
    { key: `ticket:${NATIVE_TICKET1}`, pk: "PK-A-NATIVE", order_id: NATIVE_MAIN },
    { ticket_id: NATIVE_TICKET1, operation_id: NATIVE_OP, order_id: NATIVE_MAIN },
  ),
  linkedShipmentRow(
    { key: `ticket:${NATIVE_TICKET2}`, pk: "PK-A-NATIVE-2", order_id: NATIVE_MAIN },
    { ticket_id: NATIVE_TICKET2, operation_id: NATIVE_OP, order_id: NATIVE_MAIN },
  ),
];
const openRecordsRow = async (page: Page, pk: string) => {
  const row = page.getByRole("row").filter({ hasText: pk }).first();
  await row.getByRole("button", { name: "创建记录" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return dialog;
};
const linkedConflictCases: { label: string; make: () => { rows: Record<string, unknown>[]; op: Record<string, unknown> } }[] = [
  {
    label: "range 不含所选副单",
    make: () => ({ rows: [linkedShipmentRow(), linkedPendingRow()], op: linkedOp({}, {}, false) }),
  },
  {
    label: "独立货件行店铺不一致",
    make: () => ({ rows: [linkedShipmentRow({}, { store_id: "other-store" }), linkedPendingRow()], op: linkedOp() }),
  },
  {
    label: "独立货件行来源不一致",
    make: () => ({ rows: [linkedShipmentRow({}, { source_account_ref: "other-source" }), linkedPendingRow()], op: linkedOp() }),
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
];
const otherTicketConflictCases: { label: string; row: () => Record<string, unknown> }[] = [
  { label: "错主单", row: () => linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2", order_id: ORDER_OTHER }) },
  { label: "错店", row: () => linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }, { store_id: "other-store" }) },
  { label: "错来源", row: () => linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }, { source_account_ref: "other-source" }) },
  { label: "畸形 UUID", row: () => linkedShipmentRowFor("bad", { key: "ticket:bad", pk: "PK-A-LINK-2" }) },
  { label: "ticket 不在 op.tickets", row: () => linkedShipmentRowFor("99999999-9999-4999-8999-999999999999", { pk: "PK-A-LINK-2" }) },
];

for (const viewport of [
  { width: 1440, height: 900, label: "1440x900" },
  { width: 390, height: 844, label: "390x844" },
]) {
  test.describe(`身份与零动作 ${viewport.label}`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    for (const variant of identityMismatchVariants) {
      test(`详情响应身份错配（${variant.label}）：拒用异票/异能力、无残留重试提示且三动作零请求，合法详情恢复`, async ({ page }) => {
        const opA = identityOpA();
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [rowForOrder("PK-A", ORDER_DEFAULT)],
          records: [opA],
          detailSequences: {
            [OP_DEFAULT]: [
              { data: variant.bad, meta: capsMeta({ reconcile: { enabled: true, reason_code: null }, labels: { enabled: true, reason_code: null } }) },
              { data: opA, meta: capsMeta() },
            ],
          },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        await page.getByRole("button", { name: "创建记录" }).click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).toBeVisible();
        await expect(dialog.getByText("PMC-B-9999")).toHaveCount(0);
        await expect(dialog.getByText("SB-BAD")).toHaveCount(0);
        await expect(dialog.getByText(/结果未决/)).toHaveCount(0);
        await expect(dialog.getByText("PMC-A-0001")).toBeVisible();
        await expect(dialog.getByText("SA-READY")).toBeVisible();
        await expect(dialog.getByText("SA-FAIL")).toBeVisible();
        await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
        await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛"]) {
          const button = dialog.getByRole("button", { name });
          await expect(button).toBeDisabled();
          await button.dispatchEvent("click");
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
        const download = dialog.getByRole("button", { name: "下载箱唛" });
        await expect(download).toBeEnabled();
        const downloadRequest = page.waitForRequest((r) => r.url().endsWith("/labels/SA-READY") && r.method() === "GET");
        await download.click();
        await downloadRequest;
        await page.getByRole("button", { name: "刷新记录" }).click();
        await expect(dialog.getByText("可重试 1 票")).toBeVisible();
        await expect(dialog.getByText("操作详情响应与当前操作不一致，暂不能重试、回查或补取箱唛")).toHaveCount(0);
        await expect(dialog.getByText(/未发送已证实，可重试/)).toBeVisible();
        await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
        await expect(dialog.getByText("SB-BAD")).toHaveCount(0);
        await expect.poll(() => detailRequests.filter((id) => id === OP_DEFAULT).length).toBeGreaterThanOrEqual(2);
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    for (const variant of listInvalidVariants) {
      test(`列表项身份无效（${variant.label}）：过滤该条、不请求其详情/不产生动作请求，合法项仍正常`, async ({ page }) => {
        const valid = listValidOp();
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [rowForOrder("PK-A", ORDER_DEFAULT)],
          records: [variant.bad, valid],
          details: {
            [OP_VALID]: { data: valid, meta: capsMeta() },
            [OP_BAD]: { data: { ...listBadOp(), order_id: (variant.bad as Record<string, unknown>).order_id }, meta: capsMeta() },
          },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        await page.getByRole("button", { name: "创建记录" }).click();
        const dialog = page.getByRole("dialog");
        if (variant.restricted) {
          await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
          await expect(dialog.getByText(/以下候选关联记录已拒绝展示与操作/)).toBeVisible();
        } else {
          await expect(dialog.getByText("部分操作记录身份信息不完整或与当前打包单不一致，已拒绝展示与操作")).toBeVisible();
        }
        await expect(dialog.getByText("PMC-VALID-0001")).toBeVisible();
        await expect(dialog.getByText("SV-READY")).toBeVisible();
        await expect(dialog.getByText("PMC-BAD-LIST")).toHaveCount(0);
        await expect(dialog.getByText("SBAD-LIST")).toHaveCount(0);
        await expect(dialog.getByText("可重试 1 票")).toBeVisible();
        await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
        await expect.poll(() => detailRequests.length).toBe(1);
        expect(detailRequests).toEqual([OP_VALID]);
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("所选订单 orderId 非 UUID：不请求列表/详情/三动作，显示身份无效原因", async ({ page }) => {
      const opB = identityOpB();
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [rowForOrder("PK-BAD-ORDER", "bad")],
        records: [opB],
        details: { [OP_OTHER]: { data: opB, meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      await page.getByRole("button", { name: "创建记录" }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByText("当前所选订单身份无效，已拒绝加载与操作创建记录")).toBeVisible();
      await expect(dialog.getByText("PMC-B-9999")).toHaveCount(0);
      await expect(dialog.getByText("SB-BAD")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "补取箱唛" })).toHaveCount(0);
      expect(requests.some((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")).toBe(false);
      expect(detailRequests).toEqual([]);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    test("列表 id=bad 非 UUID：不请求 /creation-operations/bad、过滤异票；合法 UUID 操作仍正常请求详情并按权限动作", async ({ page }) => {
      const badOp = { ...listBadOp(), id: "bad", order_id: ORDER_DEFAULT };
      const validOp = listValidOp();
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [pendingRow()],
        records: [badOp, validOp],
        details: {
          [OP_VALID]: { data: validOp, meta: capsMeta() },
          bad: { data: badOp, meta: capsMeta() },
        },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      await page.getByRole("button", { name: "创建记录" }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByText("部分操作记录身份信息不完整或与当前打包单不一致，已拒绝展示与操作")).toBeVisible();
      await expect(dialog.getByText("PMC-VALID-0001")).toBeVisible();
      await expect(dialog.getByText("SV-READY")).toBeVisible();
      await expect(dialog.getByText("PMC-BAD-LIST")).toHaveCount(0);
      await expect(dialog.getByText("SBAD-LIST")).toHaveCount(0);
      await expect.poll(() => detailRequests.length).toBe(1);
      expect(detailRequests).toEqual([OP_VALID]);
      expect(requests.some((r) => r.path.includes("/creation-operations/bad"))).toBe(false);
      const retry = dialog.getByRole("button", { name: "重试" });
      await expect(retry).toBeEnabled();
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${OP_VALID}/actions`) && r.method() === "POST");
      await retry.click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "retry" });
      expect(actionPostCounts(requests)).toEqual({ retry: 1, reconcile: 0, labels: 0 });
      expect(requests.some((r) => r.path.includes("/creation-operations/bad"))).toBe(false);
      await expect(dialog.getByText("PMC-VALID-0001")).toBeVisible();
    });

    test("选择订单 A 注入 B 整组响应：列表项被拒绝、无详情/三动作请求；恢复 A 后正常", async ({ page }) => {
      const opB = operation([
        ticketRead({
          id: "tInject", number: 9, inbound_order_id: "PMC-INJECT-B", delivery_state: "UNRESOLVED", retry_allowed: true,
          shipments: [{ shipment_id: "SB-INJECT", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
        }),
      ], { id: OP_B_ID, order_id: ORDER_B, state: "UNKNOWN" });
      const validA = opAValid();
      const opsList = [opB];
      const details: Record<string, DetailSpec> = { [OP_A_ID]: { data: validA, meta: capsMeta() } };
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [rowForOrder("PK-A", ORDER_A)],
        counts: { pending: 1, failed: 0, submitting: 0, created: 0, shipped: 0, overdue: 0 },
        records: opsList,
        details,
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      await page.getByRole("button", { name: "创建记录" }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await expect(dialog.getByText(/以下候选关联记录已拒绝展示与操作/)).toBeVisible();
      await expect(dialog.getByText("PMC-INJECT-B")).toHaveCount(0);
      await expect(dialog.getByText("SB-INJECT")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "补取箱唛" })).toHaveCount(0);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      expect(detailRequests).toEqual([]);
      const lists = requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations");
      expect(lists.length).toBeGreaterThan(0);
      expect(lists.every((r) => new URL(r.url).searchParams.get("order_id") === ORDER_A)).toBe(true);
      opsList.splice(0, opsList.length, validA);
      await page.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByText("PMC-A-VALID")).toBeVisible();
      await expect(dialog.getByText("SA-VALID")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    test("合法 A→B→A 切换：各订单按自身记录展示与操作，旧 A 晚到响应不串单", async ({ page }) => {
      const validA = opAValid();
      const validB = opBValid();
      let releaseOldA!: () => void;
      const oldAGate = new Promise<void>((resolve) => { releaseOldA = resolve; });
      const opsList = [validA];
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [rowForOrder("PK-A", ORDER_A), rowForOrder("PK-B", ORDER_B)],
        counts: { pending: 2, failed: 0, submitting: 0, created: 0, shipped: 0, overdue: 0 },
        records: opsList,
        detailSequences: {
          [OP_A_ID]: [
            { data: validA, meta: capsMeta(), gate: oldAGate },
            { data: validA, meta: capsMeta() },
          ],
          [OP_B_ID]: [{ data: validB, meta: capsMeta() }],
        },
      });
      const openRowRecords = async (pk: string) => {
        await page.getByRole("row").filter({ hasText: pk }).getByRole("button", { name: "创建记录" }).first().click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toBeVisible();
        return dialog;
      };
      await page.goto("/#/pmc/wfs/pending-packing");
      let dialog = await openRowRecords("PK-A");
      await expect(dialog.getByText("正在获取操作详情与能力，暂不能重试、回查或补取箱唛")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "重试" })).toBeDisabled();
      await dialog.getByRole("button", { name: /关\s*闭/ }).click();
      await expect(dialog).toHaveCount(0);

      opsList.splice(0, opsList.length, validB);
      dialog = await openRowRecords("PK-B");
      await expect(dialog.getByText("PMC-B-VALID")).toBeVisible();
      await expect(dialog.getByText("SB-VALID")).toBeVisible();
      await expect(dialog.getByText("PMC-A-VALID")).toHaveCount(0);
      await expect(dialog.getByText("SA-VALID")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
      releaseOldA();
      await new Promise((resolve) => setTimeout(resolve, 0));
      await expect(dialog.getByText("PMC-B-VALID")).toBeVisible();
      await expect(dialog.getByText("PMC-A-VALID")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      await dialog.getByRole("button", { name: /关\s*闭/ }).click();
      await expect(dialog).toHaveCount(0);

      opsList.splice(0, opsList.length, validA);
      dialog = await openRowRecords("PK-A");
      await expect(dialog.getByText("PMC-A-VALID")).toBeVisible();
      await expect(dialog.getByText("SA-VALID")).toBeVisible();
      await expect(dialog.getByText("PMC-B-VALID")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "重试" })).toBeEnabled();
      const listOrderIds = requests
        .filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations")
        .map((r) => new URL(r.url).searchParams.get("order_id"));
      const listOrderRuns = listOrderIds.filter((value, index, all) => index === 0 || value !== all[index - 1]);
      expect(listOrderRuns).toEqual([ORDER_A, ORDER_B, ORDER_A]);
      expect(detailRequests.filter((id) => id === OP_A_ID).length).toBeGreaterThanOrEqual(2);
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${OP_A_ID}/actions`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "重试" }).click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "retry" });
      expect(actionPostCounts(requests)).toEqual({ retry: 1, reconcile: 0, labels: 0 });
    });

    test("副单关联证据齐全：B 在详情核验后展示并按详情能力动作/下载，主单 A 入口保持正常", async ({ page }) => {
      const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const op = linkedOp({}, { shipments: shipmentDetail });
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [op],
        details: {
          [LINK_OP]: {
            data: op,
            meta: capsMeta({
              create: { enabled: false, reason_code: "FORBIDDEN" },
              reconcile: { enabled: true, reason_code: null },
              labels: { enabled: false, reason_code: "FORBIDDEN" },
            }),
          },
        },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      expect(detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "重试" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "补取箱唛" })).toHaveCount(0);
      const download = dialog.getByRole("button", { name: "下载箱唛" });
      await expect(download).toBeEnabled();
      await expect(dialog.getByRole("button", { name: "打印箱唛" })).toBeEnabled();
      const labelRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${LINK_OP}/labels/SB-LINK`) && r.method() === "GET");
      await download.click();
      await labelRequest;
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${LINK_OP}/actions`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "立即回查" }).click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "reconcile" });
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 1, labels: 0 });
      await dialog.getByRole("button", { name: /关\s*闭/ }).click();
      await expect(dialog).toHaveCount(0);
      const dialogA = await openRecordsRow(page, "PK-A-LINK");
      await expect(dialogA.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialogA.getByText("SB-LINK")).toBeVisible();
      await expect(dialogA.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
    });

    test("副单未占箱且列表为空：不请求详情、不显示关联记录、无动作请求", async ({ page }) => {
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow({}, { occupied_boxes: 0, occupied_line_ids: [] })],
        records: [],
        details: { [LINK_OP]: { data: linkedOp(), meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect.poll(() => requests.filter((r) => r.method === "GET" && r.path === "/api/pmc/wfs/pending-packing/creation-operations" && new URL(r.url).searchParams.get("order_id") === LINK_SECOND).length).toBeGreaterThan(0);
      await page.waitForTimeout(200);
      expect(detailRequests).toEqual([]);
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
        await expect(dialog.getByRole("button", { name })).toHaveCount(0);
      }
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    test("释放后刷新：占箱消失且列表为空后隐藏关联记录，不追加详情/动作请求", async ({ page }) => {
      const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const op = linkedOp({}, { shipments: shipmentDetail });
      const rowsList = [linkedShipmentRow(), linkedPendingRow()];
      const opsList = [op];
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: rowsList,
        records: opsList,
        details: { [LINK_OP]: { data: op, meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      const detailBefore = detailRequests.filter((id) => id === LINK_OP).length;
      rowsList.splice(0, rowsList.length,
        linkedShipmentRow(),
        linkedPendingRow({}, { occupied_boxes: 0, occupied_line_ids: [] }));
      opsList.splice(0, opsList.length);
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      await page.waitForTimeout(250);
      expect(detailRequests.filter((id) => id === LINK_OP).length).toBe(detailBefore);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    test("缺独立货件行：关联受限且零详情/动作；补回行后按证据展示并可下载", async ({ page }) => {
      const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const op = linkedOp({}, { shipments: shipmentDetail });
      const rowsList = [linkedPendingRow()];
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: rowsList,
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await expect(dialog.getByText(/缺少该操作的独立货件行/)).toBeVisible();
      expect(detailRequests).toEqual([]);
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
        await expect(dialog.getByRole("button", { name })).toHaveCount(0);
      }
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      rowsList.splice(0, rowsList.length, linkedShipmentRow(), linkedPendingRow());
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
      const download = dialog.getByRole("button", { name: "下载箱唛" });
      await expect(download).toBeEnabled();
      const labelRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${LINK_OP}/labels/SB-LINK`) && r.method() === "GET");
      await download.click();
      await labelRequest;
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    for (const variant of linkedConflictCases) {
      test(`副单关联冲突（${variant.label}）：限制展示、零详情/动作请求且不展示票/货件`, async ({ page }) => {
        const { rows, op } = variant.make();
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows,
          records: [op],
          details: { [LINK_OP]: { data: linkedOp({}, { shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }] }), meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/以下候选关联记录已拒绝展示与操作/)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("rows/list 错误或过期时关联未确认且不追加详情/动作；恢复后重新按证据显示", async ({ page }) => {
      const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const op = linkedOp({}, { shipments: shipmentDetail });
      const state: ApiState = {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta() } },
      };
      const { requests, detailRequests } = await installApi(page, state);
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      const initialDetails = detailRequests.filter((id) => id === LINK_OP).length;
      state.rowsError = { status: 503, code: "WFS_GATEWAY_UNAVAILABLE" };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await expect(dialog.getByText(/当前待创建货件列表加载失败或已过期/)).toBeVisible();
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      await page.waitForTimeout(250);
      expect(detailRequests.filter((id) => id === LINK_OP).length).toBe(initialDetails);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      state.rowsError = undefined;
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      const afterRowsRestore = detailRequests.filter((id) => id === LINK_OP).length;
      state.recordsError = { status: 503, code: "WFS_GATEWAY_UNAVAILABLE" };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await expect(dialog.getByText(/创建记录列表正在刷新或加载失败/)).toBeVisible();
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      await page.waitForTimeout(250);
      expect(detailRequests.filter((id) => id === LINK_OP).length).toBe(afterRowsRestore);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      state.recordsError = undefined;
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(afterRowsRestore);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    for (const otherRowPresent of [false, true]) {
      test(`副单多票操作（其它票${otherRowPresent ? "有" : "无"}合法行）：仅关联票含副单范围并校验独立行，其它票不阻断`, async ({ page }) => {
        const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
        const op = linkedMultiTicketOp(false, {}, { shipments: shipmentDetail });
        const rows = [
          linkedShipmentRow(),
          linkedPendingRow(),
          ...(otherRowPresent ? [linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" })] : []),
        ];
        const { detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
          rows,
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
        await expect(dialog.getByText("2 / 1")).toBeVisible();
        await expect(dialog.getByText("SB-LINK")).toBeVisible();
        await expect(dialog.getByRole("button", { name: "下载箱唛" })).toBeEnabled();
        await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
      });
    }

    test("同一关联票多条一致的 shipment 行（多货件）允许确认并展示全部货件", async ({ page }) => {
      const shipmentDetail = [
        { shipment_id: "SB-LINK-1", label_state: "READY", fc: "FCB1", prints: 0, platform_status: "DELIVERED" },
        { shipment_id: "SB-LINK-2", label_state: "READY", fc: "FCB2", prints: 0, platform_status: "DELIVERED" },
      ];
      const op = linkedOp({}, { shipments: shipmentDetail });
      const { detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [
          linkedShipmentRow({ key: "ticket:multi-1", pk: "PK-A-LINK-1" }),
          linkedShipmentRow({ key: "ticket:multi-2", pk: "PK-A-LINK-2" }),
          linkedPendingRow(),
        ],
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect(dialog.getByText("1 / 2")).toBeVisible();
      await expect(dialog.getByText("SB-LINK-1")).toBeVisible();
      await expect(dialog.getByText("SB-LINK-2")).toBeVisible();
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
    });

    test("同 line 同箱序两张票范围重叠：冲突受限，零详情/动作请求", async ({ page }) => {
      const op = linkedMultiTicketOp(true, {}, { shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }] });
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [
          linkedShipmentRow(),
          linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }),
          linkedPendingRow(),
        ],
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await expect(dialog.getByText(/副单分箱箱段重叠或重复/)).toBeVisible();
      await page.waitForTimeout(150);
      expect(detailRequests).toEqual([]);
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
        await expect(dialog.getByRole("button", { name })).toHaveCount(0);
      }
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    for (const conflict of otherTicketConflictCases) {
      test(`另一票 shipment 行身份冲突（${conflict.label}）：关联未确认，零详情/动作请求`, async ({ page }) => {
        const op = linkedMultiTicketOp(false);
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), conflict.row(), linkedPendingRow()],
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/该操作的独立货件行.*不一致/)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("另一票 shipment 行冲突修复为一致行后：恢复确认、请求详情并显示关联记录", async ({ page }) => {
      const shipmentDetail = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const op = linkedMultiTicketOp(false, {}, { shipments: shipmentDetail });
      const rowsList = [
        linkedShipmentRow(),
        linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }, { store_id: "other-store" }),
        linkedPendingRow(),
      ];
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: rowsList,
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      expect(detailRequests).toEqual([]);
      rowsList.splice(0, rowsList.length,
        linkedShipmentRow(),
        linkedShipmentRowFor(LINK_TICKET_2, { pk: "PK-A-LINK-2" }),
        linkedPendingRow());
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "下载箱唛" })).toBeEnabled();
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    const detailLineCases: { label: string; bLineIds: unknown[] }[] = [
      { label: "改为另一 UUID", bLineIds: [LINK_LINE_EXTRA] },
      { label: "新增异 line_id", bLineIds: [LINK_LINE_B, LINK_LINE_EXTRA] },
      { label: "缺失", bLineIds: [undefined] },
      { label: "非 UUID", bLineIds: ["bad"] },
    ];
    for (const variant of detailLineCases) {
      test(`详情副单 range line_id 不符（${variant.label}）：详情拒用、无票/重试提示、零动作请求`, async ({ page }) => {
        const shipments = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
        const opList = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B]));
        const badDetail = linkedOpWithTicket(linkedTicketWithBRanges(variant.bLineIds, { shipments }));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow()],
          records: [opList],
          details: { [LINK_OP]: { data: badDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
        await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("详情副单 line_id 错配后刷新取回合法详情：恢复展示与回查可用", async ({ page }) => {
      const shipments = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const validOp = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B], { shipments }));
      const badDetail = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_EXTRA], { shipments }));
      const details: Record<string, DetailSpec> = {
        [LINK_OP]: { data: badDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) },
      };
      const { requests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [validOp],
        details,
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      details[LINK_OP] = { data: validOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    const preflightLineCases: { label: string; bLineIds: unknown[]; reason: RegExp }[] = [
      { label: "列表与详情同时缺 line_id", bLineIds: [undefined], reason: /line_id 缺失或非法/ },
      { label: "列表与详情同时 null line_id", bLineIds: [null], reason: /line_id 缺失或非法/ },
      { label: "列表与详情同时空串 line_id", bLineIds: [""], reason: /line_id 缺失或非法/ },
      { label: "列表与详情同时非 UUID line_id", bLineIds: ["bad"], reason: /line_id 缺失或非法/ },
      { label: "列表副单 range line_id 不在 occupied_line_ids", bLineIds: [LINK_LINE_EXTRA], reason: /分箱行不在当前所选订单占箱行内/ },
    ];
    for (const variant of preflightLineCases) {
      test(`预检副单 range line_id 非法（${variant.label}）：详情 GET 0、受限、零动作`, async ({ page }) => {
        const shipments = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
        const op = linkedOpWithTicket(linkedTicketWithBRanges(variant.bLineIds, { shipments }));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow()],
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(variant.reason)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    const occupancyCases: { label: string; pending: Record<string, unknown> }[] = [
      { label: "occupied_boxes 与 occupied_line_ids 同时缺失", pending: { occupied_boxes: undefined, occupied_line_ids: undefined } },
      { label: "occupied_boxes=0", pending: { occupied_boxes: 0 } },
      { label: "occupied_boxes 负数", pending: { occupied_boxes: -2 } },
      { label: "occupied_boxes 非数字", pending: { occupied_boxes: "1" } },
      { label: "occupied_line_ids 空数组", pending: { occupied_line_ids: [] } },
      { label: "occupied_line_ids 非数组", pending: { occupied_line_ids: LINK_LINE_B } },
      { label: "occupied_line_ids 含非 UUID 项", pending: { occupied_line_ids: [LINK_LINE_B, "bad"] } },
    ];
    for (const variant of occupancyCases) {
      test(`副单 pending 占箱证据不足（${variant.label}）：详情 GET 0、受限、零动作`, async ({ page }) => {
        const shipments = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
        const op = linkedOp({}, { shipments });
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow({}, variant.pending)],
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/列表或当前占箱证据不足/)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("副单多 range 的 line_id 集合严格一致：详情少一条 line_id 时刷新不能绕过，恢复完整集合后正常", async ({ page }) => {
      const shipments = [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }];
      const pending = linkedPendingRow({}, { occupied_boxes: 2, occupied_line_ids: [LINK_LINE_B, LINK_LINE_EXTRA] });
      const opList = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B, LINK_LINE_EXTRA]));
      const opDetail = linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B, LINK_LINE_EXTRA], { shipments }));
      const details: Record<string, DetailSpec> = {
        [LINK_OP]: { data: opDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) },
      };
      const { requests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), pending],
        records: [opList],
        details,
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      details[LINK_OP] = {
        data: linkedOpWithTicket(linkedTicketWithBRanges([LINK_LINE_B], { shipments })),
        meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }),
      };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      details[LINK_OP] = { data: opDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
    });

    test("QA native [2,1] 拆票：两关联票同线不同箱序且各有独立行，详情 GET 1、展示两票两货件并可回查", async ({ page }) => {
      const shipments1 = [{ shipment_id: "SB-N1", label_state: "READY", fc: "FC1", prints: 0, platform_status: "DELIVERED" }];
      const shipments2 = [{ shipment_id: "SB-N2", label_state: "READY", fc: "FC2", prints: 0, platform_status: "DELIVERED" }];
      const opList = operation([
        linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()]),
        linkedTicketWithRanges(NATIVE_TICKET2, 2, [nativeRangeB2()]),
      ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" });
      const opDetail = operation([
        linkedTicketWithRanges(NATIVE_TICKET1, 1, [nativeRangeA(), nativeRangeB1()], { shipments: shipments1 }),
        linkedTicketWithRanges(NATIVE_TICKET2, 2, [nativeRangeB2()], { shipments: shipments2 }),
      ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" });
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [...nativeShipmentRows(), nativePendingRow()],
        records: [opList],
        details: {
          [NATIVE_OP]: {
            data: opDetail,
            meta: capsMeta({
              create: { enabled: false, reason_code: "FORBIDDEN" },
              reconcile: { enabled: true, reason_code: null },
              labels: { enabled: false, reason_code: "FORBIDDEN" },
            }),
          },
        },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-NATIVE");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect(dialog.getByText("2 / 2")).toBeVisible();
      await expect(dialog.getByText("SB-N1")).toBeVisible();
      await expect(dialog.getByText("SB-N2")).toBeVisible();
      await expect(dialog.getByRole("button", { name: "下载箱唛" })).toHaveCount(2);
      await expect.poll(() => detailRequests.filter((id) => id === NATIVE_OP).length).toBeGreaterThanOrEqual(1);
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${NATIVE_OP}/actions`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "立即回查" }).click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "reconcile" });
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 1, labels: 0 });
    });

    const nativeCounterexampleCases: { label: string; reason: RegExp; make: () => { rows: Record<string, unknown>[]; op: Record<string, unknown> } }[] = [
      {
        label: "同线同箱序重叠",
        reason: /副单分箱箱段重叠或重复/,
        make: () => ({
          rows: [
            ...nativeShipmentRows(),
            nativePendingRow({ occupied_boxes: 3, total_boxes: 3, available_boxes: 0 }),
          ],
          op: operation([
            linkedTicketWithRanges(NATIVE_TICKET1, 1, [
              nativeRangeA(),
              nativeRange(NATIVE_SECOND, NATIVE_LINE_B, "PK-B-NATIVE", "TEST-B", 1, 2, 2, 8),
            ]),
            linkedTicketWithRanges(NATIVE_TICKET2, 2, [
              nativeRange(NATIVE_SECOND, NATIVE_LINE_B, "PK-B-NATIVE", "TEST-B", 2, 3, 2, 8),
            ]),
          ], { id: NATIVE_OP, order_id: NATIVE_MAIN, state: "QUEUED" }),
        }),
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
    for (const variant of nativeCounterexampleCases) {
      test(`QA native [2,1] 反例（${variant.label}）：独立拒绝、详情 GET 0、零动作`, async ({ page }) => {
        const { rows, op } = variant.make();
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows,
          records: [op],
          details: { [NATIVE_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-NATIVE");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(variant.reason)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-N1")).toHaveCount(0);
        await expect(dialog.getByText("SB-N2")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    const rangeBoundaryCases: {
      label: string; rangeOverrides: Record<string, unknown>; pendingOverrides?: Record<string, unknown>;
      orderOverrides?: Record<string, unknown>; reason: RegExp;
    }[] = [
      { label: "start=0", rangeOverrides: { start: 0 }, reason: /start\/end\/boxes 非法/ },
      { label: "boxes 与 start/end 不一致", rangeOverrides: { start: 1, end: 2, boxes: 1 }, reason: /boxes 与 start\/end 不一致/ },
      { label: "start>end", rangeOverrides: { start: 3, end: 2, boxes: 1 }, reason: /start 大于 end/ },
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
    ];
    for (const variant of rangeBoundaryCases) {
      test(`副单 range 边界/类型异常（${variant.label}）：详情 GET 0、受限、零动作`, async ({ page }) => {
        const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(variant.rangeOverrides)]));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow({}, variant.pendingOverrides ?? {}, variant.orderOverrides ?? {})],
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(variant.reason)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("副单去重箱数超过 occupied_boxes：详情 GET 0、受限、零动作", async ({ page }) => {
      const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [
        baseLinkedRange(),
        linkedBRange({ start: 1, end: 2, boxes: 2, units: 8 }),
      ]));
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await expect(dialog.getByText(/副单分箱箱数超过当前所选订单占箱数/)).toBeVisible();
      await page.waitForTimeout(150);
      expect(detailRequests).toEqual([]);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
    });

    test("副单去重箱数小于 occupied_boxes 且无重叠：允许确认", async ({ page }) => {
      const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
      const { detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile")],
        rows: [linkedShipmentRow(), linkedPendingRow({}, { occupied_boxes: 2, total_boxes: 3, available_boxes: 1 })],
        records: [op],
        details: { [LINK_OP]: { data: op, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
    });

    const FOREIGN_TICKET = "f0f0f0f0-f0f0-4f0f-8f0f-f0f0f0f0f0f0";
    const REPLACED_TICKET = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
    const singleListOp = (): Record<string, unknown> => operation([
      linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
    ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
    const twoTicketListOp = (): Record<string, unknown> => operation([
      linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]),
      linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange()]),
    ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
    const detailMutationCases: { label: string; forbidden?: string[]; make: () => { listOp: Record<string, unknown>; detailOp: Record<string, unknown> } }[] = [
      {
        label: "追加复制范围 FOREIGN-DETAIL 异票",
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
        label: "详情改 range 字段",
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
    ];
    for (const variant of detailMutationCases) {
      test(`详情票据/分箱与列表不一致（${variant.label}）：详情拒用、无异票/重试提示、零动作`, async ({ page }) => {
        const { listOp, detailOp } = variant.make();
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow()],
          records: [listOp],
          details: { [LINK_OP]: { data: detailOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const marker of variant.forbidden ?? []) {
          await expect(dialog.getByText(marker)).toHaveCount(0);
        }
        await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
        await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("详情 FOREIGN-DETAIL 异票拒用后刷新恢复列表一致合法详情：展示恢复且回查可用", async ({ page }) => {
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
        [LINK_OP]: { data: foreignDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) },
      };
      const { requests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [listOp],
        details,
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
      await expect(dialog.getByText("FOREIGN-DETAIL")).toHaveCount(0);
      await expect(dialog.getByText("SB-FOREIGN")).toHaveCount(0);
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      details[LINK_OP] = { data: validDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("FOREIGN-DETAIL")).toHaveCount(0);
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${LINK_OP}/actions`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "立即回查" }).click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "reconcile" });
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 1, labels: 0 });
    });

    test("详情动态字段变化允许通过（state/delivery/retry/error/shipments 不属于静态分箱身份）", async ({ page }) => {
      const listOp = singleListOp();
      const detailOp = operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
          state: "SUCCEEDED", delivery_state: "UNRESOLVED", retry_allowed: true, retry_block_code: null,
          error_code: "DYNAMIC_ERROR", error_message: "dynamic message", submissions: 2, polls: 1, max_polls: 10,
          shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
        }),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "SUCCEEDED" });
      const { detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [listOp],
        details: { [LINK_OP]: { data: detailOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
    });

    const syncIdentityCases: { label: string; rangeOverrides: Record<string, unknown>; reason: RegExp }[] = [
      { label: "line_no=99", rangeOverrides: { line_no: 99 }, reason: /行号与所选订单箱规行不一致/ },
      { label: "line_no 改为另一行号", rangeOverrides: { line_no: 2 }, reason: /行号与所选订单箱规行不一致/ },
      { label: "line_no 缺失", rangeOverrides: { line_no: undefined }, reason: /行号与所选订单箱规行不一致/ },
      { label: "line_no 字符串 1", rangeOverrides: { line_no: "1" }, reason: /行号与所选订单箱规行不一致/ },
      { label: "sku=WRONG-SKU", rangeOverrides: { sku: "WRONG-SKU" }, reason: /SKU 与所选订单不一致/ },
      { label: "sku 使用 msku", rangeOverrides: { sku: "TEST-MSKU-B" }, reason: /SKU 与所选订单不一致/ },
      { label: "sku 拼接", rangeOverrides: { sku: "TEST-B / TEST-A" }, reason: /SKU 与所选订单不一致/ },
      { label: "sku 尾部带空白", rangeOverrides: { sku: "TEST-B " }, reason: /SKU 与所选订单不一致/ },
    ];
    for (const variant of syncIdentityCases) {
      test(`列表+详情同步副单 range sku/line_no 不符（${variant.label}）：详情 GET 0、受限、零动作`, async ({ page }) => {
        const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(variant.rangeOverrides)]));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow()],
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(variant.reason)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    const pendingSkuCases: { label: string; sku: unknown }[] = [
      { label: "缺失", sku: undefined },
      { label: "空串", sku: "" },
      { label: "仅空白", sku: "   " },
      { label: "非字符串", sku: 123 },
    ];
    for (const variant of pendingSkuCases) {
      test(`所选 pending SKU 非法（${variant.label}）：详情 GET 0、受限、零动作`, async ({ page }) => {
        const op = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow({}, {}, { sku: variant.sku })],
          records: [op],
          details: { [LINK_OP]: { data: op, meta: capsMeta() } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/所选订单待创建行 SKU 缺失或非法/)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    const detailIdentityCases: { label: string; rangeOverrides: Record<string, unknown> }[] = [
      { label: "line_no=99", rangeOverrides: { line_no: 99 } },
      { label: "line_no 改为另一行号", rangeOverrides: { line_no: 2 } },
      { label: "line_no 缺失", rangeOverrides: { line_no: undefined } },
      { label: "sku=WRONG-SKU", rangeOverrides: { sku: "WRONG-SKU" } },
      { label: "sku 使用 msku", rangeOverrides: { sku: "TEST-MSKU-B" } },
      { label: "sku 拼接", rangeOverrides: { sku: "TEST-B / TEST-A" } },
      { label: "sku 尾部带空白", rangeOverrides: { sku: "TEST-B " } },
    ];
    for (const variant of detailIdentityCases) {
      test(`仅详情副单 range sku/line_no 不符（${variant.label}）：详情 GET 1 拒用、无异票/重试提示、零动作`, async ({ page }) => {
        const listOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
        const detailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(variant.rangeOverrides)], {
          shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
        }));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow()],
          records: [listOp],
          details: { [LINK_OP]: { data: detailOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
        await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBe(1);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        await expect(dialog.getByText(/未发送已证实，可重试/)).toHaveCount(0);
        await expect(dialog.getByText(/可重试 \d+ 票/)).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("仅详情 sku 不符拒用后刷新恢复合法详情：显示恢复且回查可用", async ({ page }) => {
      const listOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()]));
      const badDetail = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ sku: "WRONG-SKU" })], {
        shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
      }));
      const validDetail = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
        shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
      }));
      const details: Record<string, DetailSpec> = {
        [LINK_OP]: { data: badDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) },
      };
      const { requests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [listOp],
        details,
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText(/关联票或分箱范围与当前关联不一致/)).toBeVisible();
      await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "立即回查" })).toHaveCount(0);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      details[LINK_OP] = { data: validDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) };
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${LINK_OP}/actions`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "立即回查" }).click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "reconcile" });
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 1, labels: 0 });
    });

    test("多 SKU 操作与多行 box_set 按 line_id 映射校验 SKU/line_no（不按数组位置）", async ({ page }) => {
      const opList = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ line_no: 3 })]));
      const opDetail = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ line_no: 3 })], {
        shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
      }));
      const pending = linkedPendingRow(
        {}, { occupied_boxes: 1, occupied_line_ids: [LINK_LINE_B] },
        { box_set: linkedPendingBoxSet([{ id: LINK_LINE_EXTRA, boxes: 3, line_no: 7 }, { id: LINK_LINE_B, boxes: 3, line_no: 3 }]) },
      );
      const { detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), pending],
        records: [opList],
        details: { [LINK_OP]: { data: opDetail, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
    });

    const listOnlyIdentityCases: { label: string; rangeOverrides: Record<string, unknown>; reason: RegExp }[] = [
      { label: "line_no=2", rangeOverrides: { line_no: 2 }, reason: /行号与所选订单箱规行不一致/ },
      { label: "line_no=99", rangeOverrides: { line_no: 99 }, reason: /行号与所选订单箱规行不一致/ },
      { label: "sku=WRONG-SKU", rangeOverrides: { sku: "WRONG-SKU" }, reason: /SKU 与所选订单不一致/ },
      { label: "sku 使用 msku", rangeOverrides: { sku: "TEST-MSKU-B" }, reason: /SKU 与所选订单不一致/ },
      { label: "sku 拼接", rangeOverrides: { sku: "TEST-B / TEST-A" }, reason: /SKU 与所选订单不一致/ },
    ];
    for (const variant of listOnlyIdentityCases) {
      test(`仅列表副单 range sku/line_no 不符（${variant.label}，详情合法）：预检拒绝、详情 GET 0、受限、零动作`, async ({ page }) => {
        const badListOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange(variant.rangeOverrides)]));
        const validDetailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
          shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
        }));
        const { requests, detailRequests } = await installApi(page, {
          permissions: [VIEW, ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
          rows: [linkedShipmentRow(), linkedPendingRow()],
          records: [badListOp],
          details: { [LINK_OP]: { data: validDetailOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
        });
        await page.goto("/#/pmc/wfs/pending-packing");
        const dialog = await openRecordsRow(page, "PK-B-LINK");
        await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
        await expect(dialog.getByText(variant.reason)).toBeVisible();
        await page.waitForTimeout(150);
        expect(detailRequests).toEqual([]);
        await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
        for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
          await expect(dialog.getByRole("button", { name })).toHaveCount(0);
        }
        expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      });
    }

    test("仅列表 sku/line_no 冲突拒用后刷新恢复合法列表与合法详情：显示恢复且回查可用", async ({ page }) => {
      const badListOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange({ sku: "WRONG-SKU" })]));
      const validOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
        shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
      }));
      const ops = [badListOp];
      const { requests, detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: ops,
        details: { [LINK_OP]: { data: validOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
      await page.waitForTimeout(150);
      expect(detailRequests).toEqual([]);
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
      ops.splice(0, ops.length, validOp);
      await dialog.getByRole("button", { name: "刷新记录" }).click();
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
      const actionRequest = page.waitForRequest((r) => r.url().endsWith(`/creation-operations/${LINK_OP}/actions`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "立即回查" }).click();
      expect((await actionRequest).postDataJSON()).toEqual({ action: "reconcile" });
      expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 1, labels: 0 });
    });

    test("列表与详情票顺序及 ranges 顺序变化仍合法（静态规范化比较）", async ({ page }) => {
      const listOp = operation([
        linkedTicketWithRanges(LINK_TICKET, 1, [linkedBRange(), baseLinkedRange()]),
        linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange()]),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
      const detailOp = operation([
        linkedTicketWithRanges(LINK_TICKET_2, 2, [baseLinkedRange()]),
        linkedTicketWithRanges(LINK_TICKET, 1, [baseLinkedRange(), linkedBRange()], {
          shipments: [{ shipment_id: "SB-LINK", label_state: "READY", fc: "FCB", prints: 0, platform_status: "DELIVERED" }],
        }),
      ], { id: LINK_OP, order_id: LINK_MAIN, state: "QUEUED" });
      const { detailRequests } = await installApi(page, {
        permissions: [VIEW, ACT("reconcile"), ACT("download"), ACT("print")],
        rows: [linkedShipmentRow(), linkedPendingRow()],
        records: [listOp],
        details: { [LINK_OP]: { data: detailOp, meta: capsMeta({ reconcile: { enabled: true, reason_code: null } }) } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      const dialog = await openRecordsRow(page, "PK-B-LINK");
      await expect(dialog.getByRole("button", { name: "立即回查" })).toBeEnabled();
      await expect(dialog.getByText("SB-LINK")).toBeVisible();
      await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toHaveCount(0);
      await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBeGreaterThanOrEqual(1);
    });

    const singlePermissionFaults: {
      mode: "sync" | "listOnly" | "detailOnly";
      label: string;
      listOverrides: Record<string, unknown>;
      detailOverrides: Record<string, unknown>;
      expectedDetailGets: number;
      reason: RegExp;
    }[] = [
      {
        mode: "sync", label: "同步错 line_no=2",
        listOverrides: { line_no: 2 }, detailOverrides: { line_no: 2 },
        expectedDetailGets: 0, reason: /行号与所选订单箱规行不一致/,
      },
      {
        mode: "listOnly", label: "仅列表错 SKU",
        listOverrides: { sku: "WRONG-SKU" }, detailOverrides: {},
        expectedDetailGets: 0, reason: /SKU 与所选订单不一致/,
      },
      {
        mode: "detailOnly", label: "仅详情错 line_no=99",
        listOverrides: {}, detailOverrides: { line_no: 99 },
        expectedDetailGets: 1, reason: /关联票或分箱范围与当前关联不一致/,
      },
    ];
    for (const permission of ["retry", "labels", "reconcile"] as const) {
      for (const fault of singlePermissionFaults) {
        test(`仅授予 ${permission} 单权 × ${fault.label}：详情 GET ${fault.expectedDetailGets}、对应动作 POST 0`, async ({ page }) => {
          const ticketOverrides: Record<string, unknown> = permission === "retry"
            ? { state: "FAILED", delivery_state: "NOT_SENT_PROVEN", retry_allowed: true, shipments: [] }
            : permission === "labels"
              ? { shipments: [{ shipment_id: "SB-LINK", label_state: "FAILED", fc: "FCB", prints: 0, platform_status: null }] }
              : { delivery_state: "UNRESOLVED", retry_allowed: false };
          const listOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [
            baseLinkedRange(), linkedBRange(fault.listOverrides),
          ], ticketOverrides));
          const detailOp = linkedOpWithTicket(linkedTicketWithRanges(LINK_TICKET, 1, [
            baseLinkedRange(), linkedBRange(fault.detailOverrides),
          ], ticketOverrides));
          const { requests, detailRequests } = await installApi(page, {
            permissions: [VIEW, ACT(permission)],
            rows: [linkedShipmentRow(), linkedPendingRow()],
            records: [listOp],
            details: {
              [LINK_OP]: {
                data: detailOp,
                meta: capsMeta({ create: { enabled: true, reason_code: null }, reconcile: { enabled: true, reason_code: null }, labels: { enabled: true, reason_code: null } }),
              },
            },
          });
          await page.goto("/#/pmc/wfs/pending-packing");
          const dialog = await openRecordsRow(page, "PK-B-LINK");
          await expect(dialog.getByText("关联未确认 / 关联证据不足（已限制展示与操作）")).toBeVisible();
          await expect(dialog.getByText(fault.reason)).toBeVisible();
          if (fault.expectedDetailGets === 0) {
            await page.waitForTimeout(150);
            expect(detailRequests).toEqual([]);
          } else {
            await expect.poll(() => detailRequests.filter((id) => id === LINK_OP).length).toBe(fault.expectedDetailGets);
          }
          await expect(dialog.getByText("SB-LINK")).toHaveCount(0);
          for (const name of ["重试", "立即回查", "补取箱唛", "下载箱唛", "打印箱唛"]) {
            await expect(dialog.getByRole("button", { name })).toHaveCount(0);
          }
          expect(actionPostCounts(requests)).toEqual({ retry: 0, reconcile: 0, labels: 0 });
        });
      }
    }
  });
}

async function expectNoDocumentOverflow(page: Page, label: string) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    bodyScrollWidth: document.body.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(metrics.scrollWidth, `${label}: document scrollWidth ${JSON.stringify(metrics)}`).toBeLessThanOrEqual(metrics.innerWidth + 1);
  expect(metrics.bodyScrollWidth, `${label}: body scrollWidth ${JSON.stringify(metrics)}`).toBeLessThanOrEqual(metrics.innerWidth + 1);
}

async function expectFocusableVisible(locator: Locator, label: string) {
  await locator.scrollIntoViewIfNeeded();
  await locator.focus();
  await expect(locator, label).toBeFocused();
  const box = await locator.boundingBox();
  expect(box, `${label}: bounding box`).not.toBeNull();
  const viewport = locator.page().viewportSize();
  expect(viewport, `${label}: viewport`).not.toBeNull();
  expect(box!.x, `${label}: left`).toBeGreaterThanOrEqual(-1);
  expect(box!.y, `${label}: top`).toBeGreaterThanOrEqual(-1);
  expect(box!.x + box!.width, `${label}: right`).toBeLessThanOrEqual(viewport!.width + 1);
  expect(box!.y + box!.height, `${label}: bottom`).toBeLessThanOrEqual(viewport!.height + 1);
  const notObscured = await locator.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    const x = Math.min(Math.max(rect.left + rect.width / 2, 0), window.innerWidth - 1);
    const y = Math.min(Math.max(rect.top + rect.height / 2, 0), window.innerHeight - 1);
    const top = document.elementFromPoint(x, y);
    return top === element || element.contains(top) || !!top?.contains(element);
  });
  expect(notObscured, `${label}: focused element is not obscured`).toBe(true);
}

for (const viewport of [
  { width: 1440, height: 900, label: "1440x900" },
  { width: 390, height: 844, label: "390x844" },
]) {
  test.describe(`视口 ${viewport.label}`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    test("加载态与空态无溢出，主要控件可聚焦且不被遮挡", async ({ page }) => {
      let releaseRows!: () => void;
      const rowsGate = new Promise<void>((resolve) => { releaseRows = resolve; });
      await installApi(page, { rowsGate, rows: [] });
      await page.goto("/#/pmc/wfs/pending-packing");
      await expect(page.getByText("正在加载待创建货件，请稍候")).toBeVisible();
      await expectNoDocumentOverflow(page, `${viewport.label} loading`);
      releaseRows();
      await expect(page.locator(".app-empty-state__title")).toHaveText("暂无数据");
      await expect(page.getByText("当前条件下没有待创建的打包单或货件")).toBeVisible();
      await expectNoDocumentOverflow(page, `${viewport.label} empty`);
      await expectFocusableVisible(page.getByRole("button", { name: "帮助" }), `${viewport.label} help`);
      await expectFocusableVisible(page.getByRole("button", { name: /刷\s*新/ }).first(), `${viewport.label} refresh`);
      await expectFocusableVisible(page.getByRole("combobox", { name: "店铺" }), `${viewport.label} store filter`);
      await expectFocusableVisible(page.getByRole("textbox", { name: "搜索待创建货件" }), `${viewport.label} keyword`);
      await expectFocusableVisible(page.getByRole("button", { name: "重置待创建货件筛选" }), `${viewport.label} reset`);
    });

    test("加载错误态无溢出，显示按列表动作的错误提示与重试入口", async ({ page }) => {
      await installApi(page, { rowsError: { status: 500, code: "INTERNAL_ERROR" } });
      await page.goto("/#/pmc/wfs/pending-packing");
      await expect(page.getByText("待创建货件加载失败，请重试；本页不会用示例数据代替").first()).toBeVisible();
      await expect(page.getByText("数据未加载")).toBeVisible();
      await expectNoDocumentOverflow(page, `${viewport.label} error`);
      await expectFocusableVisible(page.getByRole("button", { name: /刷\s*新/ }).first(), `${viewport.label} error refresh`);
      await expectFocusableVisible(page.getByRole("button", { name: /重\s*试/ }).first(), `${viewport.label} alert retry`);
    });

    test("有数据、创建弹窗与创建记录弹窗在视口内且无横向溢出", async ({ page }) => {
      const op = operation([ticketRead({
        shipments: [
          { shipment_id: "S1", label_state: "READY", fc: "FC-1", prints: 0, platform_status: null },
          { shipment_id: "S2", label_state: "FAILED", fc: "FC-2", prints: 0, platform_status: null },
        ],
      })]);
      await installApi(page, {
        permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch"), ACT("retry"), ACT("reconcile"), ACT("labels"), ACT("download"), ACT("print")],
        rows: [pendingRow()],
        counts: { pending: 1, failed: 0, submitting: 0, created: 0, shipped: 0, overdue: 0 },
        records: [op],
        details: { [OP_DEFAULT]: { data: op, meta: capsMeta() } },
      });
      await page.goto("/#/pmc/wfs/pending-packing");
      await expect(page.getByText("PK-TEST-0001").first()).toBeVisible();
      await expectNoDocumentOverflow(page, `${viewport.label} populated`);
      await expectFocusableVisible(page.getByRole("button", { name: "帮助" }), `${viewport.label} populated help`);
      await page.getByRole("checkbox", { name: "选择PK-TEST-0001" }).click();
      await expect(page.getByRole("button", { name: "创建 WFS 货件" })).toBeEnabled();
      await expectFocusableVisible(page.getByRole("button", { name: "创建 WFS 货件" }), `${viewport.label} create enabled`);
      await page.getByRole("button", { name: "创建 WFS 货件" }).click();
      const createDialog = page.getByRole("dialog");
      await expect(createDialog).toBeVisible();
      await expect(createDialog.getByText("创建 WFS 货件 · PK-TEST-0001")).toBeVisible();
      const viewportSize = page.viewportSize()!;
      // 缩放中的弹窗可能暂时落在视口内，按完整尺寸验收。
      await expect(createDialog).toHaveCSS("transform", "none");
      await expect(createDialog.getByRole("button", { name: "模拟分箱" })).toBeEnabled();
      const box = await createDialog.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(-1);
      expect(box!.x + box!.width).toBeLessThanOrEqual(viewportSize.width + 1);
      expect(box!.y).toBeGreaterThanOrEqual(-1);
      expect(box!.y + box!.height).toBeLessThanOrEqual(viewportSize.height + 1);
      await expectNoDocumentOverflow(page, `${viewport.label} create dialog`);
      await expectFocusableVisible(createDialog.getByRole("button", { name: "模拟分箱" }), `${viewport.label} preview button`);
      await createDialog.getByRole("button", { name: /取\s*消/ }).click();
      await expect(createDialog).toHaveCount(0);
      await page.getByRole("button", { name: "创建记录" }).click();
      const recordsDialog = page.getByRole("dialog");
      await expect(recordsDialog.getByText("创建记录")).toBeVisible();
      const recordsBox = await recordsDialog.boundingBox();
      expect(recordsBox).not.toBeNull();
      expect(recordsBox!.x).toBeGreaterThanOrEqual(-1);
      expect(recordsBox!.x + recordsBox!.width).toBeLessThanOrEqual(viewportSize.width + 1);
      expect(recordsBox!.y).toBeGreaterThanOrEqual(-1);
      expect(recordsBox!.y + recordsBox!.height).toBeLessThanOrEqual(viewportSize.height + 1);
      await expectNoDocumentOverflow(page, `${viewport.label} records dialog`);
      await expectFocusableVisible(recordsDialog.getByRole("button", { name: "刷新记录" }), `${viewport.label} records refresh`);
      await expect(recordsDialog.getByText("平台状态：—").first()).toBeVisible();
    });
  });
}

test("导航帮助按钮按现有机制新标签页打开帮助页且 SOP 可读", async ({ page }) => {
  await installApi(page, { rows: [] });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.locator(".app-empty-state__title")).toHaveText("暂无数据");
  await expect(page.getByRole("button", { name: "帮助" })).toHaveCount(1);
  const helpPagePromise = page.context().waitForEvent("page");
  await page.getByRole("button", { name: "帮助" }).click();
  const helpPage = await helpPagePromise;
  await helpPage.waitForLoadState("domcontentloaded");
  expect(helpPage.url()).toMatch(/\/help\/pmc-wfs-pending-creation\.html$/);
  await expect(helpPage.getByRole("heading", { name: "待创建货件使用说明", level: 1 })).toBeVisible();
  await expect(helpPage.getByRole("heading", { name: "投递状态与重试" })).toBeVisible();
  await expect(helpPage.getByText(/只有同时满足后端允许重试/)).toBeVisible();
  await expect(helpPage.getByText(/即使后端返回 retry_allowed=true 也不得重试/)).toBeVisible();
  await expect(helpPage.getByText(/已保存为就绪的箱唛 PDF/)).toBeVisible();
  await expect(helpPage.getByText(/58\.00×40\.00×45\.00 cm \/ 3\.00 kg/)).toBeVisible();
  await expect(helpPage.getByRole("heading", { name: "常见提示" })).toBeVisible();
  await expect(helpPage.getByText(/创建多票需要同时具备创建和批量创建权限/)).toBeVisible();
  await helpPage.close();
});

test("地址新增后选用且失效原预览，模拟不提交", async ({ page }) => {
  const { requests } = await installApi(page, { permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")] });
  await page.goto("/#/pmc/wfs/pending-packing");
  await openCreateDialog(page);
  const dialog = page.getByRole("dialog").first();
  await expect(dialog.getByText(/1 Main St/)).toBeVisible();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
  await dialog.getByText(/1 Main St/).click();
  await page.getByText(/新增发货地址/).click();
  const add = page.getByRole("dialog", { name: "新增发货地址" });
  await add.getByLabel("街道地址").fill("20 Main St");
  await add.getByLabel(/地址第二行/).fill("Unit B");
  await add.getByLabel("城市").fill("LA");
  await add.getByLabel("州代码").fill("CA");
  await add.getByLabel("邮编").fill("90001");
  await add.getByText("保存并选用").click();
  await expect(dialog.getByText(/20 Main St, Unit B/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
  await dialog.getByRole("button", { name: "模拟分箱" }).click();
  await expect(page.getByText(/本次模拟未占箱、未提交 Walmart/)).toBeVisible();
  await page.getByRole("button", { name: "知道了" }).click();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
  expect(requests.some(r => r.path.endsWith("/inbound-preview"))).toBe(false);
  expect(requests.some((r) => r.path.endsWith("/creation-operations") && r.method === "POST")).toBe(false);
});

test("测试单无法正式提交", async ({ page }) => {
  const row = pendingRow();
  row.business_test = true;
  (row.pending as Record<string, unknown>).business_test = true;
  await installApi(page, { rows: [row], permissions: [VIEW, ACT("create"), ACT("preview"), ACT("batch")] });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await expect(dialog.getByText(/1 Main St/)).toBeVisible();
  await expect(dialog.getByText("分箱已核对", { exact: true })).toBeVisible();
  await expect(dialog.getByText(/本次安排后剩余/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "模拟分箱" })).toBeEnabled();
  await expect(dialog.getByRole("button", { name: "预览分仓" })).toBeDisabled();
});


function inboundResult(ticket: number, units = 10) {
  const fee = { currency_code: "USD", amount: "2.5000" };
  const node = (fc: string, address: string, count: number, its = false) => ({
    destination_info: { status: fc === "LAX2T" ? "normal" : "exception", kind: fc === "ORD1s" ? "bulky" : "standard", basis: "preview" },
    node: fc, fc, address, fee: its ? fee : null,
    items: [{ sku: "TEST-SKU", gtin: "00000000000001", units: count, fee: its ? fee : null }],
  });
  return { ticket_number: ticket, units,
    ordinary: { status: "available", destinations: [
      node("ORD1s", "Joliet, IL 60436, US", units - 2), node("LAX1", "Chino, CA 91710, US", 2),
    ] },
    its: { status: "available", total_fee: fee, destinations: [node("LAX2T", "Chino, CA 91708, US", units, true)] },
  };
}

test("预览分仓只展示普通和 ITS，不自动建单或允许从结果提交", async ({ page }, info) => {
  await page.setViewportSize({ width: 1480, height: 900 });
  const { requests } = await installApi(page, { permissions: [VIEW, ACT("preview")],
    inbound: (n) => ({ data: inboundResult(n) }) });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await dialog.getByRole("button", { name: "预览分仓" }).click();
  const modal = page.getByRole("dialog", { name: "Walmart 分仓预览" });
  for (const text of ["ORD1s", "LAX1", "LAX2T", "2 个目的仓", "USD 2.50"]) {
    await expect(modal.getByText(text, { exact: true }).first()).toBeVisible();
  }
  await expect(modal.getByRole("button", { name: "确认创建" })).toHaveCount(0);
  await modal.screenshot({ path: info.outputPath("wfs-preview.png"), animations: "disabled" });
  await modal.getByText(/关\s*闭/).last().click();
  await expect(modal).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeDisabled();
  const posts = requests.filter((r) => r.method === "POST" && r.path.includes("pending-packing"));
  expect(posts.map((r) => r.path.split("/").pop())).toEqual(["allocation-preview", "inbound-preview"]);
  expect(posts[1].body).toMatchObject({ address_id: "a1", ticket_number: 1, preview_hash: "a".repeat(64),
    return_address: defaults.return_address, shipping_boxes: 2 });
});

test("预览分仓多票手动请求，限流不回退，切换后不沿用上一票", async ({ page }) => {
  let calls = 0;
  const { requests } = await installApi(page, { permissions: [VIEW, ACT("create"), ACT("batch")],
    preview: { remaining_boxes: 0, tickets: [1, 2].map(number => ({ number, boxes: 1, units: 5, ranges: [] })), preview_hash: "a".repeat(64) },
    inbound: (n) => ++calls === 1 ? { status: 429 } : { data: { ...inboundResult(n, 5), its: { status: "unavailable", destinations: [] } } } });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await dialog.getByLabel("计划货件数量").fill("2");
  await dialog.getByRole("button", { name: "预览分仓" }).click();
  const modal = page.getByRole("dialog", { name: "Walmart 分仓预览" });
  await modal.getByText("预览本票").click();
  await expect(modal.getByText(/过于频繁/)).toBeVisible();
  await modal.getByText("重新预览").click();
  await expect(modal.getByText("Walmart 未提供该方案")).toBeVisible();
  await modal.getByText(/第 1 票/).first().click();
  await page.getByText(/第 2 票 · 1 箱/).last().click();
  await expect(modal.getByText("ORD1s")).toHaveCount(0);
  expect(calls).toBe(2);
  await modal.getByText("预览本票").click();
  await expect(modal.getByText("ORD1s", { exact: true })).toBeVisible();
  expect(requests.filter((r) => r.path.endsWith("/inbound-preview")).at(-1)?.body).toMatchObject({ ticket_number: 2 });
  expect(requests.some((r) => r.path.endsWith("/creation-operations") && r.method === "POST")).toBe(false);
});

test("按箱规拆箱可单选第二行或多选，预览只传所选箱规", async ({ page }) => {
  const row = pendingRow();
  const pending = row.pending as { order: Record<string, unknown> };
  Object.assign(pending, { available_by_line: { l1: 2, l2: 3 }, available_boxes: 5, available_units: 46, total_boxes: 5 });
  pending.order.box_set = { version: 1, lines: [
    { id: "l1", line_no: 1, boxes: 2, units_per_box: 5, length_cm: 20, width_cm: 30, height_cm: 50, gross_weight_kg: "2.3456" },
    { id: "l2", line_no: 2, boxes: 3, units_per_box: 12, length_cm: 40, width_cm: 30, height_cm: 50, gross_weight_kg: "3.5" },
  ] };
  const { requests } = await installApi(page, { rows: [row], permissions: [VIEW, ACT("create"), ACT("preview")] });
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByText("3 箱", { exact: true })).toBeVisible();
  const firstRow = page.getByRole("row").filter({ hasText: "20.00 × 30.00 × 50.00" });
  const secondRow = page.getByRole("row").filter({ hasText: "40.00 × 30.00 × 50.00" });
  await expect(firstRow.getByText("2 / 10", { exact: true })).toBeVisible();
  await expect(secondRow.getByText("3 / 36", { exact: true })).toBeVisible();
  await secondRow.getByRole("checkbox").check();
  await expect(firstRow.getByRole("checkbox")).not.toBeChecked();
  await expect(page.getByText(/已选 1 单.*可建 3 箱/)).toBeVisible();
  await firstRow.getByRole("checkbox").check();
  await expect(page.getByText(/已选 1 单.*可建 5 箱/)).toBeVisible();
  await firstRow.getByRole("checkbox").uncheck();
  await secondRow.getByRole("button", { name: /拆\s*箱/ }).click();
  const modal = page.getByRole("dialog");
  const input = modal.getByLabel("本次发货箱数");
  const confirm = modal.getByRole("button", { name: "确认拆箱" });
  await expect(modal.getByRole("spinbutton")).toHaveCount(1);
  await expect(modal).not.toContainText("20.00 × 30.00 × 50.00");
  for (const invalid of ["3", "4", "1.5", "-1", "0"]) {
    await input.fill(invalid);
    await expect(confirm).toBeDisabled();
  }
  await input.fill("2");
  await expect(modal).toContainText("本次 2 箱 / 24 件 · 剩余 1 箱 / 12 件");
  await confirm.click();
  await expect(modal).toHaveCount(0);
  await firstRow.getByRole("checkbox").check();
  await firstRow.getByRole("button", { name: /拆\s*箱/ }).click();
  await expect(input).toHaveValue("");
  await input.fill("1");
  await confirm.click();
  await expect(modal).toHaveCount(0);
  await expect(page.getByText(/已选 1 单.*可建 3 箱/)).toBeVisible();
  await firstRow.getByRole("button", { name: /拆\s*箱/ }).click();
  await modal.getByText("恢复本箱规全部").click();
  await expect(modal).toHaveCount(0);
  await expect(page.getByText(/已选 1 单.*可建 4 箱/)).toBeVisible();
  await firstRow.getByRole("checkbox").uncheck();
  await expect(secondRow.getByRole("checkbox")).toBeChecked();
  await page.getByRole("button", { name: "创建 WFS 货件" }).click();
  await expect(page.getByText("毛重 7.00 kg", { exact: true })).toBeVisible();
  await expect.poll(() => requests.find(r => r.path.endsWith("/allocation-preview"))?.body)
    .toMatchObject({ selected_boxes: 2, selected_lines: [{ line_id: "l2", boxes: 2 }] });
});

test("按箱规分组，11 箱只拆当前行，另 1 箱不能拆", async ({ page }) => {
  const row = pendingRow();
  const pending = row.pending as { order: Record<string, unknown> };
  pending.order.sku = row.sku;
  Object.assign(pending, { available_by_line: { l1: 11, l2: 1 }, available_boxes: 12, available_units: 200, total_boxes: 12 });
  pending.order.box_set = { version: 1, lines: [
    { id: "l1", line_no: 1, boxes: 11, units_per_box: 17, length_cm: 42, width_cm: 32, height_cm: 34.5, gross_weight_kg: "22.4" },
    { id: "l2", line_no: 2, boxes: 1, units_per_box: 13, length_cm: 38, width_cm: 37, height_cm: 26, gross_weight_kg: "17.2" },
  ] };
  await installApi(page, { rows: [row], permissions: [VIEW, ACT("create"), ACT("preview")] });
  await page.goto("/#/pmc/wfs/pending-packing");
  const first = page.getByRole("row").filter({ hasText: "42.00 × 32.00 × 34.50" });
  const last = page.getByRole("row").filter({ hasText: "38.00 × 37.00 × 26.00" });
  await expect(first.locator('td[rowspan="2"]').getByText("2 种箱规")).toBeVisible();
  await expect(last.getByText("1 / 13", { exact: true })).toBeVisible();
  await expect(last.getByRole("button", { name: /拆\s*箱/ })).toHaveCount(0);
  await first.getByRole("button", { name: /拆\s*箱/ }).click();
  const modal = page.getByRole("dialog");
  await expect(modal).toContainText("PK-TEST-0001 · TEST-SKU");
  await expect(modal).toContainText("可建 11 箱 / 187 件");
  await expect(modal).not.toContainText("38.00 × 37.00 × 26.00");
  await modal.getByLabel("本次发货箱数").fill("11");
  await expect(modal.getByRole("button", { name: "确认拆箱" })).toBeDisabled();
  await modal.getByLabel("本次发货箱数").fill("10");
  await expect(modal).toContainText("本次 10 箱 / 170 件 · 剩余 1 箱 / 17 件");
});

test("已创建货件独立分仓、领星状态、批量箱唛和待创建状态隔离", async ({ page }) => {
  const ticket = ticketView({ state: "SUCCEEDED", operation_id: OP_DEFAULT });
  const rows = ["LAX2T", "ONT8T", "DFW1T"].map((fc, index) => shipmentRow(ticket, {
    status: index === 2 ? "shipped" : "created", shipment_type: "normal", fc, group_count: 3,
    shipment_id: `${5092343 + index}WFB`, label_state: index === 1 ? "FAILED" : "READY",
    shipment_boxes: [6, 5, 1][index], shipment_units: [102, 85, 13][index],
    shipping: index ? { message: "领星已关联", dispatches: [{ code: "SP26122800012" + index,
      numbers: index === 2 ? ["ZYCE26122804912"] : [], shipped_at: index === 2 ? "2026-12-28T06:36:00Z" : null }] } : null,
  }));
  const { requests } = await installApi(page, { rows, permissions: [VIEW, ACT("download"), ACT("print"), ACT("labels")] });
  await page.goto("/#/pmc/wfs/created-shipments");
  await expect(page.getByText("分至 3 个仓")).toBeVisible();
  await expect(page.getByText("合计 12 箱 / 200 件")).toBeVisible();
  const workbook = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出本页" }).click();
  const exported = await workbook;
  expect(exported.suggestedFilename()).toBe("WFS已创建货件.xlsx");
  const xlsx = await import("xlsx");
  const book = xlsx.read(await (await import("node:fs/promises")).readFile(await exported.path()), { type: "buffer" });
  const lines = xlsx.utils.sheet_to_json<{ 货件号: string; 箱数: number }>(book.Sheets["已创建货件"]);
  expect(lines.map(line => [line.货件号, line.箱数])).toEqual([["5092343WFB", 6], ["5092344WFB", 5], ["5092345WFB", 1]]);
  await expect(page.getByText("ZYCE26122804912")).toBeVisible();
  await expect(page.getByText("补取箱唛", { exact: true })).toBeVisible();
  await expect(page.getByLabel("选择货件5092344WFB")).toBeDisabled();
  await page.getByLabel("选择货件5092343WFB").check();
  await page.getByLabel("选择货件5092345WFB").check();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "批量打印箱唛" }).click();
  await download;
  expect(requests.find(r => r.path.endsWith("/label-batch"))?.body).toEqual({ action: "print",
    items: ["5092343WFB", "5092345WFB"].map(shipment_id => ({ operation_id: OP_DEFAULT, shipment_id })) });
  await page.locator(".wfs-created__cards").getByText("已发货", { exact: true }).click();
  await expect(page.getByText("当前 1 / 3 条")).toBeVisible();
  await expect(page.getByText("5092343WFB")).toHaveCount(0);
  await page.goto("/#/pmc/wfs/pending-packing");
  await expect(page.getByRole("heading", { name: "待创建货件" })).toBeVisible();
  await expect.poll(() => requests.filter(r => r.path.endsWith("/rows")).map(r => new URL(r.url).searchParams.getAll("statuses")).at(-1))
    .toEqual(["pending", "submitting", "failed"]);
  await expect(page.locator(".wfs-create__cards")).not.toContainText("已发货");
});

test("已创建货件只读用户不显示箱唛与导出操作", async ({ page }) => {
  const row = shipmentRow(ticketView({ state: "SUCCEEDED" }), {
    status: "created", shipment_id: "5123456WFB", label_state: "READY", shipment_type: "its",
  });
  const { requests } = await installApi(page, { rows: [row], permissions: [VIEW] });
  await page.goto("/#/pmc/wfs/created-shipments");
  await expect(page.getByText("5123456WFB")).toBeVisible();
  await expect(page.getByText("ITS 中转")).toBeVisible();
  await expect(page.getByText("待核实", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /下载箱唛|打印|导出|补取箱唛/ })).toHaveCount(0);
  await expect(page.getByText("共 1 个货件")).toBeInViewport();
  await page.getByLabel("搜索已创建货件").fill("PK123");
  await page.getByLabel("搜索已创建货件").press("Enter");
  await expect.poll(() => requests.some(r => r.url.includes("keyword=PK123"))).toBeTruthy();
  expect(requests.some(r => r.method === "POST" && r.path.includes("/pending-packing/"))).toBe(false);
});

test("已创建货件显示领星历史明细且不提供箱唛操作", async ({ page }) => {
  const history = shipmentRow(ticketView({ state: "SUCCEEDED" }), {
    source: "lingxing", key: "lingxing:1", order_id: "lingxing:1", ticket: null, pk: "",
    fc: "SYN1", destination_info: { status: "exception", kind: "unknown", basis: "unknown" },
    shipment_id: "HISTORY-WFS", platform_status: "CANCELLED", label_state: null,
    shipment_boxes: null, shipment_units: 12, status: "created",
    history_items: [
      { sku: "SKU-A", msku: "MSKU-A", product_name: "商品甲", declared_qty: 7 },
      { sku: "SKU-B", msku: "MSKU-B", product_name: "商品乙", declared_qty: 5 },
    ],
  });
  const { requests } = await installApi(page, { rows: [history], permissions: [VIEW, ACT("download"), ACT("print"), ACT("labels")] });
  await page.goto("/#/pmc/wfs/created-shipments");
  await expect(page.getByText("领星历史", { exact: true })).toBeVisible();
  await expect(page.getByText("已取消", { exact: true })).toBeVisible();
  await expect(page.getByText("分仓异常 · 非 LAX2T", { exact: true })).toBeVisible();
  await expect(page.getByText("仓型待核实", { exact: true })).toBeVisible();
  await expect(page.getByLabel("选择货件HISTORY-WFS")).toBeDisabled();
  await expect(page.getByText("不适用", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /^(补取箱唛|下载箱唛|打印)$/ })).toHaveCount(0);
  await page.getByRole("button", { name: "HISTORY-WFS" }).click();
  await expect(page.getByRole("dialog")).toContainText("MSKU-B");
  expect(requests.some(r => r.path.includes("creation-operations") || r.path.endsWith("label-batch"))).toBe(false);
});

test("自动核对仅接受最新分箱，预览失败不阻止确认，模拟不提交", async ({ page }) => {
  const { requests } = await installApi(page, {
    permissions: [VIEW, ACT("create")], inbound: () => ({ status: 503 }),
  });
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let held = false;
  await page.route("**/pending-packing/allocation-preview", async route => {
    const boxes = route.request().postDataJSON().shipping_boxes;
    if (boxes === 1) { held = true; await gate; }
    await route.fulfill({ json: { success: true, data: {
      tickets: [{ number: 1, boxes, units: boxes * 5, ranges: [] }],
      remaining_boxes: 2 - boxes, preview_hash: String(boxes).repeat(64),
    }, meta: baseMeta(), error: null, request_id: "allocation-test" } });
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  const confirm = dialog.getByRole("button", { name: "确认创建" });
  await expect(confirm).toBeEnabled();
  await dialog.getByLabel("本次发货箱数").fill("1");
  await expect.poll(() => held).toBe(true);
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel("本次发货箱数").fill("2");
  await expect(confirm).toBeEnabled();
  release();
  await expect(dialog.getByText(/本次安排后剩余 0 箱/)).toBeVisible();
  expect(requests.some(r => r.path.endsWith("/inbound-preview"))).toBe(false);
  await dialog.getByRole("button", { name: "预览分仓" }).click();
  const modal = page.getByRole("dialog", { name: "Walmart 分仓预览" });
  await expect(modal.getByText(/暂时无法获取/)).toBeVisible();
  await modal.getByText(/关\s*闭/).last().click();
  await expect(modal).toHaveCount(0);
  const submits = () => requests.filter(r => r.method === "POST" && r.path.endsWith("/creation-operations"));
  expect(submits()).toHaveLength(0);
  await confirm.click();
  await expect.poll(() => submits().length).toBe(1);
  expect(submits()[0].body).toMatchObject({ shipping_boxes: 2, preview_hash: "2".repeat(64) });
});

test("自动核对失败后可重新核对，通过前不能提交", async ({ page }) => {
  await installApi(page, { permissions: [VIEW, ACT("create")] });
  await page.route("**/pending-packing/allocation-preview", route => route.fulfill({ status: 503 }), { times: 1 });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  const confirm = dialog.getByRole("button", { name: "确认创建" });
  await expect(dialog.getByText("分箱核对失败，请重新核对")).toBeVisible();
  await expect(confirm).toBeDisabled();
  await dialog.getByRole("button", { name: "重新核对" }).click();
  await expect(confirm).toBeEnabled();
});

test("非默认大件仓只提醒，返回创建保留当前方案并允许创建", async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 1050 });
  const { requests } = await installApi(page, { permissions: [VIEW, ACT("create")], inbound: n => {
    const data = inboundResult(n);
    Object.assign(data.ordinary.destinations[0], { fc: "DEMO1", node: "DEMO1" });
    return { data };
  } });
  await page.goto("/#/pmc/wfs/pending-packing");
  const dialog = await openCreateDialog(page);
  await dialog.getByRole("button", { name: "预览分仓" }).click();
  const modal = page.getByRole("dialog", { name: "Walmart 分仓预览" });
  await expect(modal.getByText("大件仓", { exact: true })).toBeVisible();
  await expect(modal.getByText(/分仓异常，非默认仓/)).toBeVisible();
  await modal.screenshot({ path: info.outputPath("fc-preview.png"), animations: "disabled" });
  await modal.getByText(/关\s*闭/).last().click();
  await expect(modal).toHaveCount(0);
  await expect(dialog.getByText(/分仓异常，非默认仓/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
  await dialog.screenshot({ path: info.outputPath("fc-confirm.png"), animations: "disabled" });
  await dialog.getByText(/ITS（中转仓/).click();
  await expect(dialog.getByRole("button", { name: "确认创建" })).toBeEnabled();
  await expect(dialog.getByText(/ITS · LAX2T/)).toBeVisible();
  await expect(dialog.getByText(/分仓异常，非默认仓/)).toHaveCount(0);
  await dialog.getByLabel("本次发货箱数").fill("1");
  await expect(dialog.getByText(/ITS · LAX2T/)).toHaveCount(0);
  expect(requests.filter(r => r.path.endsWith("/inbound-preview"))).toHaveLength(1);
  expect(requests.some(r => r.method === "POST" && r.path.endsWith("/creation-operations"))).toBe(false);
});

test("整单取消必须确认包含分页外子货件并填写原因", async ({ page }) => {
  const ticket = ticketView({ state: "SUCCEEDED", shipments: [{ shipment_id: "S1" }, { shipment_id: "S2" }] });
  const row = shipmentRow(ticket, { status: "created", shipment_id: "S1", label_state: "READY" });
  await installApi(page, { rows: [row], permissions: [VIEW, ACT("cancel"), ACT("reconcile")] });
  let payload: unknown;
  await page.route("**/tickets/t1/cancel", async route => {
    payload = route.request().postDataJSON();
    await route.fulfill({ json: { success: true, data: { state: "requested", ticket_id: "t1" }, error: null, meta: {}, request_id: "test" } });
  });
  await page.goto("/#/pmc/wfs/created-shipments");
  await page.getByRole("button", { name: "取消整单" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/S1、S2/)).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "确认取消整单" });
  await expect(confirm).toBeDisabled();
  await dialog.getByPlaceholder("请填写取消原因").fill("装箱调整");
  await confirm.click();
  await expect.poll(() => payload).toEqual({ inbound_order_id: ticket.inbound_order_id,
    shipment_ids: ["S1", "S2"], confirmed: true, reason: "装箱调整" });
  await expect(dialog).toHaveCount(0);
});
