import { expect, test } from "@playwright/test";

test.use({ viewport: { width: 1366, height: 768 } });
test("WFS 账期分类定位、返回和大批差异不挤占明细", async ({ page }) => {
  const period = {
    bill_month: "2026-12",
    store_id: "123",
    store_code: "CNTEST",
    store_name: "CNTEST-合成店铺",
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
    else if (path.endsWith("/amount-preview")) {
      data = {
        original: "-98.0000",
        before: "-98.0000",
        after: "-100.0000",
        category_before: "-2",
        category_after: "0",
        delta_before: "-2",
        delta_after: "0",
        portions: [],
        preview_token: "X".repeat(64),
      };
    } else if (path.endsWith("/amount-edits")) data = route.request().method() === "GET" ? [] : { version: 1 };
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
            report_amount_usd: "-98.0000",
            edited: false,
            edit_version: 0,
            edit_conflict: false,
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
  await expect(page.getByText("CNTEST-合成店铺", { exact: true }).first()).toBeVisible();
  await page.getByRole("combobox", { name: "账期", exact: true }).click();
  const picker = page.locator(".report-filter-select-dropdown:visible");
  await expect(picker.getByText(/账单日 2026-12-18.*2026-12-01 至 2026-12-14.*CNTEST/)).toBeVisible();
  await expect(picker.getByText(/1 家店/)).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /全部账期|超出容差|分类对账/ })).toHaveCount(0);
  await page
    .getByRole("button", { name: /^初\s*审/ })
    .first()
    .click();
  await expect(page.locator(".ant-dropdown:visible").getByRole("menuitem")).toHaveText([
    "初审通过",
    "退回（初审）",
    "撤销初审",
    "终审通过",
    "退回（终审）",
    "撤销终审",
  ]);
  await page.getByRole("menuitem", { name: "初审通过" }).click();
  await expect(page.getByText("该账期未启用人工审核，暂不能提交")).toBeVisible();
  await expect(page.getByRole("button", { name: "确认提交" })).toBeDisabled();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: /取\s*消/ })
    .click();
  await page.locator("thead input[type=checkbox]").first().check();
  await page.getByRole("button", { name: "批量审核（1）" }).click();
  await expect(page.locator(".ant-dropdown:visible").getByRole("menuitem")).toHaveText([
    "批量初审通过",
    "退回（初审）",
    "撤销初审",
    "批量终审通过",
    "退回（终审）",
    "撤销终审",
  ]);
  await page.keyboard.press("Escape");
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
  await page.getByRole("button", { name: "编辑金额" }).first().click();
  await page.getByLabel("调整后金额", { exact: true }).fill("-100.00");
  await page.getByLabel("平账原因").fill("合成核实");
  await page.getByLabel("凭证编号").fill("E-1");
  await page.getByRole("button", { name: "预览平账" }).click();
  await expect(page.getByText(/整期对账差额/)).toBeVisible();
  const saving = page.waitForRequest((r) => r.url().endsWith("/lines/x/amount-edits") && r.method() === "POST");
  await page.getByRole("button", { name: "确认保存" }).click();
  const saved = await saving;
  expect(saved.postDataJSON()).toMatchObject({
    amount: "-100.00",
    expected_version: 0,
    confirmed: true,
    evidence: "E-1",
    reason: "合成核实",
  });
  expect(saved.headers()["idempotency-key"]).toBeTruthy();
  await expect(page.getByText("平账记录已保存")).toBeVisible();
  await page.getByRole("button", { name: "返回账期列表" }).click();
  await page.getByRole("button", { name: "费用明细" }).first().click();
  await expect(row).toBeInViewport();
  await expect(page.locator(".ant-spin-spinning:visible")).toHaveCount(0);
  await row.click({ trial: true });
  const before = await row.boundingBox();
  expect(before).not.toBeNull();
  await page.getByRole("button", { name: "核实记录", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "差异核实" })).toBeVisible();
  await expect.poll(async () => (await row.boundingBox())?.y).toBe(before?.y);
  await page.keyboard.press("Escape");
  await expect(row).toBeInViewport();
  expect(errors).toEqual([]);
});

test("WFS 仅看可终审，跨期批量确认并提交快照版本", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  const rows = ["one", "two"].map((key, i) => ({
    store_id: String(i + 1),
    store_code: "ZZ0" + i,
    report_key: key,
    report_date: "2026-12-18",
    bill_amount: "-100.0000",
    report_amount: "-100.0000",
    original_total: "-99.0000",
    edited_rows: 1,
    status: "matched",
    delta: "0.0000",
    categories: [],
    differences: 0,
    missing_sources: [],
    unresolved: 0,
    confirmation_status: "auto_confirmed",
    review_status: "first_passed",
    review_version: 3,
    snapshot: "a".repeat(64),
    can_finalize: true,
    rule_version: "test",
  }));
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (url.pathname === "/api/auth/me")
      data = { id: 1, username: "synthetic", is_super_admin: false, permissions: ["page:finance:wfs-fees:view","field:finance:wfs-fees:amount","action:finance:wfs-fees:review2"], role_names: [], role_keys: [] };
    else if (url.pathname.endsWith("/periods")) data = { items: rows };
    else if (url.pathname.endsWith("/reconciliation"))
      data = { items: rows, total: 2, counts: { matched: 2 }, months: ["2026-12"] };
    else if (url.pathname.endsWith("/review")) data = rows.map((r) => ({ ...r, status: "final_passed", error: null }));
    else if (url.pathname.endsWith("/fee-types")) data = [];
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees");
  const filtered = page.waitForRequest((r) => r.url().includes("finalizable=true"));
  await page.getByText("仅看可终审").click();
  await filtered;
  await page.locator("thead input[type=checkbox]").first().check();
  await page.getByRole("button", { name: "批量审核（2）" }).click();
  await page.getByText("批量终审通过", { exact: true }).click();
  const submit = page.waitForRequest((r) => r.url().endsWith("/periods/review"));
  await page.getByRole("button", { name: "确认提交" }).click();
  const request = await submit;
  expect(request.postDataJSON()).toMatchObject({
    stage: "final",
    decision: "pass",
    confirmed: true,
    items: rows.map((r) => ({ store_id: r.store_id, report_key: r.report_key, snapshot: r.snapshot, version: 3 })),
  });
  expect(request.headers()["idempotency-key"]).toBeTruthy();
  await expect(page.getByText("已处理 2 个账期")).toBeVisible();
});

test("WFS 指定补拉分别带入入账日期和沃尔玛实际仓储区间", async ({ page }) => {
  const p = {
    store_id: "101",
    store_code: "S01",
    store_name: "S01-测试店",
    report_key: "key1",
    report_date: "2026-12-01",
    period_start_date: "2026-11-12",
    period_end_date: "2026-11-27",
    storage_start_date: "2026-11-14",
    storage_end_date: "2026-11-27",
  };
  const storage = { store_id: "101", start: "2026-11-14", end: "2026-11-27" };
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = { items: [] };
    if (path.endsWith("/auth/me"))
      data = { id: 1, username: "test", is_super_admin: true, permissions: ["*"], role_names: [], role_keys: [] };
    if (path.endsWith("/periods")) data = { items: [p] };
    if (path.endsWith("/fee-types")) data = [];
    if (path.endsWith("/reconciliation")) data = { items: [], months: [], total: 0 };
    if (path.endsWith("/report-sync"))
      data = { enabled: true, stores: ["S01"], planned: [], skipped_today: [], not_ready: [], unfinished: 0 };
    if (path.endsWith("/sync-configs")) data = { items: [{ id: "abc", is_enabled: true }] };
    if (path.endsWith("/wfs-report-options"))
      data = { stores: { "101": "S01" }, storage_periods: [{ ...storage, state: "missing" }] };
    if (path.endsWith("/wfs-report-preview"))
      data = [{ ...storage, store_code: "S01", report_type: "WFS_STORAGE_FEE", action: "check_provider" }];
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees?period=101%7Ckey1");
  await page.getByRole("button", { name: "指定补拉" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("仓储费结算账期", { exact: true })).toBeVisible();
  await dialog.getByLabel("补拉原因").fill("测试");
  const request = page.waitForRequest((r) => r.url().endsWith("/wfs-report-preview"));
  await dialog.getByRole("button", { name: "预览范围" }).click();
  expect((await request).postDataJSON()).toEqual({
    store_ids: ["101"],
    settlement: { start: "2026-11-12", end: "2026-11-27" },
    storage_periods: [storage],
  });
});

test("WFS 超差确认保留金额，不提交审核", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  const rows = ["one"].map((key, i) => ({
    store_id: String(i + 1),
    store_code: "ZZ0" + i,
    report_key: key,
    report_date: "2026-12-18",
    bill_amount: "-100.0000",
    report_amount: "-99.0000",
    original_total: "-99.0000",
    edited_rows: 1,
    status: "diff",
    blocker: "CONFIRMATION_REQUIRED",
    delta: "-1.0000",
    categories: [],
    differences: 0,
    missing_sources: [],
    unresolved: 0,
    confirmation_status: "pending",
    review_status: "pending",
    review_version: 3,
    snapshot: "a".repeat(64),
    can_finalize: false,
    rule_version: "test",
  }));
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (url.pathname === "/api/auth/me")
      data = { id: 1, username: "synthetic", is_super_admin: false, permissions: ["page:finance:wfs-fees:view","field:finance:wfs-fees:amount","action:finance:wfs-fees:period-confirm"], role_names: [], role_keys: [] };
    else if (url.pathname.endsWith("/periods")) data = { items: rows };
    else if (url.pathname.endsWith("/reconciliation"))
      data = { items: rows, total: 1, counts: { diff: 1 }, months: ["2026-12"] };
    else if (url.pathname.endsWith("/review")) data = rows.map((r) => ({ ...r, status: "pending", error: null }));
    else if (url.pathname.endsWith("/fee-types")) data = [];
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees");
  await page.getByRole("button", { name: "确认差异" }).click();
  await expect(page.getByRole("dialog").getByText(/0.015 美元/)).toBeVisible();
  const button = page.getByRole("button", { name: "确认提交" });
  await expect(button).toBeDisabled();
  await page.getByPlaceholder("差异确认原因（必填）").fill("已核对原始凭证");
  const sent = page.waitForRequest((r) => r.url().endsWith("/periods/review"));
  await button.click();
  expect((await sent).postDataJSON()).toMatchObject({ stage: "confirm", decision: "pass", comment: "已核对原始凭证" });
});

test("WFS 只有页面权限时不请求金额或任务接口", async ({ page }) => {
  let reads = 0;
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic"));
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    if (path.includes("/api/finance/wfs")) reads++;
    await route.fulfill({ json: { success: true, error: null, meta: null, request_id: "limited", data: path === "/api/auth/me" ?
      { id: 77, username: "limited", permissions: ["page:finance:wfs-fees:view"],
        is_super_admin: false, role_names: [], role_keys: [] } : [] } });
  });
  await page.goto("/#/finance/wfs-fees");
  await expect(page.getByText("无法读取 WFS 费用")).toBeVisible();
  expect(reads).toBe(0);
});

test("WFS 未授权店铺时提示核对范围", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic"));
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    if (path.startsWith("/api/finance/wfs-fees/"))
      return route.fulfill({ status: 403, json: { success: false, data: null, error: { code: "DATA_SCOPE_DENIED", message: "denied" }, meta: null, request_id: "scope" } });
    await route.fulfill({ json: { success: true, error: null, meta: null, request_id: "scope", data: path === "/api/auth/me" ?
      { id: 78, username: "scoped", permissions: ["page:finance:wfs-fees:view", "field:finance:wfs-fees:amount"],
        is_super_admin: false, role_names: [], role_keys: [] } : [] } });
  });
  await page.goto("/#/finance/wfs-fees");
  await expect(page.getByText(/来源或店铺不在授权范围内/).first()).toBeVisible();
});
