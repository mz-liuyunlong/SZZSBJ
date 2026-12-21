import { expect, test } from "@playwright/test";

test("WFS 手工导入只展示入库运输报告", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path === "/api/auth/me") {
      data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
    } else if (path.endsWith("/fee-types")) {
      data = [];
    } else if (["/lines", "/periods", "/checks"].some((suffix) => path.endsWith(suffix))) {
      data = { items: [], total: 0 };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees");
  await page.getByRole("button", { name: /^导\s*入$/ }).click();
  const drawer = page.getByRole("dialog", { name: "导入入库运输报告" });
  await expect(drawer.getByText(/Inbound Transportation/)).toBeVisible();
  await expect(drawer.getByText(/结算报表|仓储费报表/)).toHaveCount(0);
  await expect(drawer.getByRole("button", { name: "选择文件上传" })).toBeVisible();
});
