// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import PackingWarehouseSummaryCards from "./PackingWarehouseSummaryCards";
import { activePackingWarehouseCard, readPackingWarehouseColumns, writePackingWarehouseColumns } from "./packingWarehouseColumns";
import { initialPackingWarehouseFilters, packingWarehouseFields } from "./packingWarehouseTypes";

beforeEach(() => {
  window.localStorage.clear();
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(cleanup);

test("received date, purchase no and customs are hidden by default", () => {
  const keys = readPackingWarehouseColumns("u1");
  expect(keys).not.toContain("received");
  expect(keys).not.toContain("purchase");
  expect(keys).not.toContain("customs");
  expect(keys).toContain("quantity"); // 中台 2026-12-12：默认显示待打包数量
  expect(keys[0]).toBe("number");
  expect(keys[keys.length - 1]).toBe("actions");
});

test("saved columns keep number first and actions last and drop unknown keys", () => {
  writePackingWarehouseColumns("u2", ["actions", "customs", "gone", "number"]);
  expect(readPackingWarehouseColumns("u2")).toEqual(["number", "customs", "actions"]);
});

test("removed columns and renamed titles", () => {
  const titles = packingWarehouseFields.map(({ title }) => title);
  expect(titles).toContain("到仓日期");
  expect(titles).toContain("打包天数");
  expect(titles.join()).not.toMatch(/审批 \/ 装箱 \/ 余额|入库日|在仓天数/);
});

test("summary cards show counts and report the clicked card", () => {
  const onCardClick = vi.fn();
  render(<PackingWarehouseSummaryCards summary={{ todo: 3, packed: 2, overpack_blocked: 1, unpacked_pending: 0 }}
    active={activePackingWarehouseCard(initialPackingWarehouseFilters())} onCardClick={onCardClick} />);
  expect(screen.getByText("待打包")).toBeInTheDocument();
  fireEvent.click(screen.getByText("超发待补入库"));
  expect(onCardClick).toHaveBeenCalledWith("overpack");
});
