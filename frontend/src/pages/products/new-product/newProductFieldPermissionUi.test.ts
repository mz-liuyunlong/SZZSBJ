import { describe, expect, it } from "vitest";
import { newProductFieldPermissionSignature } from "@/shared/permissions/mockAccess";
import type { NewProductListing } from "./newProductBusinessApi";
import type { Product } from "./newProductModel";
import { toPersistedProduct } from "./newProductRealAdapter";
import { trackingMarginText } from "./trackingPurchaseActions";
import pages from "./NewProductPages.tsx?raw";
import report from "./NewProductTrackingReport.tsx?raw";

const listing: NewProductListing = {
  listing: {
    id: "test-only", source_account_ref: "acc", store_id: "store", item_id: "item",
    msku: "SKU-M", local_sku: "SKU-L", title: "Test", local_name: "Test",
    store_name: "Store", owner_name: "Operator", picture_url: null,
    wfs_available_quantity: null, product_tags: [{ id: "tag", label: "小批量测品", color: null }],
    first_wfs_available_date_la: null,
  },
  facts: { roi: null, gross_margin_pct: null, acos_pct: null, ad_spend_usd: null },
  evaluation: {
    rule_version: 0, total: null, grade: null,
    dimensions: { market: null, speed: null, ad: null, profit: null, trust: null },
    missing: [], ad_excluded: false, observation_state: "insufficient_data",
  },
  tracking_decision: null, tracking_reason: null, market_reason: null, market_version: 0,
  purchase_status: null, purchase_id: null, suggested_qty: null,
  system_recommendation: { value: "暂无法判定", reasons: [] },
};

describe("new-product field permission null semantics", () => {
  it("keeps server-redacted financial values null instead of turning them into zero", () => {
    const row = toPersistedProduct(listing);
    expect(row.roi).toBeNull();
    expect(row.margin).toBeNull();
    expect(row.acos).toBeNull();
    expect(row.spend).toBeNull();
    expect(row.backend.available.roi).toBe(false);
    expect(row.backend.available.margin).toBe(false);
    expect(row.backend.available.acos).toBe(false);
    expect(row.backend.available.spend).toBe(false);
  });

  it("renders unknown margin as an em dash", () => {
    const product = {
      margin: null,
      backend: { available: { margin: true } },
    } as unknown as Product;
    expect(trackingMarginText(product)).toBe("—");
  });

  it("signs the existing field permission keys for cache invalidation", () => {
    expect(newProductFieldPermissionSignature(undefined)).toBe("0000");
    expect(newProductFieldPermissionSignature(["field:sales:order-profit:gross-profit"])).toBe("1000");
    expect(
      newProductFieldPermissionSignature([
        "field:sales:order-profit:gross-profit",
        "field:sales:order-profit:profit-margin",
      ]),
    ).toBe("1100");
    expect(
      newProductFieldPermissionSignature([
        "field:sales:order-profit:gross-profit",
        "field:sales:order-profit:profit-margin",
        "field:products:product-management:purchase-cost",
        "field:products:product-management:logistics-cost",
      ]),
    ).toBe("1111");
    expect(newProductFieldPermissionSignature(["*"])).toBe("1111");
  });

  it("clears cached new-product responses when field permissions change", () => {
    expect(pages).toContain("newProductFieldPermissionSignature(permissions)");
    expect(pages).toContain('queryClient.removeQueries({queryKey:["np-product-detail"]})');
    expect(pages).toContain('queryClient.removeQueries({queryKey:["np-performance"]})');
    expect(pages).toContain('queryClient.removeQueries({queryKey:["np-tracking"]})');
  });

  it("does not call toFixed on a null margin", () => {
    expect(report).toContain("periodMetrics.get(row.id)?.gross_margin_pct");
    expect(report).toContain('margin == null ? "—"');
    expect(report).not.toContain("row.margin.toFixed");
    expect(report).toContain("row.acos !== null");
  });
});
