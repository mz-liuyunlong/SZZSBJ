import { expect, test } from "@playwright/test";

test("WFS 日志区分单步调度和同批店铺", async ({ page }) => {
  const task = {
    id: "wfs", interface_key: "walmartWfsFeeReports", provider: "walmart",
    display_name: "沃尔玛 WFS 费用报表自动拉取", request_kind: "offset_page", outbound_enabled: true,
  };
  const report = {
    store_code: "CN9901", report_type: "SETTLEMENT", period_start: "2026-11-13",
    period_end: "2026-12-27", status: "imported", error_code: null, next_action_at: null,
    submitted_at: "2026-12-28T00:00:00Z", finished_at: "2026-12-28T01:31:00Z",
    rows_new: 5, rows_duplicate: 517,
  };
  const run = {
    id: "report-run", interface_id: task.id, interface_key: task.interface_key,
    provider: task.provider, source_account_ref: "fixture", config_id: "config",
    trigger_type: "schedule", status: "succeeded", error_code: null, started_at: "2026-12-28T01:30:00Z",
    finished_at: "2026-12-28T01:30:02Z", work_items_succeeded: 0, work_items_failed: 0,
    records_seen: 0, records_written: 1, wfs_reports: [report],
    wfs_batch_reports: [report, { ...report, store_code: "HK9902", status: "submitted",
      download_ready: true, finished_at: null, rows_new: null, rows_duplicate: null }],
  };
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    const fixtures: Record<string, unknown> = {
      "/api/auth/me": { id: 1, username: "fixture", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] },
      "/api/integrations/interfaces": { items: [task] },
      "/api/integrations/sync-configs": { items: [{ id: "config", interface_id: task.id, source_account_ref: "fixture", is_enabled: true }] },
      "/api/integrations/sync-tasks/dashboard": { latest_runs: [run], today_stats: [] },
      "/api/integrations/sync-runs": { items: [run] },
      "/api/integrations/sync-anomalies": { items: [] },
    };
    await route.fulfill({ json: { success: true, data: fixtures[path] ?? { items: [] }, error: null, meta: {}, request_id: "fixture" } });
  });

  await page.goto("/#/data-center/task-center");
  await page.getByRole("row").filter({ hasText: task.display_name }).getByRole("button", { name: "日志" }).click();
  await page.getByRole("button", { name: "详情", exact: true }).click();
  const detail = page.getByRole("dialog").filter({ hasText: "复制诊断信息" });
  await expect(detail.getByText("进行中", { exact: true })).toBeVisible();
  await expect(detail.getByText(/同批进度 · 2 家店/)).toBeVisible();
  await expect(detail.getByText("成功 0，失败 0")).toHaveCount(0);
  await detail.getByRole("tab", { name: "同批店铺" }).click();
  await expect(detail.getByRole("row").filter({ hasText: "HK9902" })).toContainText("待下载");
  await expect(detail.getByRole("row").filter({ hasText: "CN9901" })).toContainText("5 / 517");
  await detail.getByRole("tab", { name: "本次执行" }).click();
  await expect(detail.getByRole("tabpanel").getByText("HK9902")).toHaveCount(0);
  await detail.getByRole("tab", { name: "事件时间线" }).click();
  await expect(detail.getByText("CN9901 · 结算 · 已提交")).toBeVisible();
  await detail.getByRole("tab", { name: "诊断建议" }).click();
  await expect(detail.getByText("如何判断是否完成")).toBeVisible();
});
