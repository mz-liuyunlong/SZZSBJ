import { expect, test } from "@playwright/test";

const user = {
  id: 41,
  username: "synthetic-reader",
  display_name: "Synthetic reader",
  email: null,
  phone: null,
  is_active: true,
  is_super_admin: false,
  role_keys: ["reader"],
  role_names: ["业务查看"],
  created_at: "2026-12-18T00:00:00Z",
  updated_at: "2026-12-18T00:00:00Z",
  last_login_at: null,
};

const roleRange = { scope_type: "source_account", scope_value: "account-a" };
const userRange = { scope_type: "source_account", scope_value: "account-b" };

test("clearing a user range denies it until the admin explicitly inherits it", async ({ page }) => {
  const writes: Record<string, unknown>[] = [];
  let denied = false;
  let inherited = false;
  await page.addInitScript(() => {
    localStorage.setItem("szzsbj_auth_token", "synthetic-scope-session");
  });

  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!path.startsWith("/api/")) {
      await route.fallback();
      return;
    }
    let data: unknown;
    if (path === "/api/auth/me") {
      data = { ...user, id: 42, username: "synthetic-admin", is_super_admin: true, permissions: ["*"] };
    } else if (path === "/api/settings/users") {
      data = [user];
    } else if (path === "/api/settings/user-role-options") {
      data = [{ role_key: "reader", name: "业务查看", is_system: false, assignable: true }];
    } else if (path === "/api/settings/rbac/users/41/data-scopes") {
      if (request.method() === "PUT") {
        writes.push(request.postDataJSON());
        denied = writes.length === 1;
        inherited = writes.length === 2;
      }
      data = {
        version: denied ? "b".repeat(64) : "a".repeat(64),
        items: denied || inherited ? [] : [userRange],
        role_items: [roleRange],
        deny_scope_types: denied ? ["source_account"] : [],
        effective_items: denied ? [] : inherited ? [{ ...roleRange, source: "role" }]
          : [{ ...userRange, source: "user" }],
      };
    } else {
      await route.abort();
      return;
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "scope-e2e" } });
  });

  await page.goto("/#/settings/user-management");
  await page.getByRole("button", { name: "数据范围", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: /用户数据范围/ });
  await expect(dialog.getByText("用户：source_account=account-b")).toBeVisible();
  await dialog.getByRole("button", { name: "删除第1条数据范围" }).click();
  await expect(dialog.getByText("数据源账号：保存后拒绝")).toBeVisible();
  await dialog.getByRole("button", { name: "保存用户范围" }).click();
  await expect(dialog).toHaveCount(0);
  expect(writes[0]).toEqual({
    items: [], replace_cash_accounts: true, expected_version: "a".repeat(64), inherit_scope_types: [], deny_scope_types: [],
  });

  await page.getByRole("button", { name: "数据范围", exact: true }).click();
  await expect(dialog.getByText("数据源账号：保存后拒绝")).toBeVisible();
  await dialog.getByRole("combobox", { name: "明确继承角色" }).click();
  await page.locator(".ant-select-dropdown:visible").getByText("数据源账号", { exact: true }).click();
  await expect(dialog.getByText("继承后：数据源账号=account-a")).toBeVisible();
  await dialog.getByRole("button", { name: "保存用户范围" }).click();
  await expect(dialog).toHaveCount(0);
  expect(writes[1]).toEqual({
    items: [], replace_cash_accounts: true, expected_version: "b".repeat(64),
    inherit_scope_types: ["source_account"], deny_scope_types: [],
  });
});
