import { expect, test } from "@playwright/test";

for (const height of [600, 900]) {
  test("结算利润列表纵横滚动保留筛选及固定列 " + height, async ({ page }) => {
    test.setTimeout(90_000);
    await page.setViewportSize({ width: 1280, height });
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
    let queries = 0;
    let applied: string[] | null = null;
    const templates: { name: string; keys: string[] }[] = [];
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      const store = { store_id: "demo", store_name: "测试店铺" };
      let data: unknown = null;
      if (path === "/api/auth/me") {
        data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
      } else if (path.endsWith("/table-views")) {
        if (route.request().method() === "PUT") {
          const change = route.request().postDataJSON();
          if (change.name) templates.push(change);
          else applied = change.keys;
        }
        data = { applied, templates };
      } else if (path.endsWith("/export")) {
        return route.fulfill({
          contentType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          body: "synthetic",
        });
      } else if (path.endsWith("/summary")) {
        queries++;
        const params = new URL(route.request().url()).searchParams;
        const start = (Number(params.get("page")) - 1) * 100;
        expect(params.get("page_size")).toBe("100");
        data = {
          stats: { item_count: 2001, sku_count: 2001, missing: { offsite: 1 }, values: { sales_usd: "840" } },
          page: Number(new URL(route.request().url()).searchParams.get("page")),
          items: Array.from({ length: 2001 }, (_, i) => ({
            ...store, item_id: String(i + 1), sku: "TEST-" + i, flags: [], data_gaps: ["ad_sp"],
            // 保留收入与补贴缺明细的场景，其余费用有明确金额。
            sales_usd: i === 2000 ? "120" : "0", refund_usd: "0", promotion_usd: "0", commission_usd: "0",
            wfs_fulfillment_fee_usd: "0", return_fee_usd: "0", tax_withheld_usd: "0", mcf_fee_usd: "0",
            storage_fee_usd: "0", transfer_fee_usd: "0", review_accelerator_usd: "0", other_wfs_service_usd: "0",
            disposal_loss_usd: "0", cost_total_usd: "0", cost_total_cny: "0", display_fx_rate: "7",
            quantity: String(i + 1), settlement_profit_usd: i === 2000 ? "123.45" : "0", settlement_profit_cny: i === 2000 ? "850.67" : "0",
          })).sort((a,b) => params.get("sort_order") === "descend" ? Number(b.quantity) - Number(a.quantity) : 0).slice(start, start + 100),
          store_profit: { profit_usd: "100.00", profit_cny: "700.00", ads_charged_usd: "13.00", ads_difference_usd: "4.00", pending_bill_usd: "-3.00", period_count: 2 },
          bill_fx_rate: "7", bill_fx_status: "final", total: 2001, store_columns: [], months: [], totals: { quantity: "2003001", sales_usd: "120", sales_revenue_usd: "100", settlement_profit_usd: "123.45", settlement_profit_cny: "850.67", profit_margin: "1.2345" },
        };
      } else if (path.endsWith("/stores")) {
        data = { items: [{ ...store, has_periods: true }] };
      }
      await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
    });

    await page.goto("/#/finance/settlement-profit");
    const totals = page.locator("tfoot.ant-table-summary");
    await expect(totals).toContainText("合计（共 2,001 行）", { timeout: 30_000 });
    await expect(totals).toContainText("2,003,001");
    await expect(totals).toBeInViewport();
    await expect(totals).toContainText("123.45%");
    await expect(totals).toContainText("$123.45");
    const first = page.locator(".ant-table-row").first();
    await expect(first).toBeVisible();
    expect(await page.locator(".report-table-shell .ant-table-row").count()).toBeLessThan(100);
    const initialRequests = queries;
    const input = page.getByPlaceholder("ItemID / SKU / MSKU");
    const startInput = Date.now();
    await input.pressSequentially("TEST-99");
    await expect(input).toHaveValue("TEST-99");
    console.log("input-ms", height, Date.now() - startInput);
    expect(queries).toBe(initialRequests);
    await input.fill("");
    const quantity = page.getByRole("columnheader", { name: /^件数/ }).first();
    await quantity.click();
    await expect(first).toContainText("TEST-0");
    await quantity.click();
    await expect(first).toContainText("TEST-2000");
    await expect(totals).toContainText("2,003,001");
    await quantity.click();
    await expect(first).toContainText("TEST-0");
    await expect(first.getByText("缺明细", { exact: true })).toHaveCount(3);
    await expect(first.getByText("缺收益", { exact: true })).toHaveCount(2);
    await first.getByText("缺明细", { exact: true }).first().hover();
    await expect(page.getByRole("tooltip").filter({ hasText: "已有收入计算规则" })).toBeVisible();
    await expect(page.getByRole("checkbox", { name: "隐藏全零行" })).toBeChecked();
    await page.getByText("人民币", { exact: true }).click();
    await expect(totals).toContainText("¥840.00");
    await expect(totals).toContainText("¥850.67");
    const period = page.getByRole("combobox", { name: "账期" });
    await expect(period).toBeAttached();
    await expect(page.getByText(/店铺级费用：审核与待指定|对平（每店每期）|店铺合计单列/)).toHaveCount(0);
    await expect(page.getByText("ITS调拨费", { exact: true }).first()).toBeVisible();
    const body = page.locator(".report-table-shell .ant-table-tbody-virtual-holder");
    await expect(page.locator(".report-table-shell .ant-table-row").first()).toBeInViewport();
    await expect.poll(() => body.evaluate((el) => el.clientHeight)).toBeGreaterThan(100);
    await body.hover();
    await page.mouse.wheel(400, 0);
    await expect.poll(() => page.locator(".ant-table-header").first().evaluate(el => el.scrollLeft)).toBeGreaterThan(0);
    const startScroll = Date.now();
    await page.mouse.wheel(0, 6000);
    await expect(page.getByText("TEST-99", { exact: true })).toBeInViewport();
    console.log("scroll-ms", height, Date.now() - startScroll);
    await expect(totals.getByText("¥850.67")).toBeInViewport();
    await expect(page.getByText("全部账期").first()).toBeInViewport();
    for (const name of ["SKU", "结算利润率"]) {
      await expect(page.getByRole("columnheader", { name: new RegExp("^" + name) }).first()).toBeInViewport();
    }
    if (height === 900) {
      await page.getByRole("button", { name: "列配置" }).click();
      await page.getByLabel("显示列：件数", { exact: true }).uncheck();
      await page.getByRole("button", { name: "保存为新模板" }).click();
      await page.getByLabel("模板名称").fill("财务精简");
      await page.getByRole("button", { name: "保存模板" }).click();
      await expect.poll(() => templates[0]?.name).toBe("财务精简");
      await page.getByRole("button", { name: "保存并应用" }).click();
      await expect(quantity).toHaveCount(0);
      const [request, download] = await Promise.all([
        page.waitForRequest(req => req.url().endsWith("/export")),
        page.waitForEvent("download"),
        page.getByRole("button", { name: "导出 Excel" }).click(),
      ]);
      expect(request.postDataJSON()).toEqual({
        bill_month: expect.any(String), currency: "CNY", hide_zero: true, columns: templates[0].keys,
      });
      expect(templates[0].keys).not.toContain("quantity");
      expect(download.suggestedFilename()).toMatch(/xlsx$/);
      await page.reload();
      await expect(page.getByRole("button", { name: "导出 Excel" })).toBeEnabled();
      await expect(quantity).toHaveCount(0);
    }
  });
}

test("重算弹窗展示中文店铺与账期数量，单期提交后按该期刷新", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  const store = { store_id: "123", store_name: "CN2501-示例中文店", has_periods: true, periods: [
    { period_key: "p1", value: "2026-10-31/2026-11-13", label: "2026-10-31 ~ 2026-11-13" },
    { period_key: "p2", value: "2026-11-14/2026-11-27", label: "2026-11-14 ~ 2026-11-27" },
  ] };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    const data = path.endsWith("/auth/me") ? { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] }
      : path.endsWith("/stores") ? { items: [store] }
      : path.endsWith("/summary") ? { page: 1, items: [], total: 0, periods: store.periods, months: [] }
      : path.endsWith("/recalc") ? { status: "calculated", items_written: 1, elapsed_ms: 12 } : null;
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/settlement-profit");
  await page.getByRole("button", { name: /重\s*算/ }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("combobox", { name: "重算的店铺" }).click();
  await page.getByText(store.store_name, { exact: true }).last().click();
  await expect(dialog.getByText(/本次涉及 2 个账期/)).toBeVisible();
  await dialog.getByText("全部账期", { exact: true }).click();
  await page.getByText(store.periods[1].label, { exact: true }).last().click();
  await expect(dialog.getByText(/本次涉及 1 个账期/)).toBeVisible();
  await expect(page.locator(".ant-select-dropdown:visible")).toHaveCount(0);
  const request = page.waitForRequest(r => r.url().endsWith("/recalc"));
  const refreshed = page.waitForRequest(r => new URL(r.url()).searchParams.get("period") === store.periods[1].value);
  await dialog.getByRole("button", { name: "确认重算" }).click();
  expect((await request).postDataJSON()).toMatchObject({ store_id: "123", period_key: "p2" });
  expect(new URL((await refreshed).url()).searchParams.get("store_id")).toBe("123");
});

test("先显示当前页入账利润，完整明细到达后仍停留在用户选择的页", async ({ page }) => {
  test.setTimeout(60_000);
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  let release!: () => void;
  const waitForDetails = new Promise<void>(resolve => { release = resolve; });
  const store = { store_id: "123", store_name: "测试店铺", has_periods: true };
  const items = Array.from({ length: 1177 }, (_, i) => ({
    ...store, item_id: String(i + 1), sku: "FIRST-" + (i + 1), flags: [], data_gaps: [], quantity: "1",
    sales_usd: "10", settlement_profit_usd: "6", profit_margin: "0.6",
  }));
  let detailedRequests = 0;
  await page.route("**/api/**", async route => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (!pathname.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (pathname.endsWith("/auth/me")) {
      data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
    } else if (pathname.endsWith("/stores")) {
      data = { items: [store] };
    } else if (pathname.endsWith("/summary")) {
      const full = searchParams.get("platform_view") === "true";
      const n = Number(searchParams.get("page"));
      if (full) { detailedRequests++; await waitForDetails; }
      data = {
        page: n, total: items.length, months: [], store_columns: [],
        items: full ? items.slice((n - 1) * 100, n * 100).map(r => ({ ...r, profit_margin: "0.75", sales_revenue_usd: "8" })) : items.slice((n - 1) * 100, n * 100),
        totals: { settlement_profit_usd: "7062", sales_revenue_usd: "9416", profit_margin: "0.75" },
      };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/settlement-profit");
  const first = page.locator(".ant-table-row").first();
  try {
    await expect(first).toContainText("$6.00", { timeout: 15000 });
    await expect(first).not.toContainText("60.00%");
    await expect(page.locator("tfoot.ant-table-summary")).toHaveCount(0);
    await page.locator(".ant-pagination-item-2").click();
    await expect(first).toContainText("FIRST-101");
  } finally {
    release();
  }
  await expect(page.locator("tfoot.ant-table-summary")).toContainText("$7,062.00", { timeout: 15000 });
  await expect(first).toContainText("FIRST-101");
  await expect(first).toContainText("75.00%");
  expect(detailedRequests).toBe(2);
});
