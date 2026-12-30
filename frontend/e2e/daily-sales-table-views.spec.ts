import { expect, test } from "@playwright/test";
import type { TableViews } from "../src/components/report-table/useAccountTableViews";

test("每日销售同账号跨浏览器恢复，其他账号独立，删除模板保留当前列", async ({ browser }) => {
  test.setTimeout(90000);
  const views = new Map<number, TableViews>();
  async function open(id: number) {
    const page = await browser.newPage();
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
    await page.route("**/api/**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      let data: unknown = { items: [] };
      if (path === "/api/auth/me") {
        data = { id, username: "fixture" + id, is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
      }
      if (path === "/api/sales/daily-sales/table-views") {
        const state: TableViews = views.get(id) ?? { templates: [], applied: null };
        if (request.method() === "PUT") {
          const body = request.postDataJSON();
          if (body.name) state.templates.push(body);
          else state.applied = body.keys;
        }
        if (request.method() === "DELETE") {
          state.templates = state.templates.filter((item) => item.name !== request.postDataJSON().name);
        }
        views.set(id, state);
        data = state;
      }
      await route.fulfill({ json: { success: true, data, error: null, meta: {}, request_id: "fixture" } });
    });
    await page.goto("/#/sales/daily-sales");
    await page.getByRole("button", { name: "列配置", exact: true }).click();
    return page;
  }
  const first = await open(1);
  await first.getByLabel("显示列：平台").check();
  await first.getByText("保存为新模板", { exact: true }).click();
  await first.getByLabel("模板名称").fill("我的销售");
  await first.getByText("保存模板", { exact: true }).click();
  await expect(first.getByText("删除模板")).toBeVisible();
  await first.getByRole("button", { name: "保存并应用", exact: true }).click();
  await expect(first.getByLabel("显示列：平台")).toHaveCount(0);
  await first.close();

  const second = await open(1);
  await expect(second.getByLabel("显示列：平台")).toBeChecked();
  await expect(second.getByText("我的销售", { exact: true })).toBeVisible();
  await second.getByText("删除模板", { exact: true }).click();
  await second.locator(".ant-popconfirm .ant-btn-primary").click();
  await expect(second.getByText("删除模板", { exact: true })).toHaveCount(0);
  await expect(second.getByLabel("显示列：平台")).toBeChecked();
  await second.close();

  const other = await open(2);
  await expect(other.getByLabel("显示列：平台")).not.toBeChecked();
  await other.close();
});
