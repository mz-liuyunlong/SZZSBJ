import { expect, test } from "@playwright/test";

test("ADS 账单按店铺过滤、核对抵扣并查看活动明细", async ({ page }) => {
  await page.addInitScript(() =>
    localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()),
  );
  let combined = false;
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
    if (path === "/api/ads/billing/reconciliation") {
      const store = {
        store_id: "fixture",
        store_code: "TEST01",
        store_name: "模拟店铺",
        advertiser_id: "123",
      };
      const params = new URL(route.request().url()).searchParams;
      const empty = params.get("issue") === "支付失败";
      data = {
        stores: [store],
        total: empty ? 0 : 1,
        checked_at: "2026-12-01T01:00:00Z",
        totals: {
          invoices: 1,
          delivery: "14.25",
          credit: "1",
          tax: "0",
          due: "13.25",
          balance: "13.25",
          card: "0",
          observed: combined ? "14.25" : "13.25",
          settlement_credit: combined ? "1" : "0",
          observed_net: "13.25",
          pending: 0,
          failed: 0,
        },
        unlinked: [],
        cycles: empty
          ? []
          : [
              {
                store,
                start: "2026-11-15",
                end: "2026-11-30",
                delivery: "14.25",
                spend: null,
                difference: null,
                missing_days: 2,
                issues: ["消耗覆盖不足", "账单关联待确认"],
                invoices: [
                  {
                    invoice: {
                      id: "10001",
                      invoice_id: "10001",
                      store_id: "fixture",
                      payment_status: "PAID",
                      payment_method: "SELLER_CENTER_DEDUCTION",
                      transaction_date: "2026-12-01",
                      period_start: "2026-11-15",
                      period_end: "2026-11-30",
                      amount: "14.25",
                      total_delivery_amount: "14.25",
                      credit_amount: "1",
                      net_billable_amount: "13.25",
                      tax_amount: "0",
                    },
                    payment: "candidate",
                    payment_difference: "0.0000",
                    in_month: true,
                    included: true,
                    balanced: true,
                    due: "13.25",
                    charges: "14.25",
                    candidates: [
                      {
                        posted: "2026-11-29",
                        amount: combined ? "-14.25" : "-13.25",
                        settlement_credit: combined ? "1" : "0",
                        net_debit: "13.25",
                        is_credit: false,
                        credit_conflict: false,
                        complete: combined,
                        corroborated: true,
                        start: "2026-11-15",
                        end: "2026-11-29",
                      },
                    ],
                  },
                ],
              },
            ],
      };
    }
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
  await page.getByRole("tab", { name: "广告对账" }).click();
  await expect(page.getByText("缺 2 天")).toBeVisible();
  await expect(page.getByText("金额已对平 · 差额 $0.00")).toBeVisible();
  await expect(page.getByText("唯一同额候选")).toBeVisible();
  await expect(page.getByText(/初审、终审和核销由财务人员操作/)).toBeVisible();
  await expect(
    page.getByRole("button", { name: /初审|终审|核销/ }),
  ).toHaveCount(0);
  await expect(page.getByText("结算报表分页不全")).toBeVisible();
  await expect(page.getByText("缺少唯一平台行")).toHaveCount(0);
  await expect(page.getByText(/2026-11-29 · -\$13.25/)).toBeVisible();
  combined = true;
  await page.getByRole("button", { name: "刷新对账" }).click();
  await expect(page.getByText("扣款与抵扣组合候选")).toBeVisible();
  await expect(page.getByText("抵扣返还 +$1.00")).toBeVisible();
  await expect(page.getByText("净扣款 $13.25", { exact: true })).toBeVisible();
  await expect(page.getByText("金额已对平 · 差额 $0.00")).toBeVisible();
  await page.getByRole("button", { name: "活动明细" }).click();
  await expect(drawer.getByText("模拟广告")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("tab", { name: "差异明细" }).click();
  await page.getByRole("combobox", { name: "差异原因" }).click();
  await page
    .locator(".ant-select-item-option-content")
    .filter({ hasText: "支付失败" })
    .click();
  await expect(page.getByText("当前条件下没有对账记录")).toBeVisible();
});

test("没有财务查看权限时保留账单入口并隐藏对账", async ({ page }) => {
  await page.addInitScript(() =>
    localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()),
  );
  let requested = false;
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    if (path.includes("/reconciliation")) requested = true;
    const data =
      path === "/api/auth/me"
        ? {
            id: 2,
            username: "fixture",
            is_super_admin: false,
            permissions: ["page:ads:billing:view"],
            role_keys: [],
            role_names: [],
          }
        : path.endsWith("/invoices")
          ? {
              stores: [],
              invoices: [],
              last_success: null,
              currency_code: "USD",
            }
          : null;
    await route.fulfill({
      json: {
        success: true,
        data,
        error: null,
        meta: {},
        request_id: "fixture",
      },
    });
  });
  await page.goto("/#/ads/sem/ads-billing");
  await expect(page.getByPlaceholder("搜索账单号")).toBeVisible({
    timeout: 15000,
  });
  await expect(page.getByRole("tab", { name: "广告对账" })).toHaveCount(0);
  expect(requested).toBe(false);
});
