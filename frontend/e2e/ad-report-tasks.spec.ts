import { expect, test } from "@playwright/test";

test("广告任务分开展示，单独补 SB 不触发 SP 或 SV", async ({ page }) => {
  const reports = ["Sp", "Sb", "Sv"];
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
        id: k, interface_key: "walmartAdItem" + k + "List", provider: "lingxing",
        display_name: k, request_kind: "offset_page", outbound_enabled: false,
      })) };
    } else if (path.endsWith("/sync-configs")) {
      data = { items: reports.map((k) => ({
        id: "config-" + k, interface_id: k, source_account_ref: "fixture",
        is_enabled: k !== "Sv", schedule_enabled: false, max_pages: 3, max_attempts: 1,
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
  for (const name of ["SP 商品广告同步", "SB 品牌广告同步", "SV 视频广告同步"]) {
    await expect(page.getByText(name, { exact: true }).first()).toBeVisible({ timeout: 20000 });
  }
  const action = (name: string) => page.locator("tr").filter({ hasText: name })
    .getByRole("button", { name: "立即同步" });
  await expect(action("SV 视频广告同步")).toBeDisabled();
  await action("SB 品牌广告同步").click();
  const inputs = page.locator(".ant-modal .ant-picker input");
  await inputs.nth(0).fill("2026-03-08");
  await inputs.nth(0).press("Enter");
  await inputs.nth(1).fill("2026-03-09");
  await inputs.nth(1).press("Enter");
  await expect(inputs.nth(1)).toHaveValue("2026-03-09");
  expect(posted).toEqual([]);
  const pending = page.waitForRequest((req) => req.method() === "POST" && req.url().includes("/sync-configs/"));
  await page.getByRole("button", { name: "确认执行" }).click();
  const request = await pending;
  expect(new URL(request.url()).pathname).toBe("/api/integrations/sync-configs/config-Sb/backfill");
  expect(request.postDataJSON()).toMatchObject({
    window_start: "2026-03-08T00:00:00-08:00", window_end: "2026-03-09T23:59:59-07:00",
  });
  await expect.poll(() => posted.length).toBe(1);
});
