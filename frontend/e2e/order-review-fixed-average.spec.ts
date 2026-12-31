import { expect, test } from "@playwright/test";

const PERIODS = [
  { store_id: "9001", store_name: "SYN01", period_key: "k1", report_date: "2026-11-17", period_start_date: null, period_end_date: null, bill_month: null, line_count: 1, pending_count: 1, auto_count: 0, first_passed_count: 0, final_passed_count: 0, rejected_count: 0, calc_version: 1, calculated_at: null },
  { store_id: "9002", store_name: "SYN02", period_key: "k2", report_date: "2026-11-17", period_start_date: null, period_end_date: null, bill_month: null, line_count: 1, pending_count: 1, auto_count: 0, first_passed_count: 0, final_passed_count: 0, rejected_count: 0, calc_version: 1, calculated_at: null },
];
const money = (amount: string, currency_code = "USD") => ({ amount, currency_code });
const line = (store_id: string, order: string) => ({
  id: order, review_id: `r-${order}`, store_id, period_key: store_id === "9001" ? "k1" : "k2", bill_month: "2026-11-01", line_key: order,
  line_kind: "sale", fulfillment_type: "seller", platform_order_no: order, order_line_no: "3", purchase_order_no: `129${order.slice(3)}`, gtin: null, item_id: "1001", sku: "SYN-SKU", msku: "SYN-SKU-1A",
  owner_id: null, posted_date: "2026-11-12", order_date: "2026-11-10", quantity: "1", transaction_types: [],
  sales: money("10"), refund: money("0"), promotion: money("0"), commission: money("-1"), return_fee: money("0"), tax_withheld: money("0"),
  wfs_fulfillment_fee: money("0"), mcf_fee: money("0"), settlement_amount: money("9"),
  purchase: null, head: null, last_leg: null, cost_total: null, cost_total_usd: null, profit_usd: null, fx_rate: null, fx_status: "final",
  cost_sources: [{ kind: "missing", scope_ref: `order:${order}`, quantity: "1" }], cost_entry_ids: [], reasons: ["self_fulfilled"], auto_passed: false,
  review_status: "pending", review_reasons: [], first_reviewed_by: null, first_reviewed_at: null, final_reviewed_by: null, final_reviewed_at: null, version: 1, calc_version: 1,
});


test("固定值显示整行参考额，财务核实每件单价后才能保存", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()));
  const writes: unknown[] = [];
  const average = (unit: string, total: string, currency = "CNY") => ({
    unit: money(unit, currency), total: money(total, currency), sample_quantity: "4",
    applicable_quantity: "2", can_prefill: currency === "CNY", reason: null,
  });
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = { items: [] };
    if (path === "/api/auth/me") data = {
      id: 1, username: "fixture", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [],
    };
    if (path.endsWith("/periods")) data = { items: PERIODS };
    if (path.endsWith("/lines/query")) data = { items: [{
      ...line("9001", "900001"), quantity: "2", reasons: ["fixed_value_manual"],
      cost_sources: [{ kind: "fixed_value", quantity: "2" }],
      purchase: writes.length ? money("38", "CNY") : null,
      fixed_value_suggestion: { start: "2026-08-01", end: "2026-10-31", amounts: {
        commission: average("-1.25", "-2.5", "USD"), last_leg: average("3", "6"),
        head: average("0.75", "1.5"), purchase: average("17.5", "35"),
      } },
    }, {
      ...line("9002", "900002"), quantity: "2", fulfillment_type: "wfs", reasons: ["fixed_value_manual"],
      cost_sources: [{ kind: "fixed_value", quantity: "2" }],
      commission: money("-2.10"), wfs_fulfillment_fee: money("-4.75"),
      fixed_value_suggestion: { start: "2026-08-01", end: "2026-10-31", amounts: {
        wfs_fulfillment_fee: average("-2.75", "-5.50", "USD"),
      } },
    }] };
    if (req.method() === "PUT") {
      writes.push(req.postDataJSON());
      data = { queued_periods: 1 };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: { total: 2 }, request_id: "mock" } });
  });
  await page.goto("/#/finance/order-review");
  const hints = page.locator(".fin-or__average");
  await expect(hints).toHaveCount(3, { timeout: 15000 });
  await expect(hints.filter({ hasText: "¥35.00" })).toBeVisible();
  await expect(hints.filter({ hasText: "¥1.50" })).toBeVisible();
  await expect(page.getByText("$-2.50", { exact: true })).toHaveCount(0);
  await expect(page.getByText("$-1.00", { exact: true })).toBeVisible();
  await expect(hints.filter({ hasText: "¥6.00" })).toBeVisible();
  await expect(page.getByText("$-4.75", { exact: true })).toBeVisible();
  await expect(page.getByText("$-5.50", { exact: true })).toHaveCount(0);
  const edit = page.locator(".fin-or__cost-cell").filter({ hasText: "¥35.00" })
    .getByRole("button", { name: "改采购价", exact: true });
  await edit.click();
  const input = page.getByRole("spinbutton", { name: "采购价" });
  await expect(input).toHaveValue(/^17[.]50*$/);
  await page.getByRole("button", { name: /取\s*消/ }).click();
  expect(writes).toEqual([]);
  await edit.click();
  await input.fill("19");
  await page.getByRole("button", { name: /确\s*定/ }).click();
  await expect(page.getByText("¥38.00", { exact: true })).toBeVisible();
  expect(writes).toEqual([{ field: "purchase", value: "19.0000", expected_entry_id: null }]);
});

test("无来源点铅笔才查参考，取消不写入，手动输入不被迟到的结果覆盖", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()));
  let reads = 0;
  const writes: unknown[] = [];
  let release!: () => void;
  const blocked = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = { items: [] };
    if (path === "/api/auth/me") data = {
      id: 1, username: "fixture", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [],
    };
    if (path.endsWith("/periods")) data = { items: PERIODS };
    if (path.endsWith("/lines/query")) data = { items: ["900001", "900002"].map((id) => ({
      ...line(id === "900001" ? "9001" : "9002", id), fulfillment_type: "wfs", reasons: ["cost_missing"],
    })) };
    if (path.endsWith("/missing-reference")) {
      reads++;
      if (path.includes("900002")) await blocked;
      data = { source: "history", basis: "历史流水 · 发货单 SP-TEST", purchase: money("13.4567", "CNY"), head: money("2", "CNY") };
    }
    if (req.method() === "PUT") {
      writes.push(req.postDataJSON());
      data = { queued_periods: 1 };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: { total: 2 }, request_id: "mock" } });
  });
  await page.goto("/#/finance/order-review");
  const pencil = page.getByRole("button", { name: "改采购价", exact: true });
  await expect(pencil).toHaveCount(2);
  expect(reads).toBe(0);
  await pencil.first().click();
  const input = page.getByRole("spinbutton", { name: "采购价" });
  await expect(input).toHaveValue("13.4567");
  await page.getByRole("button", { name: /取\s*消/ }).click();
  expect(writes).toEqual([]);
  await expect(input).toHaveCount(0);
  await pencil.last().click();
  await input.fill("17");
  release();
  await expect(page.getByText(/历史流水 · 发货单 SP-TEST/)).toBeVisible();
  await expect(input).toHaveValue(/^17([.]0+)?$/);
  await page.getByRole("button", { name: /确\s*定/ }).click();
  await expect.poll(() => writes).toEqual([{ field: "purchase", value: "17.0000", expected_entry_id: null }]);
});
