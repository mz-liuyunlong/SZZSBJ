import { describe, expect, it } from "vitest";
import { navigation } from "@/config/navigation";
import { isMockPageAccessibleForRole, isMockPageVisibleForRole } from "@/shared/permissions/mockAccess";

const products = navigation.find((group) => group.key === "products")!;
const performance = products.children.find((page) => page.key === "products_new_product_analysis")!;
const tracking = products.children.find((page) => page.key === "products_launch_tracking")!;

describe("new product page grants", () => {
  it.each([
    [[], false, false],
    [["page:products:new-product-analysis:view"], true, false],
    [["page:products:launch-tracking:view"], false, true],
    [["*"], true, true],
  ] as const)("matches both navigation and direct routes for %j", (grants, canReadPerformance, canReadTracking) => {
    expect(isMockPageVisibleForRole("user", performance, grants)).toBe(canReadPerformance);
    expect(isMockPageAccessibleForRole("user", performance, grants)).toBe(canReadPerformance);
    expect(isMockPageVisibleForRole("user", tracking, grants)).toBe(canReadTracking);
    expect(isMockPageAccessibleForRole("user", tracking, grants)).toBe(canReadTracking);
  });
});
