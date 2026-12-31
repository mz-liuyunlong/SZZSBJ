import { expect, test } from "@playwright/test";

test("核对情况按权限读取，分页获取 WFS 并定位到店铺账期", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  test.setTimeout(90000);
  const calls: string[] = [];
  const store = { store_id: "1", store_name: "合成店", has_periods: true,
    periods: [{ period_key: "p/1", label: "第一期", value: "first" }] };
  await page.route("**/api/**", async route => {
    const { pathname: path, searchParams } = new URL(route.request().url());
    if (!path.startsWith("/api/")) return route.fallback();
    calls.push(path);
    const cny = searchParams.get("currency") === "CNY";
    const detail = searchParams.has("detail");
    const part = (amount: string, percent: string) => ({ amount, percent });
    if (path.endsWith("/periods/reconciliation") && !searchParams.has("report_key")) expect(searchParams.get("month")).toMatch(/^\d{4}-\d{2}$/);
    const data = path.endsWith("/auth/me") ? { id: 1, username: "synthetic", permissions: [
      "page:finance:settlement-profit:view", "page:finance:wfs-fees:view", "field:finance:wfs-fees:amount", "page:finance:order-review:view",
    ], role_keys: [], role_names: [] }
      : path.endsWith("/stores") ? { items: [store] }
      : path.endsWith("/order-review/periods") ? { items: [{ store_id: "1", period_key: "p/1", line_count: 3, pending_count: 3 }] }
      : path.endsWith("/wfs-fees/fee-types") ? []
      : path.endsWith("/wfs-fees/periods") ? { items: [{ ...store, report_key: "p/1", store_code: "TEST" }] }
      : path.endsWith("/wfs-fees/summary") ? { items: [], total_amount_usd: "0.00" }
      : path.endsWith("/periods/reconciliation") && searchParams.has("report_key") ? { items: [], total: 0 }
      : path.endsWith("/periods/reconciliation") ? { items: [{
        store_id: searchParams.get("page") === "2" ? "1" : "2", report_key: "p/1", review_status: "final_passed",
      }], total: 2 }
      : path.endsWith("/summary") ? {
        page: 1,
        bill_fx_status: searchParams.get("q") === "missing" ? "missing" : "final",
        bill_fx_rate: searchParams.get("q") === "missing" ? null : "7.1",
        platform_fee_issues: searchParams.get("q") === "missing" ? [] : ["disposal"],
        hidden_zero_rows: searchParams.get("hide_zero") === "true" ? 2 : 0,
        hidden_gap_rows: 1, items: [{ ...store, item_id: "1", sku: "TEST", flags: [], data_gaps: [],
        income_status: "current", display_fx_rate: searchParams.get("q") === "missing" ? null : "7.1", sales_revenue_usd: "50", sales_usd: "55", promotion_usd: "-10", shipping_usd: "2.60",
        net_profit_margin: "0.2", profit_margin: "0.2", cost_total_cny: "10",
        tax_withheld_usd: "-1.23", settlement_profit_usd: "10", settlement_profit_cny: "73",
        net_profit_usd: "10", net_profit_cny: "73", company_cost_usd: "0", company_cost_cny: "0",
        platform_fee_issues: searchParams.get("q") === "missing" ? [] : ["disposal"],
        other_platform_fees_usd: "-12.00", other_wfs_service_usd: "-9.00", platform_subsidy_usd: "2.40",
        display: {
          split: true, version: "a".repeat(64), ad_count: 3, cost_difference: false,
          fields: ["tax_withheld_usd", "settlement_profit_usd", "settlement_profit_cny", "other_platform_fees_usd", "sales_revenue_usd", "other_wfs_service_usd"],
          values: cny && searchParams.get("q") === "missing" ? {} : {
            sales_usd: "55", promotion_usd: "-10", offsite: "4", tax_withheld_usd: "-1.23",
            other_platform_fees_usd: cny ? "-85.2" : "-12", other_wfs_service_usd: "-9",
            sales_revenue_usd: cny ? "355" : "50", platform_subsidy_usd: "2.4",
          },
          components: {
            cost: { purchase_cny: part("1.12676", "80.00"), head_cny: part("0.1408", "10.00"), last_leg_cny: part("0.1408", "10.00") },
            offsite: { ad_sp_usd: part("6", "60.00"), ad_sb_usd: part("-3", "30.00"), ad_sv_usd: part("1", "10.00") },
            net: { profit: part("10", "100.00"), company: part("0", "0.00") },
            ...(detail ? {
              tax_withheld_usd: { 买家支付税费: part("1.23", "33.33"), 平台扣税: part("-2.46", "66.67") },
              settlement_profit_usd: { sales_usd: part("50", "55.56"), refund_usd: part("-40", "44.44") },
              settlement_profit_cny: { sales_usd: part("357", "55.69"), refund_usd: part("-284", "44.31") },
              other_platform_fees_usd: { customPromotionFee: part(cny ? "-63.9" : "-9", "75.00"), packingFee: part("-3", "25.00") },
              sales_revenue_usd: { 销售额: part(cny ? "390.5" : "55", "78.57"), 买家运费: part(cny ? "18.46" : "2.6", "3.71") },
              other_wfs_service_usd: { FoundInventory: part("-12", "80.00"), LostInventory: part("3", "20.00") },
            } : {}),
          },
        },
        fee_parts: !detail ? null : {
          tax_withheld_usd: { 买家支付税费: "1.23", 平台扣税: "-2.46" },
          settlement_profit_usd: { sales_usd: "50", refund_usd: "-40" },
          settlement_profit_cny: { sales_usd: "357", refund_usd: "-284" },
          other_platform_fees_usd: { customPromotionFee: "-9", packingFee: "-3" }, sales_revenue_usd: { 销售额: "55", 促销折扣: "-10", 买家运费: "2.60", 平台补贴: "2.40" }, other_wfs_service_usd: { FoundInventory: "-12", LostInventory: "3" } },
        quantity: "1", ad_sp_usd: "6", ad_sb_usd: "-3", ad_sv_usd: "1", purchase_cny: "8", head_cny: "1", last_leg_cny: "1",
        cost_total_usd: "1.41", cost_incomplete_lines: 0 }], total: 1 }
      : { items: [], total: 0 };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/settlement-profit");
  const popup = page.waitForEvent("popup");
  await page.getByRole("link", { name: "？帮助" }).click();
  const help = await popup;
  await expect(help.getByRole("heading", { name: "按账期查看" })).toBeVisible();
  await expect(help.getByText(/退货中心弃置费/)).toBeVisible();
  await expect(help.getByText(/去订单审核把成本补上/)).toBeVisible();
  await help.close();
  await page.getByRole("columnheader", { name: /^销售收益/ }).first().hover();
  const hint = page.getByRole("tooltip").filter({ hasText: "sales_revenue_usd" });
  await expect(hint.locator(".sp-hint__main")).toContainText("买家运费");
  await expect(hint.locator("strong")).toHaveText("销售收益");
  await page.getByRole("columnheader", { name: /^促销折扣/ }).first().hover();
  await expect(page.getByRole("tooltip")).toContainText("Promo Code");
  const handle = page.getByRole("separator", { name: "调整列宽：促销折扣" }).first();
  const width = Number(await handle.getAttribute("aria-valuenow"));
  await handle.press("ArrowRight");
  await expect.poll(async () => Number(await handle.getAttribute("aria-valuenow"))).toBeGreaterThan(width);
  await page.locator(".ant-table-tbody .ant-table-row").first().getByText(/4\.00/).first().hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "站外广告" })).toContainText("60.00%");
  await page.locator(".ant-table-tbody .ant-table-row").first().getByText(/1\.41/).first().hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "货本构成" })).toContainText("80.00%");
  await page.locator(".ant-table-tbody .ant-table-row").first().getByText(/9\.00/).first().click();
  const fees = page.locator(".ant-popover .sp-detail:visible").filter({ hasText: "库存找回冲回" });
  await expect(fees).toContainText("80.00%");
  await expect(fees).toContainText("库存丢失赔付");
  await expect(page.getByText(/已隐藏 2 行/)).toContainText("1 行有待补数据");
  await page.getByRole("button", { name: "显示全部" }).click();
  await expect(page.getByRole("checkbox", { name: "隐藏全零行" })).not.toBeChecked();
  await expect(page.getByText(/已隐藏 2 行/)).toHaveCount(0);
  await expect(page.getByText("1 USD = 7.1 CNY")).toBeVisible();
  const first = page.locator(".ant-table-tbody .ant-table-row").first();
  await expect(page.getByRole("columnheader", { name: /^打包费/ })).toHaveCount(0);
  await page.getByRole("columnheader", { name: /^其他平台费用/ }).first().hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "customPromotionFee" })).toBeVisible();
  await first.getByText(/12\.00/).first().click();
  const platform = page.locator(".ant-popover .sp-detail:visible").filter({ hasText: "其他平台费用明细" });
  await expect(platform).toContainText("75.00%");
  await expect(platform).toContainText("站外推广费（已计入）");
  await expect(platform).not.toContainText("样品费");
  await expect(page.getByText(/所选账期有库存弃置/)).toBeVisible();
  await expect(platform).toContainText("账期待核");
  await expect(platform).toContainText("已扣且未冲回的货本不再扣");
  await first.getByText(/1\.23/).first().click();
  const tax = page.locator(".ant-popover .sp-detail:visible").filter({ hasText: "代扣税构成" });
  await expect(tax).toContainText("66.67%");
  await expect(tax).toContainText("-2.46");
  await first.getByText(/10\.00/).last().click();
  await expect(page.locator(".ant-popover .sp-detail:visible").filter({ hasText: "结算利润构成" })).toContainText("55.56%");
  await first.getByText(/10\.00/).last().click();
  await first.getByText(/10\.00/).nth(1).hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "纯利构成" })).toContainText("公司分摊费用");
  await expect(page.getByRole("columnheader", { name: /^买家运费/ })).toHaveCount(0);
  await first.getByText(/50\.00/).first().click();
  const income = page.locator(".ant-popover .sp-detail:visible").filter({ hasText: "销售收益构成" });
  await expect(income).toContainText("买家运费");
  await expect(income).toContainText("2.60");
  await page.getByText("人民币", { exact: true }).click();
  await first.getByText(/73\.00/).last().click();
  await expect(page.locator(".ant-popover .sp-detail:visible").filter({ hasText: "结算利润构成" })).toContainText("-284.00");
  await first.getByText(/85\.20/).first().click();
  await expect(platform).toContainText("63.90");
  await first.getByText(/355\.00/).first().click();
  await expect(income).toContainText("390.50");
  await expect(income).toContainText("18.46");
  await expect(income).toContainText("78.57%");
  await expect(first.getByText("20.00%").first()).toBeVisible();
  await page.getByText("美元", { exact: true }).click();
  const search = page.getByPlaceholder("ItemID / SKU / MSKU");
  await search.fill("missing");
  await search.press("Enter");
  await expect(page.getByText(/缺资金汇率/)).toBeVisible();
  await expect(page.getByText(/所选账期有库存弃置/)).toHaveCount(0);
  await first.getByText(/12\.00/).first().click();
  await expect(platform).not.toContainText("样品费");
  await expect(platform).not.toContainText("账期待核");
  await expect(page.getByRole("link", { name: /资金汇率/ })).toHaveCount(0);
  await page.getByText("人民币", { exact: true }).click();
  await expect(first.getByText(/355\.00/)).toHaveCount(0);
  await expect(first.getByText(/73\.00/).last()).toBeVisible();
  await expect(first.getByText("缺汇率", { exact: true }).first()).toBeVisible();
  await expect(first.getByText(/10\.00/).first()).toBeVisible();
  const note = page.getByRole("region", { name: "数据核对情况" });
  await expect(note).toContainText("未初审 3行");
  await expect(note).toContainText("已审核 1期");
  await expect(note.getByRole("button", { name: /ADS/ })).toBeDisabled();
  expect(calls.some(path => path.endsWith("/reconcile"))).toBe(false);
  await note.getByText("查看明细").click();
  await page.getByRole("dialog").getByText("WFS", { exact: true }).click();
  const lines = page.waitForRequest(request => new URL(request.url()).pathname.endsWith("/wfs-fees/lines"));
  await page.getByRole("link", { name: /查看WFS/ }).click();
  const target = new URL((await lines).url()).searchParams;
  expect(target.get("store_id")).toBe("1");
  expect(target.get("report_key")).toBe("p/1");
  await expect(page.getByRole("button", { name: /返回账期列表/ })).toBeVisible();
  await expect(page).toHaveURL(/finance\/wfs-fees\?view=lines&store=1&key=p%2F1/);
});

test("广告账单差异分开提示，来源链接分别进入 ADS 和 SEM", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  const wfsReads: string[] = [];
  const store = { store_id: "1", store_name: "合成店", has_periods: true,
    periods: [{ period_key: "p1", label: "第一期", value: "first" }] };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.includes("/wfs-fees/")) wfsReads.push(path);
    if (!path.startsWith("/api/")) return route.fallback();
    const data = path.endsWith("/auth/me") ? { id: 1, username: "synthetic", permissions: [
      "page:finance:settlement-profit:view", "page:finance:wfs-fees:view", "page:ads:billing:view", "page:ads:sem-billing:view",
    ], role_keys: [], role_names: [] }
      : path.endsWith("/stores") ? { items: [store] }
      : path.endsWith("/reconcile") ? { items: [{ store_id: "1", period_key: "p1", detail: {
        ads: "observed", ad_period_coverage_gaps: [], offsite_pending_debits: 0, ad_unresolved_rows: 0,
        ad_spend_by_type: { sp: "2", sb: "3", sv: "4" }, offsite_ad_bill_usd: "-10",
        sem_bill_usd: "-3", sem_spend: "4", sem_pending_charges: [],
      } }] } : { items: [], total: 0, page: 1 };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/settlement-profit");
  const note = page.getByRole("region", { name: "数据核对情况" });
  await expect(note.getByText(/差异 \$1\.00/)).toHaveCount(2);
  await expect(note.getByRole("button", { name: /WFS 无权限/ })).toBeDisabled();
  expect(wfsReads).toEqual([]);
  await note.getByRole("button", { name: /站外广告/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("差额 $1.00");
  await expect(dialog.getByRole("link")).toHaveAttribute("href", "#/ads/sem/ads-billing");
  await dialog.getByText("站内 SEM", { exact: true }).click();
  await expect(dialog).toContainText("差额 -$1.00");
  await expect(dialog.getByRole("link")).toHaveAttribute("href", "#/ads/sem/billing");
});
