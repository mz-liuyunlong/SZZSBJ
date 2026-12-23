import { expect, it } from "vitest";
import { navigation } from "@/config/navigation";
import { isMockPageAccessibleForRole, isMockPageVisibleForRole } from "@/shared/permissions/mockAccess";

it("requires a catalog grant or the super-admin wildcard for WooCommerce navigation", () => {
  const page = navigation.flatMap((module) => module.children)
    .find((candidate) => candidate.key === "products_woocommerce_product_management")!;
  const grant = "page:products:woocommerce-product-management:view";

  expect(isMockPageVisibleForRole("user", page, [])).toBe(false);
  expect(isMockPageAccessibleForRole("user", page, [])).toBe(false);
  expect(isMockPageVisibleForRole("user", page, [grant])).toBe(true);
  expect(isMockPageAccessibleForRole("user", page, [grant])).toBe(true);
  expect(isMockPageAccessibleForRole("admin", page, ["*"])).toBe(true);
});
