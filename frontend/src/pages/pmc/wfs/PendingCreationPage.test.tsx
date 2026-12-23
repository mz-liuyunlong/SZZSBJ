// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import PendingCreationPage from "./PendingCreationPage";
import { rowQuery, type BoardMeta, type BoardRow, type BoardRowList } from "./pendingCreationApi";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn(), BackendRequestError: class extends Error {} }));

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(() => { cleanup(); vi.mocked(backendRequest).mockReset(); });

const page = { key: "pmc_wfs_pending_packing", title: "待创建货件", path: "/pmc/wfs/pending-packing" } as unknown as NavigationPage;
const meta = (overrides: Partial<BoardMeta> = {}): BoardMeta => ({
  creation_enabled: false, creation_reason: "建 WFS 货件的功能还没开放（下一步上线），现在只能查看待创建的打包单",
  can_create: false, can_view_store_settings: false, pending_from: "2026-11-01", ...overrides,
});
const pendingRow = (overdue: boolean): BoardRow => ({
  key: `pending:${overdue ? "o2" : "o1"}`, kind: "pending", status: "pending", status_label: "待创建", detail: "可建 2 箱 / 10 件",
  sort_at: "2026-12-04T03:00:00Z", order_id: overdue ? "o2" : "o1", pk: overdue ? "PK-TEST-0002" : "PK-TEST-0001",
  store_id: overdue ? "9900000001" : "9900000002", store_name: overdue ? "测试店 A" : "测试店 B", sku: "TEST-SKU", product_name: "测试商品", item_id: "123456", gtin: "00000000000001",
  business_test: true, ticket: null, shipment_id: null, fc: null, label_state: null,
  print_count: 0, printed_at: null, printed_by: null,
  pending: {
    order: {
      id: overdue ? "o2" : "o1", pk: overdue ? "PK-TEST-0002" : "PK-TEST-0001", version: 1,
      source_account_ref: "acct", store_id: overdue ? "9900000001" : "9900000002",
      box_set: { version: 1, completed_by: "7", completed_at: "2026-12-04T03:00:00Z" },
    } as never,
    business_test: true, occupied_line_ids: [], available_line_ids: ["l1"], blocked_reasons: [],
    total_boxes: 2, occupied_boxes: 0, available_boxes: 2, available_units: 10, packed_days: overdue ? 4 : 1, overdue,
    completed_by_name: "仓库测试",
  },
});
const list = (): BoardRowList => ({
  items: [pendingRow(true), pendingRow(false)], total: 2,
  counts: { pending: 2, submitting: 0, failed: 0, created: 0, shipped: 0, overdue: 1 },
});
function mockApi(m: BoardMeta, data = list()) {
  vi.mocked(backendRequest).mockImplementation(((url: string) => Promise.resolve(url.includes("/options")
    ? { data: { stores: [{ value: "9900000001", label: "测试店 A" }], overdue_days: 3 }, meta: m }
    : url.includes("/creation-defaults")
      ? { data: { source_account_ref: "acct", store_id: "9900000001", transport: "LTL", ship_date_offset: 15, pallet_boxes: 16, mixed_boxes: 0, carrier_opt: "own", its: false, return_address: null, level: "default", expected_delivery_date: "2026-12-23" }, meta: m }
      : { data, meta: m })) as never);
}
const renderPage = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
  <MemoryRouter initialEntries={["/pmc/wfs/pending-packing"]}>
    <Routes>
      <Route path="/pmc/wfs/pending-packing" element={<PendingCreationPage page={page} scope="tester" />} />
      <Route path="/pmc/settings/wfs/stores" element={<div>店铺设置页</div>} />
    </Routes>
  </MemoryRouter>
</QueryClientProvider>);

test("已发货展示领星 SP 和运单", async () => {
  const data = list();
  const seen = "2026-12-05T03:00:00Z";
  data.items = [{ ...pendingRow(false), kind: "shipment", pending: null, status: "shipped", status_label: "已发货",
    shipment_id: "S1", shipping: { message: "领星已关联", last_seen_at: seen,
      dispatches: [{ code: "SP123", status: "已签收", shipped_at: seen, provider_id: "12", numbers: ["TRK1"], last_seen_at: seen }] } }];
  data.counts.shipped = 1;
  mockApi(meta(), data);
  renderPage();
  expect(await screen.findByText("SP123")).toBeInTheDocument();
  expect(screen.getByText(/运单 TRK1/)).toBeInTheDocument();
});

test("row query repeats statuses and only sends filters that are set", () => {
  const q = new URLSearchParams(rowQuery({ keyword: "PK", only_test: false, statuses: ["pending", "failed"], only_overdue: true }, 2, 50));
  expect(q.getAll("statuses")).toEqual(["pending", "failed"]);
  expect(q.get("only_overdue")).toBe("true");
  expect(q.get("page")).toBe("2");
  expect(q.has("store_id")).toBe(false);
});

test("lists rows read-only, flags orders packed 3+ days ago, hides create and settings without permission", async () => {
  mockApi(meta());
  renderPage();
  expect(await screen.findByText("PK-TEST-0002")).toBeInTheDocument();
  expect(vi.mocked(backendRequest).mock.calls.some(([url]) => String(url).startsWith("/api/pmc/wfs/pending-packing/rows?"))).toBe(true);
  const rows = screen.getAllByRole("row").filter((r) => within(r).queryByText(/PK-TEST-/));
  expect(within(rows[0]).getByText("打包完成 4 天未建货件")).toBeInTheDocument();
  expect(within(rows[1]).queryByText(/天未建货件/)).not.toBeInTheDocument();
  expect(screen.getByText("超 3 天未建")).toBeInTheDocument();
  expect(screen.getByText(/只列 2026-11-01 及以后打包完成的单/)).toBeInTheDocument();
  expect(within(rows[0]).getByText("仓库测试")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "创建 WFS 货件" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /WFS 店铺设置/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /选择/ })).not.toBeInTheDocument();
});

test("create button is shown disabled until creation opens; store settings button jumps to the settings page", async () => {
  mockApi(meta({ can_create: true, can_view_store_settings: true }));
  renderPage();
  const create = await screen.findByRole("button", { name: "创建 WFS 货件" });
  expect(create).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /WFS 店铺设置/ }));
  expect(await screen.findByText("店铺设置页")).toBeInTheDocument();
});

test("clicking the overdue card asks only for overdue pending rows", async () => {
  mockApi(meta());
  renderPage();
  await screen.findByText("PK-TEST-0002");
  fireEvent.click(screen.getByText("超 3 天未建"));
  await vi.waitFor(() => {
    const last = String(vi.mocked(backendRequest).mock.calls.filter(([url]) => String(url).includes("/rows?")).at(-1)?.[0]);
    const q = new URLSearchParams(last.split("?")[1]);
    expect(q.get("only_overdue")).toBe("true");
    expect(q.getAll("statuses")).toEqual(["pending"]);
  });
});

test("rows are ticked per order, one store at a time; the create button stays grey until creation opens", async () => {
  mockApi(meta({ can_create: true }));
  renderPage();
  const first = await screen.findByRole("checkbox", { name: "选择PK-TEST-0002" });
  const other = screen.getByRole("checkbox", { name: "选择PK-TEST-0001" });
  fireEvent.click(first);
  expect(first).toBeChecked();
  expect(other).toBeDisabled(); // 测试店 B ≠ 测试店 A
  expect(screen.getByText("已选 1 单 · 测试店 A · 可建 2 箱")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "创建 WFS 货件" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "清空" }));
  expect(first).not.toBeChecked();
  expect(other).not.toBeDisabled();
});

test("when creation is switched on, ticked rows open the create dialog with the defaults note", async () => {
  mockApi(meta({ can_create: true, creation_enabled: true, creation_reason: null }));
  renderPage();
  fireEvent.click(await screen.findByRole("checkbox", { name: "选择PK-TEST-0002" }));
  const create = screen.getByRole("button", { name: "创建 WFS 货件" });
  expect(create).toBeEnabled();
  fireEvent.click(create);
  expect(await screen.findByText("创建 WFS 货件 · PK-TEST-0002")).toBeInTheDocument();
  expect(await screen.findByText(/已按系统默认值带出退货地址/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认创建" })).toBeDisabled(); // 先核对分箱
});
