/** Local-only read acceptance through the verification bridge.
 * Decision writes remain covered by backend tests while list buttons are hidden.
 */
import { expect, test } from "@playwright/test";
test.use({ channel: process.env.PLAYWRIGHT_CHANNEL });
test.skip(process.env.PACKING_LIVE_E2E !== "1", "requires short-lived local verification bridge");
test("real local list hides decisions and opens approval history", async ({ page }) => {
  await page.addInitScript(() => { localStorage.setItem("szzsbj_auth_token", "packing-e2e-synthetic-session"); });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.fallback();
    if (url.pathname.startsWith("/api/pmc/domestic/packing-approval")) {
      const reply = await route.fetch({ url: `http://127.0.0.1:8012${url.pathname}${url.search}` });
      return route.fulfill({ response: reply });
    }
    const data = url.pathname === "/api/auth/me" ? { id: 16, username: "packing-e2e-verification", display_name: "本地联调验证", is_super_admin: false, role_keys: [], role_names: [], permissions: ["page:pmc:domestic-warehouse-board:view", "action:pmc:domestic-warehouse-board:packing-approve", "action:pmc:domestic-warehouse-board:packing-reject"] }
      : url.pathname.endsWith("/filter-options") ? { stores: [], owners: [] } : { items: [], total: 0 };
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ success: true, data, error: null, meta: { publication_ids: [], data_status: "not_published", freshness_at: null }, request_id: "packing-ui-verification" }) });
  });
  await page.goto("/#/pmc/domestic-warehouse-board");
  await page.getByRole("tab", { name: "打包单审批", exact: true }).click();
  await expect(page.getByText("待审批打包单", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: /^修\s*改$/ }).first()).toBeAttached();
  await expect(page.getByRole("button", { name: "审批通过", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^驳\s*回$/ })).toHaveCount(0);
  await page.getByRole("button", { name: "审批记录", exact: true }).click();
  const history = page.getByRole("dialog", { name: "打包审批记录（退回待审优先）" });
  await expect(history).toBeVisible();
});
