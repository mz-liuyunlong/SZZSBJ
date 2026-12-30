import { test, expect } from "@playwright/test";

test("广告组按商品查询时保留全部同组 ID，并可重试和复制", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.addInitScript(() =>
    localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()),
  );
  let fail = true;
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (url.pathname === "/api/auth/me")
      data = {
        id: 1,
        username: "fixture",
        is_super_admin: true,
        permissions: ["*"],
        role_keys: [],
        role_names: [],
      };
    if (url.pathname === "/api/ads/ad-groups/items") {
      if (fail) {
        return route.fulfill({ status: 500, json: { success: false } });
      }
      data = {
        total: 1,
        stores: [{ id: "1", name: "测试店" }],
        rows: [
          {
            source_account_ref: "fixture",
            advertiser_id: "1",
            campaign_id: "2",
            campaign_name: "测试活动",
            ad_group_id: "3",
            ad_group_name:
              url.searchParams.get("item_id") === "001" ? "命中的组" : "测试组",
            stores: ["测试店"],
            item_ids: ["001", "002", "003", "004"],
            observed_at: "2026-01-02T12:00:00Z",
          },
        ],
      };
    }
    await route.fulfill({
      json: {
        success: true,
        data,
        error: null,
        meta: null,
        request_id: "test",
      },
    });
  });
  await page.goto("/#/ads/campaigns");
  await page.getByRole("tab", { name: "广告组", exact: true }).click();
  await expect(page.getByText(/广告组加载失败/)).toBeVisible();
  fail = false;
  await page.getByRole("button", { name: /重\s*试/ }).click();
  await expect(page.getByRole("cell", { name: /测试组/ })).toBeVisible();
  await page.getByPlaceholder("完整 Item ID").fill("001");
  await page.getByRole("button", { name: /查\s*询/ }).click();
  await expect(page.getByRole("cell", { name: /命中的组/ })).toBeVisible();
  await page.getByText("展开全部 4 个").click();
  await expect(page.getByText("004", { exact: true })).toBeVisible();
  await page.getByText("共 4 个", { exact: true }).locator("button").click();
  await expect
    .poll(() =>
      page.evaluate(async () =>
        (await navigator.clipboard.readText()).replace(/\r\n/g, "\n"),
      ),
    )
    .toBe("001\n002\n003\n004");
});
