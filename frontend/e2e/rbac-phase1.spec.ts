import { expect, test } from "@playwright/test";

const pages = [
  ["products/listing-management", "listing-management", "Listing管理"],
  ["products/clearance-center", "clearance-center", "清货中心"],
  ["data-center/walmart-remote", "walmart-remote", "沃尔玛采集"],
  ["data-center/task-center", "task-center", "任务中心"],
  ["settings/business-config", "notification-studio", "业务配置"],
  ["settings/role-management", "role-management", "角色管理"],
  ["finance/cash/journal", "cash-journal", "日记账"],
] as const;

for (const [path, help, name] of pages) {
  for (const grant of [false, true]) {
    test(name + (grant ? " · 授权查看和帮助" : " · 无页面权限"), async ({ page }) => {
      await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-rbac"));
      const key = path.startsWith("finance/") ? "finance:cash-flow" : path.replace("/", ":");
      const permissions = grant ? ["page:" + key + ":view"] : [];
      const writes: string[] = [];
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await page.route("**/api/**", async (route) => {
        const request = route.request();
        const url = new URL(request.url()).pathname;
        if (!url.startsWith("/api/")) return route.fallback();
        if (request.method() !== "GET" && !url.includes("/listings/walmart/")) writes.push(url);
        let data: unknown = [];
        if (url === "/api/auth/me") {
          data = { id: 13, username: "synthetic", is_super_admin: false, role_keys: [], role_names: [], permissions };
        } else if (url.endsWith("/rbac/roles")) {
          data = [{ id: "13", role_key: "demo", name: "样例", user_count: 1, version: 1, is_system: false, permission_keys: [] }];
        } else if (url.endsWith("/catalog")) {
          data = { modules: [], version: "v2" };
        } else if (grant && help === "clearance-center" && url === "/api/clearance/applications") {
          data = { items: [], total: 0, page: 1, page_size: 20 };
        } else if (url.endsWith("/lines")) {
          data = { items: [], total: 0 };
        } else if (!url.includes("/cashflow/") && !url.includes("/walmart-remote/")) {
          await route.fulfill({ status: 403, json: { success: false, data: null, error: { code: "FORBIDDEN", message: "无权限", details: null }, meta: null, request_id: "test" } });
          return;
        }
        await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
      });
      await page.goto("/#/" + path);
      if (grant) {
        await expect(page.getByRole("button", { name: "帮助" })).toBeVisible({ timeout: 15000 });
        const popup = page.context().waitForEvent("page", { timeout: 10000 });
        await page.getByRole("button", { name: "帮助" }).click();
        const article = await popup;
        await expect(article).toHaveURL(new RegExp("/help/" + help + "[.]html$"));
        await expect(article.locator("h1").first()).toBeVisible();
        if (help === "walmart-remote") await expect(page.getByRole("button", { name: "提交任务" })).toBeDisabled();
        if (help === "role-management") await expect(page.getByRole("button", { name: "编辑角色信息" })).toHaveCount(0);
        if (help === "cash-journal") await expect(page.getByRole("button", { name: "流水导入" })).toHaveCount(0);
      } else {
        await expect(page.getByRole("main", { name: "掌上便捷入职指引" })).toBeVisible({ timeout: 15000 });
        await expect(page.locator(".page-shell")).toHaveCount(0);
      }
      expect(errors).toEqual([]);
      expect(writes).toEqual([]);
    });
  }
}


test("仅编辑角色说明时不回传授权", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-editor"));
  const role = { id: "4", role_key: "demo", name: "样例", description: "原说明",
    is_system: false, user_count: 1, version: 3, permission_keys: ["page:finance:cash-flow:view"] };
  const writes: unknown[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = [];
    if (path === "/api/auth/me") data = { id: 2, username: "editor", is_super_admin: false,
      permissions: ["page:settings:role-management:view", "action:settings:role-management:edit"],
      role_keys: [], role_names: [] };
    if (path.endsWith("/rbac/roles")) data = [role];
    if (path.endsWith("/catalog")) data = { modules: [], version: "v2" };
    if (request.method() === "PATCH") {
      writes.push(request.postDataJSON());
      data = { ...role, description: "新说明", version: 4 };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/settings/role-management");
  await page.getByRole("button", { name: "编辑角色信息" }).click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel("角色说明").fill("新说明");
  await modal.getByRole("button", { name: "保存信息" }).click();
  await expect(modal).toHaveCount(0);
  expect(writes).toEqual([{ name: "样例", description: "新说明", expected_version: 3 }]);
});
