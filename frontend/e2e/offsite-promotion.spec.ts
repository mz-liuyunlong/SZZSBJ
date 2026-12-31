import { expect, test } from "@playwright/test";

test("推广费补采仅发送选定店铺及完整结算日期", async ({ page }) => {
  const reports = ["wfs"];
  const posted: string[] = [];
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path === "/api/auth/me") {
      data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
    } else if (path.endsWith("/interfaces")) {
      data = { items: reports.map((k) => ({
        id: k, interface_key: "wfsProfitOrder", provider: "lingxing",
        display_name: "WFS 结算费用同步", request_kind: "offset_page", outbound_enabled: true,
      })) };
    } else if (path.endsWith("/sync-configs")) {
      data = { items: reports.map((k) => ({
        id: "config-" + k, interface_id: k, source_account_ref: "fixture",
        is_enabled: true, schedule_enabled: false, max_pages: 3, max_attempts: 1,
      })) };
    } else if (path.endsWith("/dashboard")) {
      data = { latest_runs: [], today_stats: [] };
    } else if (request.method() === "POST" && path.includes("/sync-configs/")) {
      posted.push(path);
      data = { run_id: "synthetic", status: "queued", trigger_type: "backfill" };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/data-center/task-center");
  await page.getByRole("button", {name:"立即同步"}).first().click();
  await expect(page.getByRole("button", {name:"确认执行"})).toBeDisabled();
  expect(posted).toEqual([]);
  await page.locator(".ant-modal").getByRole("combobox").click();
  await page.getByText("单店补采站外推广费（按完整账期）").last().click();
  await page.getByPlaceholder(/补采店铺代码/).fill("TEST01");
  await page.getByText("随原定时任务回查至关账").click();
  await expect(page.getByRole("button", {name:"确认执行"})).toBeDisabled();
  const inputs = page.locator(".ant-modal .ant-picker input");
  await inputs.nth(0).fill("2026-03-08");
  await inputs.nth(0).press("Enter");
  await inputs.nth(1).fill("2026-03-21");
  await inputs.nth(1).press("Enter");
  await expect(inputs.nth(1)).toHaveValue("2026-03-21");
  expect(posted).toEqual([]);
  const pending = page.waitForRequest((req) => req.method() === "POST" && req.url().includes("/sync-configs/"));
  await page.getByRole("button", { name: "确认执行" }).click();
  const request = await pending;
  expect(new URL(request.url()).pathname).toBe("/api/integrations/sync-configs/config-wfs/backfill");
  expect(request.postDataJSON()).toMatchObject({
    offsite_store: "TEST01", revisit: true, window_start: "2026-03-08T00:00:00Z", window_end: "2026-03-21T23:59:59Z",
  });
  await expect.poll(() => posted.length).toBe(1);
});
