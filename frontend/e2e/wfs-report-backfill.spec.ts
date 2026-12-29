import { expect, test } from "@playwright/test";

test("财务 WFS 在确认后只提交预览的店铺与账期", async ({ page }) => {
  const preview = {
    store_id: "101",
    store_code: "CN2501",
    report_type: "WFS_STORAGE_FEE",
    start: "2026-11-14",
    end: "2026-11-27",
  };
  const storage = { store_id: "101", start: preview.start, end: preview.end };
  const another = { ...storage, store_id: "102" };
  const settlement = { ...preview, start: "2026-11-01", report_type: "SETTLEMENT", end: "2026-11-14" };
  const dates = { start: settlement.start, end: settlement.end };
  const submitted: unknown[] = [];
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path.endsWith("/auth/me"))
      data = {
        id: 1,
        username: "fixture",
        is_super_admin: true,
        permissions: ["*"],
        role_keys: [],
        role_names: [],
      };
    if (path.endsWith("/interfaces"))
      data = {
        items: [
          {
            id: "wfs",
            interface_key: "walmartWfsFeeReports",
            provider: "walmart",
            display_name: "沃尔玛 WFS 费用报表自动拉取",
            request_kind: "offset_page",
            outbound_enabled: true,
          },
        ],
      };
    if (path.endsWith("/sync-configs"))
      data = {
        items: [
          {
            id: "config-wfs",
            interface_id: "wfs",
            source_account_ref: "test",
            is_enabled: true,
            schedule_enabled: false,
            max_attempts: 1,
          },
        ],
      };
    if (path.endsWith("/dashboard"))
      data = {
        latest_runs: submitted.length
          ? [
              {
                id: "wfs-run",
                config_id: "config-wfs",
                interface_id: "wfs",
                provider: "walmart",
                interface_key: "walmartWfsFeeReports",
                source_account_ref: "test",
                trigger_type: "backfill",
                status: "succeeded",
                records_seen: 2,
                records_written: 1,
                queued_at: "2026-12-22T06:06:34Z",
                created_at: "2026-12-22T06:06:34Z",
                wfs_reports: [settlement, preview].map((r, i) => ({
                  store_code: r.store_code,
                  report_type: r.report_type,
                  period_start: r.start,
                  period_end: r.end,
                  status: i === 0 ? "queued" : "submitted",
                  error_code: i === 0 ? "WFS_REPORT_HTTP_400" : null,
                })),
              },
            ]
          : [],
        today_stats: [],
      };
    if (path.endsWith("/wfs-report-options"))
      data = {
        stores: { "101": "CN2501", "102": "HK2612" },
        store_names: { "101": "CN2501-掌上便捷", "102": "测试二店" },
        storage_periods: [
          { ...storage, state: "missing" },
          { ...another, state: "missing" },
          { store_id: "101", start: "2026-10-31", end: "2026-11-13", state: "covered" },
        ],
        schedule_cron: "30 16 * * *",
        diagnostic: null,
      };
    if (path.endsWith("/wfs-report-preview")) {
      const both = !!req.postDataJSON().settlement;
      const all = req.postDataJSON().store_ids.length === 2;
      expect(req.postDataJSON()).toEqual({
        store_ids: all ? ["101", "102"] : ["101"],
        storage_periods: all ? [storage, another] : [storage],
        ...(both ? { settlement: dates } : {}),
      });
      const second = { ...preview, store_id: "102", store_code: "HK2612" };
      data = (both ? [settlement, preview] : all ? [preview, second] : [preview]).map((row) => ({
        ...row,
        action: "check_provider",
      }));
    }
    if (path.endsWith("/wfs-report-backfill")) {
      submitted.push(req.postDataJSON());
      data = { run_id: "fixture" };
    }
    await route.fulfill({
      json: { success: true, data, error: null, meta: null, request_id: "fixture" },
    });
  });
  await page.goto("/#/data-center/task-center");
  const helpOpened = page.waitForEvent("popup");
  await page.getByRole("button", { name: "帮助", exact: true }).click();
  const help = await helpOpened;
  await expect(help.getByRole("heading", { name: "沃尔玛 WFS 费用报表补拉" })).toBeVisible();
  await help.close();
  await page
    .locator("tr")
    .filter({ hasText: "WFS 费用报表" })
    .getByRole("button", { name: "立即同步" })
    .click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/只设 00:30/)).toBeVisible();
  await dialog.getByRole("button", { name: "全选（2）" }).click();
  await expect(dialog.getByText("HK2612 · 测试二店")).toBeVisible();
  await dialog
    .locator(".ant-select")
    .first()
    .locator(".ant-select-selection-item-remove")
    .last()
    .click();
  await dialog.getByRole("combobox").click();
  await dialog.getByRole("combobox").fill("掌上");
  await expect(page.locator(".ant-select-item-option")).toHaveCount(1);
  await dialog.getByRole("combobox").press("Escape");
  await dialog.getByText("仓储费报表", { exact: true }).click();
  const picker = dialog.getByRole("combobox").last();
  await picker.click();
  await expect(page.locator(".ant-select-item-option").filter({ hasText: "已覆盖" })).toHaveClass(
    /disabled/
  );
  await page.locator(".ant-select-item-option").filter({ hasText: "2026-11-14 ～ 2026-11-27" }).click();
  await picker.press("Escape");
  await dialog.getByLabel("补拉原因").fill("十一月核对");
  await dialog.getByRole("button", { name: "预览范围" }).click();
  await expect(dialog.getByRole("listitem")).toContainText(
    "CN2501-掌上便捷 · 仓储 · 2026-11-14 ～ 2026-11-27"
  );
  await dialog.getByRole("button", { name: "全选（2）" }).click();
  await dialog.getByRole("button", { name: "预览范围" }).click();
  await expect(dialog.getByRole("listitem")).toHaveCount(2);
  await expect(dialog.getByRole("listitem").last()).toContainText("HK2612 · 测试二店");
  await dialog
    .locator(".ant-select")
    .first()
    .locator(".ant-select-selection-item-remove")
    .last()
    .click();
  await dialog.getByText("结算报表", { exact: true }).click();
  await expect(dialog.getByRole("button", { name: "确认补拉" })).toHaveCount(0);
  const days = dialog.locator(".ant-picker-range input");
  await days.nth(0).click();
  await days.nth(0).fill(dates.start);
  await days.nth(0).press("Enter");
  // RangePicker 异步切换当前编辑端，提前填写会把结束日期写回起始框。
  await expect(days.nth(1)).toBeFocused();
  await days.nth(1).fill(dates.end);
  await days.nth(1).press("Enter");
  await expect(days.nth(0)).toHaveValue(dates.start);
  await expect(days.nth(1)).toHaveValue(dates.end);
  await expect(dialog.getByRole("button", { name: "预览范围" })).toBeEnabled();
  await dialog.getByRole("button", { name: "预览范围" }).click();
  await expect(dialog.getByRole("listitem")).toHaveText([
    /CN2501-掌上便捷 · 结算 · 2026-11-01 ～ 2026-11-14/,
    /CN2501-掌上便捷 · 仓储 · 2026-11-14 ～ 2026-11-27/,
  ]);
  expect(submitted).toEqual([]);
  await dialog.getByRole("button", { name: "确认补拉" }).click();
  await expect.poll(() => submitted.length).toBe(1);
  await expect(page.getByText("失败待重试 1", { exact: true })).toBeVisible();
  await expect(page.getByText("等待平台生成 1", { exact: true })).toBeVisible();
  await page.getByText("失败待重试 1", { exact: true }).hover();
  await expect(page.getByRole("tooltip")).toContainText("WFS_REPORT_HTTP_400");
  expect(submitted[0]).toEqual({
    idempotency_key: expect.any(String),
    store_ids: ["101"],
    storage_periods: [storage],
    reason: "十一月核对",
    settlement: dates,
    confirmed: [settlement, preview],
  });
});
