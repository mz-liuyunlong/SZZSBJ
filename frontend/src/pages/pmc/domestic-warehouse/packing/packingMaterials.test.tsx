// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Form } from "antd";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import PackingMaterialsDrawer from "./PackingMaterialsDrawer";
import PackingWarehouseBoxForm from "./PackingWarehouseBoxForm";
import { bagsPerBox, estimateMaterialFee, type PackingMaterial } from "./packingMaterialsApi";
import type { PackingWarehouseRow } from "./packingWarehouseTypes";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn(), BackendRequestError: class extends Error {} }));

const material = (id: string, kind: "carton" | "bag", spec: string, price: string | null, active = true): PackingMaterial => ({
  id, kind, spec, length_cm: "1", width_cm: "1", height_cm: kind === "carton" ? "1" : null, color: kind === "bag" ? "灰黑色" : null,
  is_active: active, sort_no: 10, current_price: price, current_effective_from: price ? "2026-10-28" : null, prices: [], updated_by: "m", updated_at: "2026-11-04T00:00:00Z",
});
const data = (canManage: boolean) => ({
  materials: [material("c1", "carton", "42×32×35", "5.5"), material("c2", "carton", "54×40×35", "6.5", false), material("b1", "bag", "25×35", "0.125")],
  labor_rates: [{ month: "2026-09", unit_price: "0.6250", reason: "测试月价", created_by: "migration", created_at: "2026-11-04T00:00:00Z" }],
  labor_current: { month: "2026-11", unit_price: "0.6250", rate_month: "2026-09", estimated: true }, can_manage: canManage,
});

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(() => { cleanup(); vi.mocked(backendRequest).mockReset(); });

const mount = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><PackingMaterialsDrawer open scope="u" onClose={vi.fn()} /></QueryClientProvider>);

test("material fee estimate: carton per box, one bag per unit", () => {
  const byId = new Map([material("c1", "carton", "42×32×35", "5.5"), material("b1", "bag", "25×35", "0.125")].map((m) => [m.id, m]));
  const fee = estimateMaterialFee([
    // a stale stored bag count (2) is ignored: bags per box = units per box = 20
    { packaging_mode: "original", bag_material_id: "b1", bags_per_box: 2, boxes: 3, units_per_box: 20, gross_weight_kg: 1 },
    { packaging_mode: "replaced", carton_material_id: "c1", boxes: 2, units_per_box: 30, gross_weight_kg: 1 },
  ], byId);
  expect(fee).toBeCloseTo(0.125 * 20 * 3 + 5.5 * 2, 6);
  expect(bagsPerBox({ bag_material_id: "b1", units_per_box: 150 })).toBe(150);
  expect(bagsPerBox({ bag_material_id: null, units_per_box: 150 })).toBe(0);
  expect(estimateMaterialFee([{ packaging_mode: "replaced", carton_material_id: "missing", boxes: 1, units_per_box: 1, gross_weight_kg: 1 }], byId)).toBeNull();
});

test("read-only viewers see the list without edit buttons", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: data(false) } as never);
  mount();
  expect(await screen.findByText("42×32×35")).toBeInTheDocument();
  expect(screen.getByText("已停用")).toBeInTheDocument();
  expect(screen.getByText(/只读/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "新增纸箱" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^改\s*价$/ })).not.toBeInTheDocument();
  expect(vi.mocked(backendRequest).mock.calls[0][0]).toBe("/api/pmc/domestic/packing-warehouse/materials");
});

test("price history and effective date are not shown: price only, no expand control", async () => {
  const withHistory = data(true);
  withHistory.materials = withHistory.materials.map((m) => ({ ...m, prices: [{ unit_price: "0.125", effective_from: "2026-10-28", reason: "测试单价来源", created_by: "migration", created_at: "2026-11-04T00:00:00Z" }] }));
  vi.mocked(backendRequest).mockResolvedValue({ data: withHistory } as never);
  mount();
  expect(await screen.findByText("42×32×35")).toBeInTheDocument();
  expect(document.querySelector(".ant-table-row-expand-icon")).toBeNull();
  expect(screen.queryByText("测试单价来源")).not.toBeInTheDocument();
  expect(screen.queryByText(/自 2026-10-28/)).not.toBeInTheDocument();
});

test("managers can disable a material and see the estimated monthly price", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: data(true) } as never);
  mount();
  expect(await screen.findByRole("button", { name: "新增纸箱" })).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: /^停\s*用$/ })[0]);
  await vi.waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([url]) => url === "/api/pmc/domestic/packing-warehouse/materials/c1/active")).toBe(true));
  fireEvent.click(screen.getByRole("tab", { name: "打包单价" }));
  expect(await screen.findByText(/预估，沿用 2026-09/)).toBeInTheDocument();
});

function BoxFormHarness() {
  const [form] = Form.useForm();
  const row = { approved_quantity: 12, box_set: null } as unknown as PackingWarehouseRow;
  return <Form form={form} initialValues={{ lines: [{ packaging_mode: "replaced", carton_material_id: "c1", bag_material_id: "b1", bags_per_box: 1, boxes: 1, units_per_box: 12, gross_weight_kg: 1 }] }}>
    <PackingWarehouseBoxForm row={row} form={form} scope="u" hideReason /></Form>;
}

test("bags per box follows units per box and cannot be typed", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: data(false) } as never);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><BoxFormHarness /></QueryClientProvider>);
  const bags = screen.getByLabelText("第1行每箱袋数");
  expect(bags).toHaveValue("12");
  expect(bags).toBeDisabled();
  expect(await screen.findByText(/本单包材费预估：¥7\.00/)).toBeInTheDocument(); // 5.5 + 0.125 × 12 = 7
  fireEvent.change(screen.getAllByRole("spinbutton")[1], { target: { value: "150" } });
  await vi.waitFor(() => expect(screen.getByLabelText("第1行每箱袋数")).toHaveValue("150"));
  expect(screen.getByText(/本单包材费预估：¥24\.25/)).toBeInTheDocument(); // 5.5 + 0.125 × 150 = 24.25
});

function OriginalBoxHarness({ carton }: { carton: PackingWarehouseRow["lingxing_carton"] }) {
  const [form] = Form.useForm();
  const row = { approved_quantity: 50, box_set: null, lingxing_carton: carton } as unknown as PackingWarehouseRow;
  return <Form form={form} initialValues={{ lines: [{ boxes: 1, bags_per_box: 0, units_per_box: 50 }] }}>
    <PackingWarehouseBoxForm row={row} form={form} scope="u" hideReason /></Form>;
}

test("choosing 原箱 fills the empty fields from the Lingxing carton spec and keeps what is typed", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: data(false) } as never);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OriginalBoxHarness carton={{ length_cm: "51.0000", width_cm: "36.0000", height_cm: "35.0000", units_per_box: 40, gross_weight_kg: "11.9000" }} /></QueryClientProvider>);
  fireEvent.click(screen.getByText("原箱"));
  expect(await screen.findByDisplayValue("51.0000")).toBeInTheDocument();
  expect(screen.getByDisplayValue("36.0000")).toBeInTheDocument();
  expect(screen.getByDisplayValue("35.0000")).toBeInTheDocument();
  expect(screen.getByDisplayValue("11.9000")).toBeInTheDocument();
  expect(screen.getByDisplayValue("50")).toBeInTheDocument(); // units per box already filled: not replaced by 40
  expect(screen.getByText(/领星外箱规格：51\.00×36\.00×35\.00 cm，每箱 40 件，毛重 11\.90 kg/)).toBeInTheDocument();
});

test("without a Lingxing carton spec 原箱 asks for manual entry", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: data(false) } as never);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OriginalBoxHarness carton={null} /></QueryClientProvider>);
  fireEvent.click(screen.getByText("原箱"));
  expect(await screen.findByText(/领星产品管理里没有这个 SKU 的外箱规格，请手填/)).toBeInTheDocument();
  expect(screen.queryByDisplayValue("51.0000")).not.toBeInTheDocument();
});

test("out-of-range or zero Lingxing values are shown as — and not filled in (#434 review P2-1)", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: data(false) } as never);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OriginalBoxHarness carton={{ length_cm: "0.0000", width_cm: "36.0000", height_cm: "500", units_per_box: 40, gross_weight_kg: "0" }} /></QueryClientProvider>);
  fireEvent.click(screen.getByText("原箱"));
  expect(await screen.findByDisplayValue("36.0000")).toBeInTheDocument();
  expect(screen.queryByDisplayValue("0.0000")).not.toBeInTheDocument();
  expect(screen.queryByDisplayValue("500.0000")).not.toBeInTheDocument();
  expect(screen.getByText(/领星外箱规格：—×36\.00×— cm，每箱 40 件，毛重 — kg/)).toBeInTheDocument();
});
