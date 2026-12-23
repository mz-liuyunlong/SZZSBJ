import { expect, test } from "@playwright/test";

for (const height of [600, 900]) {
  test("结算利润列表纵横滚动保留筛选及固定列 " + height, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height });
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      const store = { store_id: "demo", store_name: "测试店铺" };
      let data: unknown = null;
      if (path === "/api/auth/me") {
        data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
      } else if (path.endsWith("/summary")) {
        data = {
          items: Array.from({ length: 100 }, (_, i) => ({
            ...store, item_id: String(i + 1), sku: "TEST-" + i, flags: [], data_gaps: ["ad_sp"],
          })),
          store_profit: { profit_usd: "100.00", profit_cny: "700.00", ads_charged_usd: "13.00", ads_difference_usd: "4.00", pending_bill_usd: "-3.00", period_count: 2 },
          total: 148, store_columns: [], months: [], totals: { settlement_profit_usd: "123.45" },
        };
      } else if (path.endsWith("/stores")) {
        data = { items: [{ ...store, has_periods: true }] };
      }
      await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
    });

    await page.goto("/#/finance/settlement-profit");
    const period = page.getByRole("combobox", { name: "账期" });
    await expect(period).toBeAttached();
    await expect(page.getByText(/店铺级费用：审核与待指定|对平（每店每期）|店铺合计单列/)).toHaveCount(0);
    const body = page.locator(".report-table-shell .ant-table-body");
    await expect(page.locator(".report-table-shell .ant-table-tbody > tr.ant-table-row").first()).toBeInViewport();
    await expect.poll(() => body.evaluate((el) => el.clientHeight)).toBeGreaterThan(100);
    await body.hover();
    await page.mouse.wheel(400, 0);
    await expect.poll(() => body.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);
    await page.mouse.wheel(0, 6000);
    await expect(page.locator(".report-table-shell .ant-table-tbody > tr.ant-table-row").last()).toBeInViewport();
    await expect(page.getByText("全部账期").first()).toBeInViewport();
    for (const name of ["SKU", "利润率"]) {
      await expect(page.getByRole("columnheader", { name: new RegExp("^" + name) }).first()).toBeInViewport();
    }
  });
}
