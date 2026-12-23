import { expect, test } from "@playwright/test";

test("WFS 部分成功显示写入数和逐单核对原因", async ({ page }) => {
  const code = "SYNC_WFS_V2_ORDER_REVIEW_REQUIRED";
  const task = {
    id: "wfs", interface_key: "wfsProfitOrder", provider: "lingxing",
    display_name: "WFS 结算费用同步", request_kind: "offset_page", outbound_enabled: true,
  };
  const run = {
    id: "review-run", interface_id: task.id, interface_key: task.interface_key,
    provider: task.provider, source_account_ref: "fixture", config_id: "config",
    trigger_type: "retry", status: "failed", error_code: code, started_at: "2026-10-01T01:00:00Z",
    finished_at: "2026-10-01T01:02:00Z", work_items_succeeded: 3, work_items_failed: 0,
    records_seen: 17, records_written: 5,
  };
  const anomaly = {
    id: "review", run_id: run.id, source_account_ref: "fixture", interface_key: task.interface_key,
    error_code: code, status: "pending", details: { reason: "multiple_sales" },
    store_id: "store", business_date: "2026-10-01", platform_order_no: "fixture-order",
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
      "/api/integrations/sync-anomalies": { items: [anomaly] },
    };
    await route.fulfill({ json: { success: true, data: fixtures[path] ?? { items: [] }, error: null, meta: {}, request_id: "fixture" } });
  });

  await page.goto("/#/data-center/task-center");
  await page.getByRole("row").filter({ hasText: task.display_name }).getByRole("button", { name: "日志" }).click();
  await page.getByRole("button", { name: "详情", exact: true }).click();
  const detail = page.getByRole("dialog").filter({ hasText: "复制诊断信息" });
  await expect(detail.locator(".ant-alert-warning")).toContainText("结算订单待核对");
  await expect(detail.getByText("读取 17 条，写入 5 条")).toBeVisible();
  await expect(detail.getByText("成功 3，失败 0")).toBeVisible();
  await detail.getByRole("tab", { name: "诊断建议" }).click();
  await expect(detail.getByText("核对 WFS 结算订单", { exact: true })).toBeVisible();
  await detail.getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("dialog", { name: /任务执行日志/ }).getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("button", { name: "异常中心" }).click();
  const row = page.getByRole("row").filter({ hasText: "fixture-order" });
  await expect(row).toContainText("匹配到多条销售记录");
  await row.getByRole("button", { name: "核对详情" }).click();
  await expect(page.getByRole("dialog").getByText("同一订单和 MSKU 匹配到多条销售记录")).toBeVisible();
});
