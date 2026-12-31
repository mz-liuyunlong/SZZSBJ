import { expect, test } from "@playwright/test";

test("产品管理列表和详情展示同一销售规格", async ({ page }) => {
  const id = "00000000-0000-0000-0000-000000000101";
  const sku = { sku_id: id, sku: "SYNTHETIC-A", product_name: "示例商品", sales_spec: "数量 2件；颜色 白色",
    image_count: 0, internal_tags: [], source_tags: [], purchase_delivery_days: null, data_quality_score: null,
    root_missing_codes: [], calculation_status: "pricing_unavailable" };
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = { items: [] };
    if (path === "/api/auth/me") data = { id: 1, username: "synthetic", display_name: "Synthetic",
      is_super_admin: true, role_keys: [], role_names: [], permissions: ["*"] };
    if (path.endsWith("/user-table-views/product-management")) data = {applied_column_keys: [], column_widths: {}};
    if (path.endsWith("/skus")) data = { items: [sku] };
    if (path.endsWith("/options")) data = { product_grades: [], owners: [], developers: [], source_tags: [] };
    if (path.endsWith("/" + id)) data = { ...sku, images: [], synced_detail: null, pricing: null };
    await route.fulfill({json: {success: true, data, error: null, meta: {total: 1}, request_id: "synthetic"}});
  });
  await page.goto("/#/products/management");
  await expect(page.getByText(sku.sales_spec).first()).toBeVisible({timeout: 15000});
  await page.getByRole("button", { name: sku.sku }).first().click();
  await expect(page.getByRole("dialog").getByText(sku.sales_spec)).toBeVisible();
});
