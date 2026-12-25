import { expect, test } from "@playwright/test";

for (const mode of ["viewer", "preview", "creator", "root"]) {
  test("WFS 授权与建单通道分开判断 · " + mode, async ({ page }, info) => {
    const root = mode === "root";
    const create = root || mode === "creator";
    const permissions = root ? ["*"] : ["page:pmc:wfs-pending-packing:view"];
    if (!root && mode !== "viewer") {
      permissions.push("action:pmc:wfs-pending-packing:" + (create ? "create" : "preview"));
    }
    const writes: string[] = [];
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-rbac"));
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      if (route.request().method() !== "GET") writes.push(path);
      const meta = {
        creation_enabled: false, creation_reason: "WFS 建单通道未启用",
        can_create: create, can_view_store_settings: false, pending_from: "2026-11-01",
      };
      const data = path === "/api/auth/me"
        ? { id: 13, username: "synthetic", is_super_admin: root, role_keys: [], role_names: [], permissions }
        : path.endsWith("/options") ? { stores: [], overdue_days: 3 }
        : { items: [], total: 0, counts: { pending: 0, submitting: 0, failed: 0, created: 0, shipped: 0, overdue: 0 } };
      await route.fulfill({ json: { success: true, data, error: null, meta, request_id: "wfs-" + mode } });
    });
    await page.goto("/#/pmc/wfs/pending-packing");
    await expect(page.getByRole("combobox", { name: "店铺" })).toBeVisible();
    const button = page.getByRole("button", { name: "创建 WFS 货件" });
    if (mode === "viewer") {
      await expect(button).toHaveCount(0);
    } else {
      await expect(button).toBeDisabled();
      await button.locator("..").hover();
      await expect(page.getByText("WFS 建单通道未启用")).toBeVisible();
    }
    expect(writes).toEqual([]);
    const path = info.outputPath("wfs-" + mode + ".png");
    await page.screenshot({ path });
    await info.attach("wfs-" + mode, { path, contentType: "image/png" });
  });
}
