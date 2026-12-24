import { expect, test } from "@playwright/test";

test.use({ viewport: { width: 1366, height: 768 } });
test("WFS 账期分类定位、返回和大批差异不挤占明细", async ({ page }) => {
  const period = {
    bill_month: "2026-12",
    store_id: "123",
    store_code: "CNTEST",
    store_name: "CNTEST",
    report_key: "rk-1",
    report_date: "2026-12-18",
    period_start_date: "2026-12-01",
    period_end_date: "2026-12-14",
  };
  const item = {
    fee_type: "LostInventory",
    bill_amount: "-100.0000",
    report_amount: "-98.0000",
    delta: "-2.0000",
    bill_rows: 1,
    report_rows: 1,
    status: "diff",
  };
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path === "/api/auth/me")
      data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_names: [], role_keys: [] };
    else if (path.endsWith("/fee-types")) data = [{ code: "LostInventory", name: "库存丢失", source: "settlement" }];
    else if (path.endsWith("/periods")) data = { items: [period] };
    else if (path.endsWith("/reconciliation"))
      data = {
        months: ["2026-12"],
        items: [{ ...period, ...item, categories: [item], differences: 1, missing_sources: [], unresolved: 0 }],
        total: 1,
        counts: { diff: 1 },
      };
    else if (path.endsWith("/checks"))
      data = {
        items: Array.from({ length: 100 }, (_, i) => ({
          ...period,
          ...item,
          fee_type: "LostInventory" + i,
          lingxing_amount: "-100.0000",
        })),
      };
    else if (path.endsWith("/lines"))
      data = {
        items: [
          {
            ...period,
            ...item,
            id: "x",
            fee_source: "settlement",
            msku: "TEST-SKU",
            gtin: "123",
            amount_usd: "-98.0000",
            children: [],
            attribution: "matched",
            transaction_date: "2026-12-09",
            date_charged: "2026-12-11",
          },
        ],
        page: 1,
        page_size: 50,
        total: 1,
      };
    else if (path.endsWith("/summary")) data = { items: [], total_amount_usd: "-98.0000", by_attribution: [] };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees");
  await page.getByRole("button", { name: "1 类" }).click();
  await expect(page.getByText("只看差异")).toBeVisible();
  const req = page.waitForRequest((r) => r.url().includes("/lines?"));
  await page.getByRole("button", { name: "查看明细" }).click();
  const params = new URL((await req).url()).searchParams;
  expect([params.get("store_id"), params.get("report_key"), params.get("fee_type")]).toEqual([
    "123",
    "rk-1",
    "LostInventory",
  ]);
  const row = page.locator(".ant-table-body tr[data-row-key=x]").first();
  await expect(row).toBeInViewport();
  await page
    .getByRole("button", { name: /重\s*置/ })
    .first()
    .click();
  await expect(row).toBeInViewport();
  await page.getByRole("button", { name: "返回账期列表" }).click();
  await page.getByRole("button", { name: "费用明细" }).first().click();
  await expect(row).toBeInViewport();
  const before = await row.boundingBox();
  await page.getByRole("button", { name: "查看差异" }).click();
  await expect(page.getByRole("dialog", { name: "差异核实" })).toBeVisible();
  expect((await row.boundingBox())?.y).toBe(before?.y);
  await page.keyboard.press("Escape");
  await expect(row).toBeInViewport();
  expect(errors).toEqual([]);
});
