import { navigation, type NavigationPage } from "@/config/navigation";
import type { MockUserRole } from "@/mocks/auth";

const pagePermissionKey = (groupKey: string, pageKey: string) => {
  const localKey = pageKey.startsWith(`${groupKey}_`)
    ? pageKey.slice(groupKey.length + 1)
    : pageKey;
  return `page:${groupKey.replaceAll("_", "-")}:${localKey.replaceAll("_", "-")}:view`;
};

const PAGE_PERMISSION_BY_KEY = new Map(
  navigation.flatMap((group) =>
    group.children.map((page) => [
      page.key,
      pagePermissionKey(group.key, page.key),
    ] as const),
  ),
);

export function isMockImplementedPage(page: NavigationPage) {
  return page.status !== "hidden" && page.status !== "disabled";
}

export function getPagePermissionKey(page: NavigationPage) {
  return getPagePermissionKeys(page)[0];
}

/**
 * Required page permissions for a navigation page. Existing pages declare one
 * key; pages whose backend also gates on another page permission can opt into
 * an explicit list and require all of them (super-admin `*` still bypasses).
 */
export function getPagePermissionKeys(page: NavigationPage): string[] {
  if (page.viewPermissionKeys && page.viewPermissionKeys.length > 0) {
    return [...page.viewPermissionKeys];
  }
  return [page.viewPermissionKey ?? PAGE_PERMISSION_BY_KEY.get(page.key) ?? page.permissionKey];
}

export function hasPermission(
  permissions: readonly string[] | undefined,
  permissionKey: string,
) {
  return Boolean(
    permissions?.includes("*") || permissions?.includes(permissionKey),
  );
}

function hasAllPagePermissions(
  permissions: readonly string[] | undefined,
  page: NavigationPage,
) {
  // The single WFS entry opens only the views granted to the user.
  if (page.key === "pmc_wfs_shipment_board" && hasPermission(permissions, "page:pmc:wfs-pending-packing:view")) return true;
  return getPagePermissionKeys(page).every((permissionKey) =>
    hasPermission(permissions, permissionKey),
  );
}

/** Existing field-permission keys that gate new-product profit and cost fields. */
export const NEW_PRODUCT_FIELD_PERMISSIONS = [
  "field:sales:order-profit:gross-profit",
  "field:sales:order-profit:profit-margin",
  "field:products:product-management:purchase-cost",
  "field:products:product-management:logistics-cost",
] as const;

/**
 * Compact signature for field-permission-dependent response caches.
 * A permission change must not keep a previously fetched sensitive response.
 */
export function newProductFieldPermissionSignature(
  permissions: readonly string[] | undefined,
) {
  return NEW_PRODUCT_FIELD_PERMISSIONS.map((key) =>
    hasPermission(permissions, key) ? "1" : "0",
  ).join("");
}

// SZZSBJ_NP_PERMISSIONS_V3
function isOpenNewProductPage(page: NavigationPage) {
  return page.key === "products_woocommerce_product_management";
}

export function isMockPageVisibleForRole(
  _role: MockUserRole,
  page: NavigationPage,
  permissions?: readonly string[],
) {
  if (isOpenNewProductPage(page) && page.key !== "products_woocommerce_product_management") {
    return isMockImplementedPage(page);
  }
  if (page.status === "disabled" && page.showWhenDisabled) {
    return hasAllPagePermissions(permissions, page);
  }
  if (page.status === "hidden" || page.status === "disabled") return false;
  return isMockImplementedPage(page) && hasAllPagePermissions(permissions, page);
}

export function isMockPageAccessibleForRole(
  _role: MockUserRole,
  page: NavigationPage,
  permissions?: readonly string[],
) {
  if (isOpenNewProductPage(page) && page.key !== "products_woocommerce_product_management") {
    return isMockImplementedPage(page);
  }
  if (page.status === "disabled" || page.status === "hidden") return false;
  return isMockImplementedPage(page) && hasAllPagePermissions(permissions, page);
}
