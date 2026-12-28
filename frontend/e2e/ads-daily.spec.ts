import { expect, test } from "@playwright/test";

test("ADS 按店展示回执和服务端采集步骤", async ({ page }) => {

  const task = {
    id: "wfs", interface_key: "walmartAdsBilling", provider: "walmart",
    display_name: "ADS 账单", request_kind: "offset_page", outbound_enabled: true,
  };
  const run = {
    id: "review-run", interface_id: task.id, interface_key: task.interface_key,
    provider: task.provider, source_account_ref: "ads:CN2501", config_id: "config",
    trigger_type: "retry", status: "succeeded", error_code: null, started_at: "2026-10-01T01:00:00Z",
    finished_at: "2026-10-01T01:02:00Z", work_items_succeeded: 3, work_items_failed: 0,
    records_seen: 17, records_written: 5, ads_billing_progress: "已入库",
    ads_execution: { store: "CN2501-测试店", progress: "已入库", received_at: "2026-10-01T01:02:00Z",
      inserted: 3, updated: 2, unchanged: 12, lines: 50 },
  };
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    const fixtures: Record<string, unknown> = {
      "/api/auth/me": { id: 1, username: "fixture", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] },
      "/api/integrations/interfaces": { items: [task] },
      "/api/integrations/sync-configs": { items: [{ id: "config", interface_id: task.id, source_account_ref: "ads:CN2501", is_enabled: true }] },
      "/api/integrations/sync-tasks/dashboard": { latest_runs: [run], today_stats: [] },
      "/api/integrations/sync-runs": { items: [run] },
      "/api/integrations/sync-runs/review-run": { ...run, ads_execution: { ...run.ads_execution,
        steps: [{ at: run.started_at, action: "查询账单列表", elapsed_ms: 3150, count: 17, http: 200 }] } },
    };
    await route.fulfill({ json: { success: true, data: fixtures[path] ?? { items: [] }, error: null, meta: {}, request_id: "fixture" } });
  });

  await page.goto("/#/data-center/task-center");
  await page.getByRole("row").filter({ hasText: "CN2501-测试店" }).getByRole("button", { name: "日志" }).click();
  await page.getByRole("button", { name: "详情", exact: true }).click();
  await expect(page.getByText("查询账单列表", { exact: true })).toBeVisible();
  await expect(page.getByText(/新增 3 张.*更新 2 张.*未变化 12 张.*明细 50 行/)).toBeVisible();
  await expect(page.getByText("3.15", { exact: true })).toBeVisible();
});
