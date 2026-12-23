// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import ShipmentBoardPage from "./ShipmentBoardPage";
import { boardLink, canViewBoard, type BoardMeta, type ItemRow, type ProductRow, type ShipmentRow } from "./shipmentBoardApi";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn(), BackendRequestError: class extends Error {} }));

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(() => { cleanup(); vi.mocked(backendRequest).mockReset(); });

const page = { key: "pmc_wfs_shipment_board", title: "WFS 货件看板", path: "/pmc/wfs/shipments" } as unknown as NavigationPage;
const meta = (overrides: Partial<BoardMeta> = {}): BoardMeta => ({
  published: true, built_at: "2026-10-20T04:00:00Z", as_of_date: "2026-10-20", flow_history_floor: "2026-10-01",
  sources: {
    lingxing: { state: "ok", last_sync_at: "2026-10-20T03:00:00Z", last_error: null },
    walmart: { state: "not_connected", last_sync_at: null, last_error: null },
    zhongyi: { state: "not_connected", last_sync_at: null, last_error: null },
  },
  counts: { shipments: 1, unmapped: 0, listing_unknown: 0, fc_without_state: 0 }, last_failure: null,
  rules: { fallback_days: { west: 50, central: 60, east: 80 } }, ...overrides,
});
const shipment: ShipmentRow = {
  id: "r1", source_account_ref: "acct", store_id: "9900000001", shipment_id: "TESTSHIP0001", inbound_order_id: "IB-TEST-0001",
  shipment_status: "RECEIVING_IN_PROGRESS", status_group: "receiving", shipment_type: "type_pending", fc_code: "TESTFC", region: null,
  main_shipping_list_code: "SP-TEST-1", other_shipping_list_codes: [], ship_date: "2026-10-06", shipped: true,
  arrival_date: "2026-11-03", arrival_source: "lingxing_eta", region_unknown: true, walmart_signed_date: null,
  earliest_saleable_date: "2026-11-13", declared_qty: 10, shipped_qty: 10, received_qty: 0, damaged_qty: 0, listed_qty: 0,
  signed_not_listed_qty: 0, shipped_qty_missing: false, received_qty_missing: false, listing_unknown: false, in_transit: true,
  is_cancelled: false, is_test: false, packing_order_id: null, packing_order_pk: null, lx_created_at: "2026-10-05T02:00:00Z", closed_at: null,
};
const item: ItemRow = {
  id: "i1", store_id: "9900000001", shipment_id: "TESTSHIP0001", msku: "TEST-MSKU", gtin: "00000000000001", item_id: null,
  local_sku: "TEST-SKU", product_name: "测试商品", declared_qty: 10, shipped_qty: 10, received_qty: 0, damaged_qty: 0, listed_qty: 0,
  first_listed_date: null, listed_date_unknown: false, listing_state: "not_listed", saleable_date: "2026-11-13", signed_not_listed_qty: 0, in_transit: true,
};
const product: ProductRow = {
  id: "p1", store_id: "9900000001", item_key: "msku:TEST-MSKU", item_id: null, msku: "TEST-MSKU", local_sku: "TEST-SKU", product_name: "测试商品",
  seg_overdue: 0, seg_d0_15: 0, seg_d16_30: 10, seg_d31_60: 0, seg_over_60: 0, seg_no_date: 0, in_transit_shipments: 1,
  signed_not_listed_qty: 0, earliest_saleable_date: "2026-11-13",
};

function mockApi(m: BoardMeta, rows: { shipments?: ShipmentRow[]; products?: ProductRow[] } = {}) {
  const urls: string[] = [];
  vi.mocked(backendRequest).mockImplementation(((url: string) => {
    urls.push(url);
    if (url.includes("/board/meta")) return Promise.resolve({ data: m, meta: {} });
    if (url.includes("/products")) return Promise.resolve({ data: { items: rows.products ?? [], total: (rows.products ?? []).length }, meta: { published: m.published } });
    if (/\/shipments\/[^?]+\/[^?]+$/.test(url)) return Promise.resolve({ data: { shipment, items: [item] }, meta: {} });
    return Promise.resolve({ data: { items: rows.shipments ?? [], total: (rows.shipments ?? []).length }, meta: { published: m.published } });
  }) as never);
  return urls;
}
const renderPage = (entry = "/pmc/wfs/shipments") => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
  <MemoryRouter initialEntries={[entry]}>
    <Routes><Route path="/pmc/wfs/shipments" element={<ShipmentBoardPage page={page} scope="tester" />} /></Routes>
  </MemoryRouter>
</QueryClientProvider>);

test("没有发布时提示先跑同步，不报错", async () => {
  mockApi(meta({ published: false, built_at: null, as_of_date: null }));
  renderPage();
  expect(await screen.findByText("还没有数据，请先在任务中心运行领星 WFS 货件、发货单同步")).toBeInTheDocument();
});

test("来源没接入时写明，计算失败时说明显示的是上一份", async () => {
  mockApi(meta({ last_failure: { built_at: "2026-10-20T05:00:00Z", error_code: "WFS_BOARD_BUILD_FAILED" } }), { shipments: [shipment] });
  renderPage();
  expect(await screen.findByText(/沃尔玛.*未接入/)).toBeInTheDocument();
  expect(screen.getByText(/页面显示的是上一份结果/)).toBeInTheDocument();
});

test("货件行显示到仓日和类型，点行打开明细", async () => {
  const urls = mockApi(meta(), { shipments: [shipment] });
  renderPage();
  fireEvent.click(await screen.findByText("TESTSHIP0001"));
  expect(await screen.findByText("货件 TESTSHIP0001")).toBeInTheDocument();
  expect(await screen.findByText(/领星预计到货/)).toBeInTheDocument();
  expect(urls.some((u) => u.endsWith("/api/pmc/wfs/shipments/9900000001/TESTSHIP0001"))).toBe(true);
  expect(screen.getAllByText("类型待确认").length).toBeGreaterThan(0);
});

test("从创建记录跳过来时带上货件号搜索", async () => {
  const urls = mockApi(meta(), { shipments: [shipment] });
  renderPage(boardLink("TESTSHIP0001"));
  await screen.findByText("TESTSHIP0001");
  expect(urls.some((u) => u.includes("/api/pmc/wfs/shipments?") && u.includes("keyword=TESTSHIP0001"))).toBe(true);
  expect(urls.every((u) => !u.includes("show_cancelled=true") && !u.includes("show_test=true"))).toBe(true);
});

test("切到产品视角按分段显示", async () => {
  const urls = mockApi(meta(), { shipments: [shipment], products: [product] });
  renderPage();
  await screen.findByText("TESTSHIP0001");
  fireEvent.click(screen.getByText("产品"));
  expect(await screen.findByText("TEST-MSKU / TEST-SKU")).toBeInTheDocument();
  expect(screen.getAllByText("16～30 天").length).toBeGreaterThan(0);
  expect(urls.some((u) => u.includes("/api/pmc/wfs/products?"))).toBe(true);
});

test("看板权限走角色：管理员 * 或勾了查看权限才有跳转链接", () => {
  expect(canViewBoard(["*"])).toBe(true);
  expect(canViewBoard(["page:pmc:wfs-shipment-board:view"])).toBe(true);
  expect(canViewBoard(["page:pmc:wfs-pending-packing:view"])).toBe(false);
  expect(canViewBoard()).toBe(false);
  expect(boardLink("TESTSHIP0001", "9900000001")).toBe("/pmc/wfs/shipments?store_id=9900000001&shipment=TESTSHIP0001");
  expect(boardLink("TESTSHIP0001")).toBe("/pmc/wfs/shipments?shipment=TESTSHIP0001");
});
