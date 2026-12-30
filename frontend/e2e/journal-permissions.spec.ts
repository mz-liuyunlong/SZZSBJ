import { expect, test } from "@playwright/test";

for (const canImport of [false, true]) {
  test("日记账独立导入授权 " + canImport, async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
    const permissions = ["page:finance:cash-flow:view"];
    if (canImport) permissions.push("action:finance:cash-flow:journal-import");
    const syncRequests: string[] = [];
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      let data: unknown = [];
      if (path === "/api/auth/me") {
        data = { id: 1, username: "synthetic", is_super_admin: false, permissions, role_keys: [], role_names: [] };
      } else if (path.endsWith("/lines")) {
        data = { items: [], total: 0 };
      } else if (path.endsWith("/approvals/sync")) {
        syncRequests.push(path);
      }
      await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
    });
    await page.goto("/#/finance/cash/journal");
    await expect(page.getByText("日记账", { exact: true }).first()).toBeVisible({ timeout: 20000 });
    await expect(page.locator(".fin-cash-flow__table").first()).toBeVisible();
    await expect(page.getByRole("button", { name: "流水导入" })).toHaveCount(canImport ? 1 : 0);
    await expect(page.getByRole("button", { name: "同步审批单" })).toHaveCount(0);
    expect(syncRequests).toEqual([]);
  });
}


test("经办只用日记账范围账户提交手工流水", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-journal"));
  const calls: string[] = [];
  await page.addInitScript(() => Object.defineProperty(crypto, "randomUUID", { value: undefined }));
  const writes: unknown[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    calls.push(path);
    let data: unknown = [];
    if (path === "/api/auth/me") data = {
      id: 101, username: "synthetic", is_super_admin: false, role_keys: [], role_names: [],
      permissions: ["page:finance:cash-flow:view", "action:finance:cash-flow:journal-manual-entry"],
    };
    if (path.endsWith("/accounts")) data = [{
      account_key: "CASH_CNY", display_name: "现金", entity: "合成公司", currency_code: "CNY",
      kind: "现金", provider: "manual", account_no_last4: "", is_active: true, line_count: 0,
    }];
    if (path.endsWith("/manual-lines")) {
      writes.push(request.postDataJSON());
      data = { line_uid: "synthetic-1", account_key: "CASH_CNY", replayed: false };
    }
    if (path.endsWith("/lines")) data = { items: [], total: 0 };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/cash/journal");
  await page.getByRole("button", { name: "手工录入" }).click();
  const modal = page.getByRole("dialog");
  await expect(modal).toContainText("有剔除权限");
  await expect(modal.getByRole("button", { name: "剔除" })).toHaveCount(0);
  await modal.getByPlaceholder("正数，方向看上面").fill("8.50");
  await modal.getByPlaceholder(/例如：期初余额/).fill("合成经办测试");
  await modal.getByRole("button", { name: /^保\s*存$/ }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toMatchObject({ idempotency_key: expect.stringMatching(/^[a-f0-9-]{36}$/), account_key: "CASH_CNY", description: "合成经办测试" });
  expect(calls).not.toContain("/api/finance/cashflow/accounts/admin");
  expect(calls).not.toContain("/api/finance/cashflow/approvals/sync");
});

test("仅待初审手工流水可编辑，保存时提交原版本并刷新", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-journal"));
  const line = {
    account_key: "CASH_CNY", business_date: "2025-03-02", month: "2025-03", currency_code: "CNY",
    line_uid: "M000001", manual_entry: true, source_ref: "手工", amount: "-8.5000", amount_cny: "-8.5000",
    balance_after: "-8.5000", description: "手工采购", memo: "原备注", counterparty_name: "供应商",
    category_code: null, category_source: "", flags: [], refs: [], file_row_order: 1, version: 4,
    list_excluded_cny: "0", stage: "todo", pair_id: null, exclude_amount: null,
  };
  const writes: unknown[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = [];
    if (path === "/api/auth/me") data = {
      id: 101, username: "synthetic", is_super_admin: false, role_keys: [], role_names: [],
      permissions: ["page:finance:cash-flow:view", "action:finance:cash-flow:journal-manual-entry"],
    };
    if (path.endsWith("/accounts")) data = [{
      account_key: "CASH_CNY", display_name: "现金", entity: "合成公司", currency_code: "CNY",
      kind: "现金", provider: "manual", account_no_last4: "", is_active: true, line_count: 3,
    }, {
      account_key: "BANK_CNY", display_name: "人民币银行", entity: "合成公司", currency_code: "CNY",
      kind: "对公", provider: "boc", account_no_last4: "1234", is_active: true, line_count: 0,
    }, {
      account_key: "BANK_USD", display_name: "美元银行", entity: "合成公司", currency_code: "USD",
      kind: "对公", provider: "boc", account_no_last4: "5678", is_active: true, line_count: 0,
    }];
    if (path.endsWith("/lines")) data = { items: [
      line, { ...line, line_uid: "M000002", manual_entry: false }, { ...line, line_uid: "M000003", stage: "ok1" },
    ], total: 3 };
    if (path.endsWith("/manual-lines/M000001") && request.method() === "PATCH") {
      const body = request.postDataJSON();
      writes.push(body);
      line.amount = "-" + body.amount;
      line.account_key = body.account_key;
      line.currency_code = body.currency_code;
      line.version++;
      data = { line_uid: line.line_uid, version: line.version, replayed: false };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/cash/journal");
  const edit = page.getByRole("button", { name: /^编\s*辑$/ });
  await expect(edit).toHaveCount(1, { timeout: 20000 });
  await edit.click();
  const dialog = page.getByRole("dialog", { name: "编辑手工流水" });
  await expect(dialog.getByPlaceholder(/例如：期初余额/)).toBeDisabled();
  await expect(dialog.getByText("保存并录下一笔")).toHaveCount(0);
  const amount = dialog.getByPlaceholder("正数，方向看上面");
  await expect(amount).toHaveValue("8.50");
  await amount.fill("12.75");
  await dialog.getByPlaceholder("填写修改原因").fill("核对凭证");
  await dialog.getByRole("button", { name: "保存修改" }).click();
  await expect(page.getByText("金额：8.50 → 12.75")).toBeVisible();
  await page.getByRole("button", { name: "确认修改" }).click();
  await expect(dialog).toHaveCount(0);
  expect(writes).toMatchObject([{ amount: "12.75", direction: "out", expected_version: 4, reason: "核对凭证", memo: "原备注" }]);
  await edit.click();
  await expect(amount).toHaveValue("12.75");
  const account = dialog.locator(".ant-select").first();
  await account.click();
  await page.locator(".ant-select-item-option").filter({ hasText: "1234" }).click();
  await expect(amount).toHaveValue("12.75");
  await dialog.getByPlaceholder("填写修改原因").fill("更正账户");
  await dialog.getByRole("button", { name: "保存修改" }).click();
  await expect(page.getByText("金额：12.75 → 12.75")).toBeVisible();
  await page.getByRole("button", { name: "返回核对" }).click();
  await expect(amount).toHaveValue("12.75");
  await dialog.getByText("美元", { exact: true }).click();
  await expect(amount).toHaveValue("");
  await expect(amount).toBeDisabled();
  await account.click();
  await page.locator(".ant-select-item-option").filter({ hasText: "5678" }).click();
  await expect(amount).toBeEnabled();
  await dialog.getByPlaceholder("填写修改原因").fill("更正账户币种");
  await dialog.getByRole("button", { name: "保存修改" }).click();
  await expect(dialog.getByText("填金额", { exact: true })).toBeVisible();
  expect(writes).toHaveLength(1);
  await amount.fill("3.80");
  await dialog.getByRole("button", { name: "保存修改" }).click();
  await expect(page.getByText("金额：CNY 12.75 → USD 3.80")).toBeVisible();
  await expect(page.getByText(/账户：.*CASH_CNY.*BANK_USD/)).toBeVisible();
  await page.getByRole("button", { name: "确认修改" }).click();
  await expect(dialog).toHaveCount(0);
  expect(writes[1]).toMatchObject({ account_key: "BANK_USD", currency_code: "USD", amount: expect.stringMatching(/^3\.80?$/), expected_version: 5 });
  await edit.click();
  await expect(account).toContainText("5678");
  await expect(amount).toHaveValue("3.80");
  await dialog.getByText("人民币", { exact: true }).click();
  await expect(amount).toHaveValue("");
  await expect(amount).toBeDisabled();
});
