import { test, expect } from "@playwright/test";

test("Listing 单条、批量、已有跳过、失败仅重试 WFS", async ({ page }) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(30000);
  const submitted: {
    lines: { price: number; msku: string }[];
    targets: string[];
  }[] = [];
  const retried: string[][] = [];
  let checks = 0;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let waiting = true;
  await page.addInitScript(() =>
    localStorage.setItem("szzsbj_auth_token", "synthetic-listing-match"),
  );
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    const json = (data: unknown) =>
      route.fulfill({
        json: {
          success: true,
          data,
          error: null,
          request_id: "listing-match",
          meta: { page: 1, page_size: 20, total: 2, total_count: 2 },
        },
      });
    if (path === "/api/auth/me")
      return json({
        id: 7,
        username: "fixture",
        display_name: "验收",
        role_keys: [],
        role_names: [],
        is_super_admin: true,
        permissions: [
          "*",
          "page:products:listing-management:view",
          "action:products:listing-management:cross-sell",
        ],
      });
    if (path === "/api/listings/walmart")
      return json({
        items: ["sku1", "sku2"].map((id, i) => ({
          id,
          source_account_ref: "test",
          store_id: "1",
          store_name: "CN2602",
          item_id: String(i + 200),
          local_sku: id,
          msku: id + "-1B",
          title: "15 Pack Jars",
          tags: [],
          sale_price_amount: "22.99",
        })),
      });
    if (path.endsWith("/preview"))
      return json([
        { id: "2", code: "HK2615", name: "HK2615", skip: ["sku1"] },
        { id: "3", code: "HK2614", name: "HK2614", skip: [] },
      ]);
    if (path.endsWith("/submit")) {
      submitted.push(route.request().postDataJSON());
      return json({ queued: 1 });
    }
    if (path.endsWith("/recheck/pending")) {
      checks++;
      return json({ queued: 1 });
    }
    if (path.endsWith("/records")) {
      const status = new URL(route.request().url()).searchParams.get("status");
      if (status === "failed" && waiting) await gate;
      if (status === "running")
        return json({
          items: [
            {
              id: "pending",
              actor_name: "验收",
              phase: "match",
              status: "review",
              retryable: false,
              can_check: true,
              sku: "sku2",
              history: [],
              msku: "sku2-1U",
              price: "41.39",
              created_at: "2026-12-30T01:02:03Z",
            },
          ],
          total: 1,
          counts: { all: 2, failed: 1, running: 1 },
        });
      return json({
        items: [
          {
            id: "job",
            actor_name: "验收",
            phase: "convert",
            status: "failed",
            retryable: true,
            sku: "sku1",
            history: [],
            msku: "sku1-1U",
            price: "41.38",
            created_at: "2026-12-30T01:02:03Z",
          },
        ],
        total: 1,
        counts: { all: 2, failed: 1, running: 1 },
        stores: ["HK2614"],
        actors: ["验收"],
      });
    }
    if (path.endsWith("/retry")) {
      expect(route.request().postDataJSON().confirmed).toBe(true);
      retried.push(route.request().postDataJSON().ids);
      return json({ queued: 1 });
    }
    return json({ items: [], total: 2, options: [], tags: [] });
  });
  await page.goto("/#/products/listing-management");
  await page.getByRole("button", { name: "跟卖", exact: true }).first().click();
  const dialog = page.getByRole("dialog").last();
  await expect(dialog.getByLabel("sku1 跟卖MSKU")).toHaveValue("sku1-1U");
  await expect(dialog.getByLabel("sku1 跟卖售价")).toHaveValue("41.39");
  await expect(dialog.getByRole("checkbox", { name: /HK2615/ })).toBeDisabled();
  await dialog.getByText("HK2614", { exact: true }).click();
  await dialog.getByText("展开", { exact: true }).click();
  await dialog.getByLabel("sku1 HK2614 分店价").fill("44.99");
  await dialog.getByLabel("sku1 跟卖售价").fill("43.98");
  await expect(dialog.getByRole("button", { name: "确认跟卖" })).toBeDisabled();
  await dialog.getByLabel("sku1 跟卖售价").fill("43.99");
  await dialog.getByLabel("sku1 跟卖MSKU").fill("sku1-2U");
  await dialog.getByText("确认跟卖").click();
  await page.getByText(/已核实件数/).click();
  await page.getByText("确认提交", { exact: true }).click();
  await expect(page.getByText("重试 WFS", { exact: true })).toBeVisible();
  const drawer = page.locator(".ant-drawer-content").last();
  await expect(drawer.getByRole("tab")).toHaveCount(5);
  await drawer.getByRole("tab", { name: "失败 1" }).click();
  const retry = drawer.getByRole("button", { name: "重试 WFS" });
  const batchRetry = drawer.getByRole("button", { name: "批量重试" });
  await expect(retry).toBeDisabled();
  await expect(batchRetry).toBeDisabled();
  waiting = false;
  release();
  await expect(retry).toBeEnabled();
  await expect(batchRetry).toBeEnabled();
  await drawer.getByText("详情", { exact: true }).click();
  await expect(drawer.getByText("收起", { exact: true })).toBeVisible();
  expect(submitted[0].lines[0]).toMatchObject({
    overrides: { "3": 44.99 },
    price: 43.99,
    msku: "sku1-2U",
  });
  await page.getByText("重试 WFS", { exact: true }).click();
  await page.getByText("确认重试", { exact: true }).click();
  await expect.poll(() => retried).toEqual([["job"]]);
  await drawer.getByRole("tab", { name: "处理中 1" }).click();
  await drawer.getByText("核实结果", { exact: true }).click();
  await expect.poll(() => checks).toBe(1);
  expect(retried).toEqual([["job"]]);
  await page.locator(".ant-drawer-close").last().click();
  await page
    .locator("th.ant-table-selection-column .ant-checkbox-wrapper")
    .first()
    .click();
  await page.getByText("批量操作", { exact: true }).first().click();
  await page.getByText("批量跟卖", { exact: true }).first().click();
  await expect(dialog.getByText("HK2615", { exact: true })).toBeVisible();
  await dialog.getByText("全选").click();
  await expect(dialog.getByText(/预计提交/)).toContainText("跳过 1 条");
  await dialog.getByText("分店价", { exact: true }).first().click();
  await expect(dialog.getByLabel("sku1 HK2614 分店价")).toHaveCount(1);
  await dialog.getByText("确认跟卖").click();
  await page.getByText(/已核实件数/).click();
  await page.getByText("确认提交", { exact: true }).click();
  await expect.poll(() => submitted.length).toBe(2);
  expect(submitted[1].targets).toEqual(["2", "3"]);
});
