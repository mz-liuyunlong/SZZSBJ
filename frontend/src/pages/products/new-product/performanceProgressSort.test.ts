import { describe, expect, it } from "vitest";
import report from "./NewProductPerformanceReport.tsx?raw";
import pages from "./NewProductPages.tsx?raw";
import api from "./newProductBusinessApi.ts?raw";

describe("new product performance progress and WFS inventory", () => {
  it("places WFS after measurement progress using the existing availability flag", () => {
    expect(report.indexOf('key: "progress"')).toBeLessThan(report.indexOf('key: "wfsInventory"'));
    expect(report.indexOf('key: "wfsInventory"')).toBeLessThan(report.indexOf('key: "automatic"'));
    expect(report).toContain("row.backend.available.inventory");
  });
  it("sends the committed sort to the server and resets to page one", () => {
    expect(report).toContain('sorter: true');
    expect(report).toContain('extra.action !== "sort"');
    expect(report).toContain('setElapsedDaysOrder(next);');
    expect(report).toContain('setCurrentPage(1);');
    expect(pages).toContain('elapsedDaysOrder:q.elapsedDaysOrder');
    expect(api).toContain('query.set("elapsed_days_order",params.elapsedDaysOrder)');
  });
});
