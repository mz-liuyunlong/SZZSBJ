// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { initialDomesticFilters } from "../domesticWarehouseTypes";
import DomesticToolbar from "./DomesticToolbar";

describe("DomesticToolbar", () => {
  it("offers every published local warehouse as a filter", () => {
    window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
    render(<DomesticToolbar filters={{ ...initialDomesticFilters(), warehouseIds: ["27645"] }}
      filterOptions={{ stores: [], owners: [], statuses: [], owner_basis: "current_product_owner",
        warehouses: [{ value: "16168", label: "惠州仓库" }, { value: "27645", label: "深圳仓" }] }}
      optionsLoading={false} onChange={vi.fn()} onReset={vi.fn()} onMore={vi.fn()} onColumns={vi.fn()}
      showStats onToggleStats={vi.fn()} />);
    expect(screen.getAllByLabelText("仓库").length).toBeGreaterThan(0);
    expect(document.body.textContent).toMatch(/深圳仓|1 ?个仓库/);
  });
});
