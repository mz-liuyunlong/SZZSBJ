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


test("经办只用日记账范围账户提交手工流水", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-journal"));
  const calls: string[] = [];
  await page.addInitScript(() => Object.defineProperty(crypto, "randomUUID", { value: undefined }));
  const writes: unknown[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    calls.push(path);
    let data: unknown = [];
    if (path === "/api/auth/me") data = {
      id: 101, username: "synthetic", is_super_admin: false, role_keys: [], role_names: [],
      permissions: ["page:finance:cash-flow:view", "action:finance:cash-flow:journal-manual-entry"],
    };
    if (path.endsWith("/accounts")) data = [{
      account_key: "CASH_CNY", display_name: "现金", entity: "合成公司", currency_code: "CNY",
      kind: "现金", provider: "manual", account_no_last4: "", is_active: true, line_count: 0,
    }];
    if (path.endsWith("/manual-lines")) {
      writes.push(request.postDataJSON());
      data = { line_uid: "synthetic-1", account_key: "CASH_CNY", replayed: false };
    }
    if (path.endsWith("/lines")) data = { items: [], total: 0 };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/cash/journal");
  await page.getByRole("button", { name: "手工录入" }).click();
  const modal = page.getByRole("dialog");
  await expect(modal).toContainText("有剔除权限");
  await expect(modal.getByRole("button", { name: "剔除" })).toHaveCount(0);
  await modal.getByPlaceholder("正数，方向看上面").fill("8.50");
  await modal.getByPlaceholder(/例如：期初余额/).fill("合成经办测试");
  await modal.getByRole("button", { name: /^保\s*存$/ }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toMatchObject({ idempotency_key: expect.stringMatching(/^[a-f0-9-]{36}$/), account_key: "CASH_CNY", description: "合成经办测试" });
  expect(calls).not.toContain("/api/finance/cashflow/accounts/admin");
  expect(calls).not.toContain("/api/finance/cashflow/approvals/sync");
});
