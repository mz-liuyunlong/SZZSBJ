import { expect, test } from "@playwright/test";

test("ADS 账单按店铺过滤、核对抵扣并查看活动明细", async ({ page }) => {
  await page.addInitScript(() =>
    localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()),
  );
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path === "/api/auth/me")
      data = {
        id: 1,
        username: "fixture",
        is_super_admin: true,
        permissions: ["*"],
        role_keys: [],
        role_names: [],
      };
    if (path === "/api/ads/billing/invoices")
      data = {
        stores: [
          {
            store_id: "fixture",
            store_code: "TEST01",
            store_name: "模拟店铺",
            advertiser_id: "123",
          },
          {
            store_id: "second",
            store_code: "TEST02",
            store_name: "第二店铺",
            advertiser_id: "456",
          },
        ],
        currency_code: "USD",
        last_success: "2026-12-01T09:00:00Z",
        invoices: ["10001", "10002"].map((invoice_id, i) => ({
          id: invoice_id,
          store_id: i ? "second" : "fixture",
          net_billable_amount: i ? "14.2500" : "13.2500",
          invoice_id,
          transaction_date: "2026-12-01",
          period_start: "2026-11-15",
          period_end: "2026-11-30",
          payment_status: "PAID",
          payment_method: i ? "CREDIT_CARD_PANGAEA" : "SELLER_CENTER_DEDUCTION",
          total_delivery_amount: "14.2500",
          amount: i ? "14.2500" : "13.2500",
          credit_amount: i ? "0.0000" : "1.0000",
          tax_amount: "0.0000",
        })),
      };
    if (path === "/api/ads/billing/invoices/10001")
      data = [
        {
          campaign_id: "2001",
          campaign_name: "模拟广告",
          source_system: "sp",
          source_system_id: "3001",
          charge: "14.2500",
          ad_spend: "14.2500",
        },
      ];
    await route.fulfill({
      json: {
        success: true,
        data,
        meta: {},
        error: null,
        request_id: "fixture",
      },
    });
  });
  await page.goto("/#/ads/sem/ads-billing");
  await expect(page.getByText("$27.50", { exact: true })).toBeVisible({
    timeout: 15000,
  });
  await page
    .getByText("全部店铺", { exact: true })
    .locator("..")
    .getByRole("combobox")
    .fill("模拟");
  await page
    .locator(".ant-select-item-option-content")
    .filter({ hasText: "模拟店铺（TEST01）" })
    .click();
  await expect(page.getByText("10002", { exact: true })).toHaveCount(0);
  await page.getByPlaceholder("搜索账单号").fill("10001");
  await expect(page.getByText("10001", { exact: true })).toBeVisible();
  await page.getByText("查看明细", { exact: true }).click();
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByText("模拟广告")).toBeVisible();
  await expect(drawer.getByText("模拟店铺（TEST01）")).toBeVisible();
  await expect(drawer.getByText(/投放总额.*14.25.*1.00.*13.25/)).toBeVisible();
  await drawer.getByPlaceholder(/搜索活动名称/).fill("notfound");
  await expect(drawer.getByText("模拟广告")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /重\s*置/ }).click();
  await expect(page.getByText("10002", { exact: true })).toBeVisible();
  await expect(page.getByText("PDF", { exact: true })).toHaveCount(0);
});
