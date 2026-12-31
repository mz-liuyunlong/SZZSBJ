import { describe, expect, it } from "vitest";
import { wfsFeeAlertRows } from "@/pages/warehouse/wfsFeeAlertMockData";
import {
  createWfsFeeAlertInitialFilters,
  createWfsFeeAlertFiltersFromSearch,
  defaultWfsDetectionWindow,
  filterWfsFeeAlertRows,
  getPendingWfsAmount,
  getWfsFeeAlertSummary,
  wfsFeeAlertColumnFields,
  fixedWfsFeeAlertColumnKeys,
} from "@/pages/warehouse/wfsFeeAlertTypes";

describe("wfsFeeAlertTypes", () => {
  it("builds the default T-2 60-day window from Los Angeles business time", () => {
    expect(defaultWfsDetectionWindow(new Date("2026-10-20T06:30:00Z"))).toEqual([
      "2026-08-19",
      "2026-10-17",
    ]);
  });
  it("combines SKU and MSKU into one fixed table column", () => {
    const keys = wfsFeeAlertColumnFields.map((field) => field.key);
    expect(keys.slice(0, 3)).toEqual([
      "image",
      "productIdName",
      "skuMsku",
    ]);
    expect(keys).not.toContain("sku");
    expect(keys).not.toContain("msku");
    expect(fixedWfsFeeAlertColumnKeys).toEqual(["image", "productIdName", "skuMsku"]);
  });

  it("calculates WFS overcharge summary with fixed no-API rows", () => {
    const summary = getWfsFeeAlertSummary(wfsFeeAlertRows);

    expect(wfsFeeAlertRows).toHaveLength(100);
    expect(summary.alertSkuCount).toBe(100);
    expect(summary.totalOverFee).toBeCloseTo(
      wfsFeeAlertRows.reduce((total, row) => total + row.overFee, 0),
    );
    expect(summary.totalRecoveredAmount).toBeCloseTo(
      wfsFeeAlertRows.reduce((total, row) => total + row.recoveredAmount, 0),
    );
    expect(summary.openedCaseCount).toBe(wfsFeeAlertRows.filter((row) => row.caseNo).length);
    expect(summary.unopenedCaseCount).toBe(100 - summary.openedCaseCount);
  });

  it("keeps over-recovery on one case from reducing another case's balance", () => {
    const row = wfsFeeAlertRows[0];
    const summary = getWfsFeeAlertSummary([
      { ...row, overFee: 100, recoveredAmount: 120 },
      { ...row, overFee: 50, recoveredAmount: 0 },
    ]);

    expect(summary.pendingAmount).toBe(50);
    expect(summary.totalRecoveredAmount).toBe(120);
  });

  it("filters locally by store, status, reason and search field", () => {
    const filters = {
      ...createWfsFeeAlertInitialFilters(),
      dateRange: ["2026-09-01", "2026-09-30"] as [string, string],
      stores: ["美国一店"],
      statuses: ["跟进中"],
      reasons: ["尺寸重量异常"],
      searchField: "sku" as const,
      keyword: "KIT-BAKE",
    };

    const rows = filterWfsFeeAlertRows(wfsFeeAlertRows, filters);

    expect(rows).toHaveLength(9);
    expect(rows[0].sku).toBe("KIT-BAKE-001-001");
    expect(rows.every((row) => row.store === "美国一店"
      && row.status === "跟进中"
      && row.reason === "尺寸重量异常"
      && row.sku.includes("KIT-BAKE"))).toBe(true);
    expect(getPendingWfsAmount(rows[0])).toBeCloseTo(160.8);
  });

  it("initializes store/owner/MSKU/status filters from a card deep link", () => {
    const params = new URLSearchParams({
      case_id: "case-1",
      store: "美国一店",
      owner: "张三",
      msku: "YC00001-1A",
      status: "跟进中",
      date_from: "2026-12-21",
      date_to: "2026-12-30",
    });
    const filters = createWfsFeeAlertFiltersFromSearch(params);
    expect(filters).not.toBeNull();
    expect(filters?.stores).toEqual(["美国一店"]);
    expect(filters?.owners).toEqual(["张三"]);
    expect(filters?.statuses).toEqual(["跟进中"]);
    expect(filters?.searchField).toBe("msku");
    expect(filters?.keyword).toBe("YC00001-1A");
    // A case-id card link opens the exact case; the timestamp date window is
    // intentionally not used server-side so boundary time zones cannot hide it.
    expect(filters?.dateRange).toEqual(["", ""]);
  });

  it("returns null without card deep-link parameters", () => {
    expect(createWfsFeeAlertFiltersFromSearch(new URLSearchParams())).toBeNull();
  });
});
