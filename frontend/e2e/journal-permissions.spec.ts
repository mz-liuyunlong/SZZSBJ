import { expect, test } from "@playwright/test";

for (const canImport of [false, true]) {
  test("日记账独立导入授权 " + canImport, async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
    const permissions = ["page:finance:cash-flow:view"];
    if (canImport) permissions.push("action:finance:cash-flow:journal-import");
    const syncRequests: string[] = [];
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      let data: unknown = [];
      if (path === "/api/auth/me") {
        data = { id: 1, username: "synthetic", is_super_admin: false, permissions, role_keys: [], role_names: [] };
      } else if (path.endsWith("/lines")) {
        data = { items: [], total: 0 };
      } else if (path.endsWith("/approvals/sync")) {
        syncRequests.push(path);
      }
      await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
    });
    await page.goto("/#/finance/cash/journal");
    await expect(page.getByText("日记账", { exact: true }).first()).toBeVisible({ timeout: 20000 });
    await expect(page.locator(".fin-cash-flow__table").first()).toBeVisible();
    await expect(page.getByRole("button", { name: "流水导入" })).toHaveCount(canImport ? 1 : 0);
    await expect(page.getByRole("button", { name: "同步审批单" })).toHaveCount(0);
    expect(syncRequests).toEqual([]);
  });
}
