import { expect, test } from "@playwright/test";

test("运营日志可以选择当前页以外的负责人", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-oplog"));
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.fallback();
    const owner = url.searchParams.get("owner");
    const data = url.pathname === "/api/auth/me"
      ? { id: 13, username: "synthetic", is_super_admin: true, role_keys: [], role_names: [], permissions: ["*"] }
      : { rows: [], owners: ["运营甲", "运营乙"], systemRecords: [], revisions: {}, total: owner ? 0 : 110 };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "oplog" } });
  });
  await page.goto("/#/operations/log");
  await page.getByRole("combobox", { name: "运营", exact: true }).click();
  const filtered = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return url.pathname === "/api/operations/logs/rows/query"
      && url.searchParams.get("owner") === "运营乙" && url.searchParams.get("page") === "1";
  });
  await page.getByRole("checkbox", { name: "运营选项：运营乙" }).click();
  await filtered;
  await expect(page.getByText(/当前页 0 条，共 0 条/)).toBeVisible();
});
