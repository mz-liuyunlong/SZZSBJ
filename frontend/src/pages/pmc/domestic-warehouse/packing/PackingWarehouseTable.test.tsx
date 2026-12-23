// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import PackingWarehouseTable from "./PackingWarehouseTable";
import { packingWarehouseFields, type PackingWarehouseRow } from "./packingWarehouseTypes";

function row(overrides: Partial<PackingWarehouseRow> = {}): PackingWarehouseRow {
  return {
    id: "o1",
    source_account_ref: "primary",
    version: 1,
    pk: "PK991026001",
    is_test: true,
    approved_at: "2026-10-26T00:00:00Z",
    approved_date: "2026-10-26",
    inbound_order_sn: "IB991026001",
    inbound_date: "2026-10-26",
    arrival_date: "2026-10-26",
    arrival_status: "inbound_date",
    warehouse_days: 1,
    received_dates: [],
    receipt_order_sns: [],
    purchase_order_sns: [],
    sku: "TT01280",
    product_name: null,
    store_id: "1",
    store_name: "店铺",
    item_id: null,
    gtin: null,
    msku: null,
    approved_quantity: 1,
    stock_balance: 1,
    balance_publication_id: null,
    balance_observed_at: null,
    status: "todo",
    packing_days: 1,
    customs_value: false,
    customs_src: "default",
    product_requirement: { state: "complete", version: "v", source_snapshot_id: null, package: null, reason: null },
    box_set: null,
    current_note: null,
    can_complete: false,
    completion_blocked_reasons: [],
    shipment_status: "not_connected",
    boxspec_sync_status: "not_connected",
    ...overrides,
  };
}

const base = {
  columnKeys: packingWarehouseFields.map(({ key }) => key) as string[],
  pagination: { page: 1, pageSize: 20 },
  widths: {},
  sort: "approved_desc" as const,
  total: 1,
  loading: false,
  busy: false,
  onAction: vi.fn(),
  onPagination: vi.fn(),
  onResize: vi.fn(),
  onSort: vi.fn(),
};

beforeEach(() => {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
});

afterEach(cleanup);

test("item column shows one item id link and msku without duplicating the id", () => {
  render(
    <PackingWarehouseTable
      {...base}
      rows={[row({ item_id: "20900000010", msku: "TT00364-1A" })]}
      can={() => true}
      onCustomsChange={vi.fn()}
    />,
  );
  expect(screen.getAllByText("20900000010")).toHaveLength(1);
  expect(screen.getByText("TT00364-1A")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "复制商品ID：20900000010" })).toBeInTheDocument();
});

test("customs column switches in place and the action button is gone", () => {
  const onCustomsChange = vi.fn();
  render(<PackingWarehouseTable {...base} rows={[row({ draft_nos: ["CG991017-039"] })]} can={() => true} onCustomsChange={onCustomsChange} />);

  expect(screen.getByRole("columnheader", { name: /草稿号/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "复制草稿号：CG991017-039" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "改报关" })).not.toBeInTheDocument();
  expect(screen.queryByText("默认")).not.toBeInTheDocument();
  expect(screen.queryByText("人工")).not.toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole("combobox", { name: /是否报关 PK991026001/ }));
  fireEvent.click(screen.getByText("报关"));
  expect(onCustomsChange).toHaveBeenCalledWith(expect.objectContaining({ id: "o1" }), true);

  fireEvent.mouseDown(screen.getByRole("combobox", { name: /是否报关 PK991026001/ }));
  fireEvent.click(screen.getByText("未知"));
  expect(onCustomsChange).toHaveBeenCalledWith(expect.objectContaining({ id: "o1" }), null);
});

test("customs column stays read-only without the customs permission", () => {
  render(<PackingWarehouseTable {...base} rows={[row()]} can={(kind) => kind !== "customs"} onCustomsChange={vi.fn()} />);

  expect(screen.queryByRole("button", { name: "改报关" })).not.toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: /是否报关 PK991026001/ })).toBeDisabled();
});

test("packing fee column shows the total, an estimate tag, and — for boxes saved before the materials list", () => {
  const fee = { total: "86.75", material_fee: "11.7500", labor_fee: "75.0000", packed_units: 120, labor_unit_price: "0.6250", labor_month: "2026-11", labor_rate_month: "2026-09", labor_estimated: true, priced_on: "2026-11-10", final: true, missing: [] };
  render(<PackingWarehouseTable {...base} rows={[row({ id: "o1", packing_fee: fee }), row({ id: "o2", pk: "PK2", packing_fee: { ...fee, total: null, missing: ["LEGACY_BOXES"] } })]} can={() => true} onCustomsChange={vi.fn()} />);
  expect(screen.getByRole("columnheader", { name: /打包费/ })).toBeInTheDocument();
  expect(screen.getByText("¥86.75")).toBeInTheDocument();
  expect(screen.getByText("预估")).toBeInTheDocument();
  expect(screen.getAllByText("—").length).toBeGreaterThan(0);
});

test("box lines name 原箱 / 换箱 and the bag", () => {
  const lines = [
    { id: "l1", line_no: 1, box_type: "carton", packaging_mode: "replaced" as const, carton_material_id: "c", bag_material_id: "b", bags_per_box: 2, boxes: 2, units_per_box: 30, gross_weight_kg: "3", length_cm: "42.0000", width_cm: "32.0000", height_cm: "35.0000" },
    { id: "l2", line_no: 2, box_type: "A", boxes: 1, units_per_box: 5, gross_weight_kg: "2", length_cm: "58", width_cm: "40", height_cm: "45" },
  ];
  const box_set = { id: "s", version: 1, total_qty: 65, variance_qty: 0, variance_reason: null, lines, completed_at: null, completed_by: null, package_snapshot: null };
  render(<PackingWarehouseTable {...base} materialSpecs={{ b: "25×35" }} rows={[row({ box_set })]} can={() => true} onCustomsChange={vi.fn()} />);
  expect(screen.getByText("换箱 42.00×32.00×35.00 2×30件 · 3.00kg/箱 · 袋 25×35×2/箱")).toBeInTheDocument();
  expect(screen.getByText("A箱 1×5件 · 2.00kg/箱")).toBeInTheDocument();
});

const legacyLine = { id: "l", line_no: 1, box_type: "A", boxes: 1, units_per_box: 1, gross_weight_kg: "1", length_cm: "58", width_cm: "40", height_cm: "45" };
const legacySet = (completed_at: string | null) => ({ id: "s", version: 1, total_qty: 1, variance_qty: 0, variance_reason: null, lines: [legacyLine], completed_at, completed_by: completed_at ? "wh" : null, package_snapshot: null });

test("completed boxes saved before the materials list cannot be changed", () => {
  const onAction = vi.fn();
  render(<PackingWarehouseTable {...base} rows={[row({ status: "packed", box_set: legacySet("2026-11-01T02:00:00Z") })]} can={() => true} onCustomsChange={vi.fn()} onAction={onAction} />);
  const buttons = screen.getAllByRole("button", { name: /改\s*装\s*箱/ });
  expect(buttons).toHaveLength(1);
  expect(buttons[0]).toBeDisabled();
  fireEvent.click(buttons[0]);
  expect(onAction).not.toHaveBeenCalled();
});

test("a legacy draft can still be re-filled in the new format", () => {
  const onAction = vi.fn();
  const draft = row({ status: "todo", box_set: legacySet(null) });
  render(<PackingWarehouseTable {...base} rows={[draft]} can={() => true} onCustomsChange={vi.fn()} onAction={onAction} />);
  const button = screen.getByRole("button", { name: /改\s*装\s*箱/ });
  expect(button).toBeEnabled();
  fireEvent.click(button);
  expect(onAction).toHaveBeenCalledWith(draft, "boxes");
});

test("quantity column shows the approved quantity and the packed quantity when different", () => {
  render(<PackingWarehouseTable {...base} rows={[
    row({ id: "q1", pk: "PK991212001", approved_quantity: 50 }),
    row({ id: "q2", pk: "PK991212002", approved_quantity: 300, box_set: { id: "b", version: 1, total_qty: 280, variance_qty: -20, variance_reason: null, lines: [], completed_at: null, completed_by: null, package_snapshot: null } }),
  ]} can={() => true} onCustomsChange={vi.fn()} />);
  expect(screen.getByRole("columnheader", { name: /数量/ })).toBeInTheDocument();
  expect(screen.getByText("50 件")).toBeInTheDocument();
  expect(screen.getByText("300 件")).toBeInTheDocument();
  expect(screen.getByText("已装 280 件")).toBeInTheDocument();
});

test("product label button follows label_ready and the labels column shows the open count", () => {
  const onLabel = vi.fn();
  render(
    <PackingWarehouseTable
      {...base}
      total={2}
      rows={[
        row({ id: "ok", pk: "PK-LABEL-OK", gtin: "00614141000036", msku: "TEST-1A", label_ready: true, label_open_count: 2, label_last_opened_by: "仓库" }),
        row({ id: "bad", pk: "PK-LABEL-BAD", label_ready: false, label_block_reason: "PACKING_LABEL_GTIN_MISSING" }),
      ]}
      can={() => true}
      onCustomsChange={vi.fn()}
      onPrint={vi.fn()}
      onLabel={onLabel}
    />,
  );
  const buttons = screen.getAllByRole("button", { name: "产品标签" });
  expect(buttons).toHaveLength(2);
  expect(buttons[0]).toBeEnabled();
  expect(buttons[1]).toBeDisabled();
  fireEvent.click(buttons[0]);
  expect(onLabel).toHaveBeenCalledWith(expect.objectContaining({ id: "ok" }));
  expect(screen.getByText("打开 2 次")).toBeInTheDocument();
  expect(screen.getByText("不能出标签")).toBeInTheDocument();
});

test("单品包装和毛重保留两位小数，优先显示装箱快照", () => {
  const values = { length_cm: "12.3450", width_cm: 8, height_cm: "4.1000", gross_weight_g: "1234.5678" };
  const product_requirement = { ...row().product_requirement, package: values };
  const box_set = { ...legacySet(null), package_snapshot: { values: { ...values, gross_weight_g: 99.9 } } };
  const rows = [row({ product_requirement }), row({ id: "o2", product_requirement, box_set })];
  render(<PackingWarehouseTable {...base} rows={rows} can={() => true} onCustomsChange={vi.fn()} />);

  expect(screen.getByText("12.35×8.00×4.10 cm毛重 1234.57 g")).toBeInTheDocument();
  expect(screen.getByText("12.35×8.00×4.10 cm毛重 99.90 g")).toBeInTheDocument();
  expect(values.gross_weight_g).toBe("1234.5678");
});
