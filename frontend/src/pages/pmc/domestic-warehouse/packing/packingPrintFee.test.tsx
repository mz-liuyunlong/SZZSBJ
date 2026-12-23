// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import PackingFeeHistory from "./PackingFeeHistory";
import PackingFeePanel from "./PackingFeePanel";
import PackingUnpricedReminder from "./PackingUnpricedReminder";
import PackingMaterialsDrawer from "./PackingMaterialsDrawer";
import PackingPrintSheet, { PackingPrintPage } from "./PackingPrintSheet";
import type { FeeList, FeeRow } from "./packingFeeApi";
import type { PackingWarehouseRow } from "./packingWarehouseTypes";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn(), BackendRequestError: class extends Error {} }));

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(() => { cleanup(); vi.mocked(backendRequest).mockReset(); });

const order = (overrides: Partial<PackingWarehouseRow> = {}) => ({
  id: "o1", pk: "PKDEMO-04", version: 3, sku: "TT00236", product_name: "测试商品（10pcs）", store_id: "001", store_name: "测试店",
  item_id: "11111111111", msku: "TT00236-1A", gtin: "00000000000000", approved_quantity: 12, approved_date: "2026-11-03", arrival_date: "2026-10-22",
  inbound_order_sn: "IB990000000001", purchase_order_sns: ["PO990000000001"], draft_nos: ["CG-9900-01"], customs_value: false, status: "packed",
  current_note: null, product_image_url: "https://img.example/yc.jpg", print_count: 1, box_set: null, ...overrides,
}) as unknown as PackingWarehouseRow;
const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });

test("template v2: system fields, 5 hand-filled box rows, barcode reviewer without date, default packing instructions", () => {
  render(<PackingPrintPage row={order()} printedAt={new Date(2026, 10, 5, 14, 20)} count={2} />);
  expect(screen.getByRole("heading", { name: "打包单 PKDEMO-04" })).toBeInTheDocument();
  expect(screen.getByText(/打印时间 2026-11-05 14:20 · 第 2 次打印/)).toBeInTheDocument();
  expect(screen.getByText("00000000000000")).toBeInTheDocument();
  expect(screen.getByAltText("TT00236 产品图")).toHaveAttribute("src", "https://img.example/yc.jpg");
  expect(screen.getByText("测试店（001）")).toBeInTheDocument();
  const pack = screen.getByText("装箱明细（仓库手填，尾箱单独一行）").parentElement!;
  expect(within(pack).getAllByText(/原箱/)).toHaveLength(5);
  expect(within(pack).queryByText(/小计/)).not.toBeInTheDocument();
  expect(within(pack).getByText("快递袋数量（个）")).toBeInTheDocument();
  expect(screen.getByText("单品贴 60×40 标签，有包装直接贴标，裸装需套快递袋后贴标。每个外箱需贴 SKU 标签。")).toBeInTheDocument();
  const barcode = screen.getByText("条码审核员：").closest("td")!;
  expect(within(barcode).queryByText(/日期/)).not.toBeInTheDocument();
  expect(screen.getByText(/复查员：/).textContent).toContain("日期：");
  expect(screen.getByText(/拉货员：/).textContent).not.toContain("日期");
});

test("批量打印逐单保留已有备注，纯空白时才补默认说明", () => {
  const note = { category: "other" as const, category_label: "其他", text: "单独装箱", resolved: false, actor_uid: "u1", updated_at: "2026-12-23" };
  const rows = [order({ current_note: note }), order({ id: "o2", pk: "PKDEMO-06", current_note: { ...note, text: "  " } })];
  render(<PackingPrintSheet rows={rows} onClose={vi.fn()} onPrinted={vi.fn()} />);
  const [custom, fallback] = screen.getAllByRole("region");
  expect(within(custom).getByText("单独装箱")).toBeInTheDocument();
  expect(within(custom).queryByText(/单品贴 60×40/)).not.toBeInTheDocument();
  expect(within(fallback).getByText(/单品贴 60×40/)).toBeInTheDocument();
});

test("print records the count first, then opens the print dialog", async () => {
  const print = vi.spyOn(window, "print").mockImplementation(() => undefined);
  vi.mocked(backendRequest).mockResolvedValue({ data: { batch_id: "b", items: [{ order_id: "o1", print_count: 2, last_printed_at: null, last_printed_by: "张三" }, { order_id: "o2", print_count: 1, last_printed_at: null, last_printed_by: "张三" }] } } as never);
  const onPrinted = vi.fn();
  render(<PackingPrintSheet rows={[order(), order({ id: "o2", pk: "PKDEMO-06", print_count: 0 })]} onClose={vi.fn()} onPrinted={onPrinted} />);
  expect(screen.getAllByRole("region")).toHaveLength(2); // one page per order
  fireEvent.click(screen.getByRole("button", { name: /^打\s*印$/ }));
  await vi.waitFor(() => expect(print).toHaveBeenCalledTimes(1));
  const [url, init] = vi.mocked(backendRequest).mock.calls[0];
  expect(url).toBe("/api/pmc/domestic/packing-warehouse/print-logs");
  expect(JSON.parse(String(init?.body))).toEqual({ order_ids: ["o1", "o2"] });
  expect(onPrinted).toHaveBeenCalled();
  expect(screen.getByText(/第 2 次打印/)).toBeInTheDocument();
  print.mockRestore();
});

const feeRow = (overrides: Partial<FeeRow> = {}): FeeRow => ({
  order_id: "o1", source_account_ref: "a", pk: "PKDEMO-04", sku: "SKU-0", product_name: null, store_id: "1", store_name: "店", completed_at: "2026-11-05T02:00:00Z",
  completed_date: "2026-11-05", box_set_version: 3, boxes: 2, packed_units: 12, lines: [], labor_unit_price: "0.50", labor_rate_month: "2026-09", labor_estimated: true,
  priced_on: "2026-11-05", missing: [], system: { material_fee: "12.25", labor_fee: "6.00", total: "18.25" }, reviewed: { material_fee: "12.25", labor_fee: "6.00", total: "18.25" },
  frozen: false, adjusted: false, adjusted_material_fee: null, adjusted_labor_fee: null, adjust_reason: null, note: null, state: "pending", stale: false,
  reviewed_by: null, reviewed_at: null, updated_by: null, can_approve: false, approve_blocked: ["LABOR_RATE_ESTIMATED"], ...overrides,
});
const feeList = (canEdit: boolean, canReview: boolean, items = [feeRow()]): FeeList => ({
  month: "2026-11", items, total: items.length, can_edit: canEdit, can_review: canReview,
  summary: { orders: 1, packed_units: 12, system_total: "18.25", reviewed_total: "18.25", pending: 1, approved: 0, unpriced: 0, adjusted: 0, estimated_blocked: 1 },
});

test("fee tab is read-only without edit / review grants", async () => {
  vi.mocked(backendRequest).mockImplementation(async (url) => (String(url).includes("/filter-options") ? { data: { stores: [] } } : { data: feeList(false, false) }) as never);
  render(<QueryClientProvider client={client()}><PackingFeePanel scope="u" /></QueryClientProvider>);
  expect(await screen.findByText("PKDEMO-04")).toBeInTheDocument();
  expect(screen.getByText(/只读：修改、审核打包费需要单独授权/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^修\s*改$/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^通\s*过$/ })).not.toBeInTheDocument();
  expect(vi.mocked(backendRequest).mock.calls.some(([url]) => /\/fees\?month=\d{4}-\d{2}/.test(String(url)))).toBe(true);
});

test("editing needs a reason and sends only the reviewed amounts", async () => {
  vi.mocked(backendRequest).mockImplementation(async (url) => (String(url).includes("/edit") ? { data: feeRow() } : String(url).includes("/filter-options") ? { data: { stores: [] } } : { data: feeList(true, true) }) as never);
  render(<QueryClientProvider client={client()}><PackingFeePanel scope="u" /></QueryClientProvider>);
  expect(await screen.findByText("PKDEMO-04")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^通\s*过$/ })).toBeDisabled(); // estimated labor rate blocks approval
  expect(screen.getByText("打包单价为预估，需先填本月单价或改人工费")).toBeInTheDocument(); // 灰色原因直接写出来
  expect(screen.getByText(/1 张单的打包单价是预估/)).toBeInTheDocument();
  expect(screen.queryByText(/退\s*回/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /^修\s*改$/ }));
  fireEvent.change(await screen.findByLabelText("审核后人工费（元）"), { target: { value: "7.2" } });
  fireEvent.click(screen.getByRole("button", { name: /^保\s*存$/ }));
  expect(await screen.findByText("请填写修改原因（至少 2 个字）")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("修改原因"), { target: { value: "先按 0.60/件 结" } });
  fireEvent.click(screen.getByRole("button", { name: /^保\s*存$/ }));
  await vi.waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([url]) => String(url).endsWith("/fees/o1/edit"))).toBe(true));
  const call = vi.mocked(backendRequest).mock.calls.find(([url]) => String(url).endsWith("/fees/o1/edit"))!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ box_set_version: 3, adjusted_material_fee: null, adjusted_labor_fee: 7.2, note: null, reason: "先按 0.60/件 结" });
});

test("materials list shows source, adder and 未设单价", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: {
    materials: [
      { id: "c9", kind: "carton", spec: "47×24×20", length_cm: "47", width_cm: "24", height_cm: "20", color: null, is_active: true, sort_no: 160, current_price: null, current_effective_from: null, prices: [], updated_by: "7", updated_at: "2026-11-05T00:00:00Z",
        source: "warehouse_custom", created_by: "7", created_by_name: "李四", created_at: "2026-11-05T03:00:00Z", created_from_order_pk: "PKDEMO-01", price_missing: true },
      { id: "c1", kind: "carton", spec: "42×32×35", length_cm: "42", width_cm: "32", height_cm: "35", color: null, is_active: true, sort_no: 10, current_price: "5.50", current_effective_from: "2026-10-28", prices: [], updated_by: "m", updated_at: "2026-11-04T00:00:00Z",
        source: "catalog", created_by: "migration:20261204_0108", created_by_name: "系统初始", created_at: "2026-11-04T00:00:00Z", created_from_order_pk: null, price_missing: false },
    ],
    labor_rates: [], labor_current: { month: "2026-11", unit_price: null, rate_month: null, estimated: true }, can_manage: true, can_create_custom: true,
  } } as never);
  render(<QueryClientProvider client={client()}><PackingMaterialsDrawer open scope="u" onClose={vi.fn()} /></QueryClientProvider>);
  expect(await screen.findByText("47×24×20")).toBeInTheDocument();
  expect(screen.getAllByText("仓库新增")).toHaveLength(1); // 只剩来源标签，「仓库新增」筛选已去掉
  expect(screen.getByText(/李四 · PKDEMO-01 · 2026-11-05/)).toBeInTheDocument();
  expect(screen.getAllByText("未设单价").length).toBeGreaterThan(0);
  expect(screen.getByRole("button", { name: /^设单价$/ })).toBeInTheDocument();
  fireEvent.click(screen.getByText(/^未设单价（1）$/));
  expect(screen.queryByText("42×32×35")).not.toBeInTheDocument();
});

test("修改记录 lists each changed field with old and new values", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: { items: [
    { id: "e2", action: "approve", before: { state: "pending", adjusted_material_fee: null, adjusted_labor_fee: "5.00", note: null }, after: { state: "approved", reviewed: { material_fee: "12.25", labor_fee: "5.00", total: "17.25" } }, reason: null, actor: "8", actor_name: "王五", created_at: "2026-11-05T08:00:00Z" },
    { id: "e1", action: "edit", before: { state: "pending", adjusted_material_fee: null, adjusted_labor_fee: null, note: null }, after: { state: "pending", adjusted_material_fee: null, adjusted_labor_fee: "5.00", note: "按0.6结" }, reason: "先按 0.60/件 结", actor: "7", actor_name: "李四", created_at: "2026-11-05T07:00:00Z" },
  ] } } as never);
  render(<QueryClientProvider client={client()}><PackingFeeHistory row={feeRow()} onClose={vi.fn()} /></QueryClientProvider>);
  const edit = (await screen.findByText("审核后人工费")).closest("tr")!;
  expect(within(edit).getByText("沿用系统金额")).toBeInTheDocument();
  expect(within(edit).getByText("¥5.00")).toBeInTheDocument();
  expect(screen.getByText("先按 0.60/件 结")).toBeInTheDocument();
  expect(screen.getByText("李四")).toBeInTheDocument();
  expect(screen.getByText("备注").closest("tr")).toHaveTextContent("按0.6结");
  expect(screen.getByText("冻结金额").closest("tr")).toHaveTextContent("¥17.25");
  expect(screen.getByText("审核状态").closest("tr")).toHaveTextContent("已审核");
});

test("未设单价 reminder shows daily until dismissed for today", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: { total: 1, items: [{ id: "c9", kind: "carton", spec: "47×24×20", source: "warehouse_custom", created_by_name: "李四", created_at: "2026-11-03T03:00:00Z", created_from_order_pk: "PKDEMO-01", days_waiting: 2, orders: 1 }] } } as never);
  const onOpen = vi.fn();
  window.localStorage.removeItem("domestic-packing:unpriced-reminder:u");
  render(<QueryClientProvider client={client()}><PackingUnpricedReminder scope="u" onOpen={onOpen} /></QueryClientProvider>);
  expect(await screen.findByText(/有 1 个耗材规格还没设单价（最早的已等 2 天）/)).toBeInTheDocument();
  expect(screen.getByText(/纸箱 47×24×20（李四 · PKDEMO-01）/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /去设单价/ }));
  expect(onOpen).toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /close/i }));
  expect(screen.queryByText(/还没设单价/)).not.toBeInTheDocument();
  expect(window.localStorage.getItem("domestic-packing:unpriced-reminder:u")).toMatch(/^\d{4}-\d{2}-\d{2}$/);
});
