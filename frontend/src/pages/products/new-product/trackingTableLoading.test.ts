/** The tracking list owns its loading state; other requests retain global busy semantics. */
import { describe, expect, it } from "vitest";
import { beginBackendRequest, getBackendRequestBusySnapshot, runWithoutBackendRequestBusy } from "@/shared/network/backendRequestBusy";
import source from "./NewProductTrackingReport.tsx?raw";
import newProductPagesSource from "./NewProductPages.tsx?raw";

describe("tracking table loading", () => {
  it("keeps query placeholders only for the same SKU sources and mounts loading on the table", () => {
    expect(source).toContain("placeholderData: previous => previous &&");
    expect(source).toContain("JSON.stringify((previous.applied_sku_sources ?? []).slice().sort()) === JSON.stringify(skuSources.slice().sort())");
    expect(source).toContain("? keepPreviousData(previous) : undefined,");
    expect(source).toContain("owners,grades,skuSources,search,stat");
    expect(source).toContain("loading={listingQuery.isFetching}");
    expect(source).not.toContain("正在读取打品明细…");
    expect(source).toContain("disabled={listingQuery.isPlaceholderData || listingQuery.isFetching}");
    expect(source).toContain("from:dateRange?.[0],to:dateRange?.[1]");
    expect(source).toContain("queryFn:({signal})=>runWithoutBackendRequestBusy(()=>listTrackingProducts({");
  });

  it("suppresses only the explicitly scoped read without leaking to other requests", async () => {
    let finishScoped: (() => void) | undefined;
    const work = runWithoutBackendRequestBusy(async () => {
      finishScoped = beginBackendRequest();
      await Promise.resolve();
      finishScoped();
    });
    expect(getBackendRequestBusySnapshot()).toBe(false);
    const finishNormal = beginBackendRequest();
    try {
      expect(getBackendRequestBusySnapshot()).toBe(true);
      await work;
      expect(getBackendRequestBusySnapshot()).toBe(true);
    } finally {
      finishNormal();
      finishScoped?.();
    }
    expect(getBackendRequestBusySnapshot()).toBe(false);
  });
});

describe("SKU progress production entry", () => {
  it("keeps the performance tab available in production and excludes tracking", () => {
    expect(newProductPagesSource).toContain('const skuProgressEnabled=mode==="performance";');
    expect(newProductPagesSource).toContain('savedTab==="sku-progress"&&!skuProgressEnabled?"board":savedTab');
    expect(newProductPagesSource).toContain('{skuProgressEnabled&&<button type="button" role="tab"');
    expect(newProductPagesSource).toContain('tab==="sku-progress"?<NewProductSkuProgressPage canExport=');
    expect(newProductPagesSource).not.toContain("skuPreviewEnabled");
  });
});
