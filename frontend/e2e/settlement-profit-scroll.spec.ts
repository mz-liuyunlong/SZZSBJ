import { expect, test } from "@playwright/test";

for (const height of [600, 900]) {
  test("结算利润可滚到店铺费用和对平，再返回筛选区 " + height, async ({ page }) => {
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
      } else if (path.endsWith("/reconcile")) {
        data = { items: ["first", "second"].map((period_key) => ({
          ...store, period_key, status: "unassigned_pending", detail: { ads: "partial", offsite_unmatched_usd: { sp: "12.30" } },
        })) };
      } else if (path.endsWith("/store-items")) {
        data = { items: [], total: 0 };
      } else if (path.endsWith("/adjustments")) {
        data = [];
      }
      await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
    });

    await page.goto("/#/finance/settlement-profit");
    await expect(page.getByText(/店铺结算利润（2 期）/)).toBeVisible();
    await expect(page.getByText(/本期未匹配消耗（未扣商品）SP \$12.30/)).toHaveCount(2);
    const note = page.getByText(/广告数据不全，商品利润/);
    await expect(note).toBeInViewport({ timeout: 15000 });
    const body = page.locator(".report-table-shell .ant-table-body");
    await expect(page.locator(".report-table-shell .ant-table-tbody > tr.ant-table-row").first()).toBeInViewport();
    await expect.poll(() => body.evaluate((el) => el.clientHeight)).toBeGreaterThan(100);
    await body.hover();
    await page.mouse.wheel(400, 0);
    await expect.poll(() => body.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);
    await page.mouse.wheel(0, 6000);
    await expect(page.locator(".report-table-shell .ant-table-tbody > tr.ant-table-row").last()).toBeInViewport();
    await note.hover();
    await page.mouse.wheel(0, 3000);
    await expect(page.getByRole("heading", { name: "店铺级费用：审核与待指定" })).toBeInViewport();
    await expect(page.getByText("待指定未清").last()).toBeInViewport();
    await page.getByRole("heading", { name: "对平（每店每期）" }).hover();
    await page.mouse.wheel(0, -5000);
    await expect(note).toBeInViewport();
  });
}
