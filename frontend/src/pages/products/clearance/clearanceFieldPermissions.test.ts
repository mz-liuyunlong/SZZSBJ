import { afterEach, describe, expect, it, vi } from "vitest";
import { fromLiveListing } from "./clearanceLiveAdapter";
import { money, percent } from "./clearanceUiConfig";
import { findProduct, replaceClearancePreviewProducts } from "./clearanceModel";
import type { ClearanceListing } from "./clearanceApi";

function row(overrides: Partial<ClearanceListing> = {}): ClearanceListing {
  return {
    source_account_ref: "account-a",
    store_id: "store-a",
    item_id: "item-a",
    listing_id: "listing-a",
    title: "Product A",
    sku: "SKU-A",
    msku: "MSKU-A",
    store_name: "Store A",
    owner: "Owner A",
    picture_url: null,
    available: 10,
    price_amount: "19.99",
    risk: "high",
    reasons: [],
    signals: [],
    data_gaps: [],
    metrics: {},
    rule_version: 1,
    ...overrides,
  };
}

describe("clearance field permission null semantics", () => {
  afterEach(() => replaceClearancePreviewProducts([]));

  it("renders redacted financial nulls as unknown, never zero", () => {
    const redacted = fromLiveListing(
      row({
        metrics: {
          sales_30d: 30,
          profit_30d_usd: null,
          margin_30d_percent: null,
          ad_spend_30d_usd: null,
          ad_ratio_30d_percent: null,
          capital_at_cost_usd: null,
          purchase_unit_cost_usd: null,
        },
      }),
    );
    expect(Number.isNaN(redacted.per[30].profit)).toBe(true);
    expect(redacted.per[30].margin).toBeNull();
    expect(redacted.per[30].adRate).toBeNull();
    expect(redacted.liveCapitalAtCostUsd).toBeNull();
    expect(Number.isNaN(redacted.cost)).toBe(true);
    expect(money(redacted.per[30].profit)).toBe("—");
    expect(percent(redacted.per[30].margin)).toBe("—");
    expect(money(redacted.liveCapitalAtCostUsd)).toBe("—");
    expect(redacted.per[30].units).toBe(30);
  });

  it("treats absent permission keys the same as null", () => {
    const redacted = fromLiveListing(row({ metrics: { sales_30d: 30 } }));
    expect(Number.isNaN(redacted.per[30].profit)).toBe(true);
    expect(redacted.liveCapitalAtCostUsd).toBeNull();
    expect(money(redacted.per[30].profit)).toBe("—");
  });

  it("replaces a previously shown value instead of keeping stale numbers", () => {
    replaceClearancePreviewProducts([
      fromLiveListing(
        row({
          metrics: {
            profit_30d_usd: 12.5,
            margin_30d_percent: 12.5,
            capital_at_cost_usd: 25,
            purchase_unit_cost_usd: 2,
          },
        }),
      ),
    ]);
    expect(findProduct("account-a::store-a::item-a")?.liveCapitalAtCostUsd).toBe(25);

    replaceClearancePreviewProducts([
      fromLiveListing(
        row({
          metrics: {
            profit_30d_usd: null,
            margin_30d_percent: null,
            capital_at_cost_usd: null,
            purchase_unit_cost_usd: null,
          },
        }),
      ),
    ]);
    const after = findProduct("account-a::store-a::item-a");
    expect(after?.liveCapitalAtCostUsd).toBeNull();
    expect(Number.isNaN(after?.per[30].profit)).toBe(true);
    expect(after?.per[30].margin).toBeNull();
  });

  it("list reads never rely on an HTTP cache after a permission change", async () => {
    vi.resetModules();
    vi.doMock("@/api/backendApi", () => ({ backendRequest: vi.fn() }));
    const { backendRequest } = await import("@/api/backendApi");
    const api = await import("./clearanceApi");
    vi.mocked(backendRequest).mockResolvedValue({
      data: { items: [], page: 1, page_size: 50, has_more: false, rule_version: 1 },
      success: true,
      error: null,
      meta: null,
      request_id: "test",
    } as never);
    await api.listClearanceListings();
    expect(vi.mocked(backendRequest).mock.calls[0][1]).toMatchObject({ cache: "no-store" });
    await api.getClearanceListing({
      source_account_ref: "account-a",
      store_id: "store-a",
      item_id: "item-a",
    });
    expect(vi.mocked(backendRequest).mock.calls[1][1]).toMatchObject({ cache: "no-store" });
  });
});
