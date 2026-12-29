/** Local navigation acceptance; mocked reads only, no database or write requests. */
import { expect, test, type Page } from "@playwright/test";
test.use({ channel: process.env.PLAYWRIGHT_CHANNEL, viewport: { width: 1440, height: 1000 } });
async function setup(page: Page, legacy = false) {
  await page.addInitScript((old) => {
    localStorage.setItem("szzsbj_auth_token", "synthetic-pmc-navigation");
    if (old) sessionStorage.setItem("tab_workspace", JSON.stringify({ version: 1,
      openPaths: ["/pmc/domestic-warehouse-board", "/pmc/wfs"], activePath: "/pmc/domestic-warehouse-board" }));
  }, legacy);
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    const data = path === "/api/auth/me" ? { id: 16, username: "nav-fixture", display_name: "导航本地验收", is_super_admin: true, role_keys: [], role_names: [], permissions: ["*"] }
      : path.endsWith("/filter-options") ? { stores: [], owners: [] }
      : path.endsWith("/packing-warehouse/orders/summary") ? { todo: 0, packed: 0 }
      : path.endsWith("/packing-approval/summary") ? { pending: 0, overdue: 0, blocked: 0, approved: 0 }
      : { items: [], total: 0 };
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ success: true, data, error: null,
      meta: { publication_ids: [], data_status: "not_published", freshness_at: null }, request_id: "synthetic-pmc-nav" }) });
  });
}
test("PMC has expanded groups and three independent pages without internal tabs", async ({ page }, info) => {
  await setup(page);
  const writes: string[] = [];
  page.on("request", (r) => { if (new URL(r.url()).pathname.startsWith("/api/pmc/") && r.method() !== "GET") writes.push(r.url()); });
  await page.goto("/#/pmc/domestic/batches");
  await expect(page.getByRole("heading", { name: "批次看板", exact: true })).toBeVisible();
  await page.getByRole("menuitem", { name: "PMC", exact: true }).click();
  const menu = page.getByRole("menu", { name: "PMC二级导航" });
  await expect(menu.getByRole("menuitem", { name: "批次看板", exact: true })).toBeVisible();
  await expect(menu.getByRole("menuitem", { name: "待创建货件", exact: true })).not.toHaveAttribute("aria-disabled", "true");
  await expect(menu.getByRole("menuitem", { name: /系统货件|待发货打包单/ })).toHaveCount(0);
  await expect(menu).not.toContainText("28");
  await expect(menu).not.toContainText("国内仓看板");
  const before = page.url();
  await menu.getByText("国内仓", { exact: true }).click();
  expect(page.url()).toBe(before);
  await expect(menu.getByRole("menuitem", { name: "批次看板", exact: true })).toBeVisible();
  await expect(menu.locator(".ant-menu-submenu")).toHaveCount(0);
  await expect(menu.locator(".ant-menu-item-group-title")).toHaveText(["国内仓", "WFS", "PMC 设置"]);
  await menu.getByRole("menuitem", { name: "打包单审批", exact: true }).click();
  await expect(page).toHaveURL(/#\/pmc\/domestic\/packing-approval$/);
  await expect(page.getByRole("heading", { name: "打包单审批", exact: true })).toBeVisible();
  await expect(page.locator(".domestic-board .ant-tabs")).toHaveCount(0);
  await page.getByRole("menuitem", { name: "PMC", exact: true }).click();
  await menu.getByRole("menuitem", { name: "仓库打包", exact: true }).click();
  await expect(page).toHaveURL(/#\/pmc\/domestic\/packing-warehouse$/);
  await expect(page.getByRole("button", { name: "刷新仓库列表", exact: true })).toBeVisible();
  await expect(page.getByRole("tab", { name: "批次看板", exact: true })).toBeVisible();
  await expect(page.getByRole("tab", { name: "打包单审批", exact: true })).toBeVisible();
  await expect(page.getByRole("tab", { name: "仓库打包", exact: true })).toBeVisible();
  await expect(page.getByRole("tab", { name: "国内仓看板", exact: true })).toHaveCount(0);
  await page.getByRole("tab", { name: "批次看板", exact: true }).click();
  await page.getByRole("menuitem", { name: "PMC", exact: true }).click();
  await page.screenshot({ path: info.outputPath("pmc-navigation.png"), fullPage: true, animations: "disabled" });
  expect(writes).toEqual([]);
});
test("legacy domestic URL redirects and removed container tabs are discarded", async ({ page }) => {
  await setup(page, true);
  await page.goto("/#/pmc/domestic-warehouse-board");
  await expect(page).toHaveURL(/#\/pmc\/domestic\/batches$/);
  await expect(page.getByRole("heading", { name: "批次看板", exact: true })).toBeVisible();
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("tab_workspace"))).not.toContain("domestic-warehouse-board");
  await expect(page.getByRole("tab", { name: "国内仓看板", exact: true })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "WFS", exact: true })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("heading", { name: "批次看板", exact: true })).toBeVisible();
});

test("已创建货件按领星发货状态筛选并展示运单", async ({ page }) => {
  await setup(page);
  const seen = "2026-12-05T03:00:00Z";
  await page.route("**/api/pmc/wfs/pending-packing/**", (route) => {
    const options = route.request().url().includes("/options");
    const data = options ? { stores: [], overdue_days: 3 } : {
      created_counts: { all: 1, unlinked: 0, linked: 0, shipped: 1, attention: 0 }, destinations: [],
      counts: { pending: 0, failed: 0, created: 0, shipped: 1, submitting: 0, overdue: 0 }, total: 1,
      items: [{ key: "row1", kind: "shipment", status: "shipped", status_label: "已发货", pk: "PK1",
        order_id: "order1", shipment_id: "SYN001", shipping: { message: "领星已关联", last_seen_at: seen,
          dispatches: [{ code: "SP123", status: "已完成", shipped_at: seen, last_seen_at: seen, numbers: ["TRK1"] }] } }],
    };
    return route.fulfill({ json: { success: true, data, error: null, meta: { can_create: false, creation_enabled: false }, request_id: "synthetic" } });
  });
  await page.goto("/#/pmc/wfs/created-shipments");
  await expect(page.getByRole("cell", { name: "SP123 TRK1", exact: true })).toBeVisible();
  await expect(page.getByText("TRK1", { exact: true })).toBeVisible();
  const filtered = page.waitForRequest((r) => {
    const url = new URL(r.url());
    return url.pathname.endsWith("/pending-packing/rows") && url.searchParams.get("created_only") === "true"
      && url.searchParams.get("dispatch_filter") === "shipped";
  });
  await page.locator(".wfs-created__cards").getByText("已发货", { exact: true }).click();
  await filtered;
});
