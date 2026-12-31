import { expect, test } from "@playwright/test";

const permissions = ["page:data-center:approval-workspace:view"];
const item = (id: string, title: string, status: string, can_review = false) => ({
  id, title, status, can_review, approval_type: "arr05_reason", version: 1,
  requires_verification: false, business_ref: id, source_account_ref: "fixture",
  applicant_id: id === "own" ? "1" : "2", applicant_name: id === "own" ? "甲" : "乙",
  risk_level: "medium", reason: "模拟申请原因", amount: null, submitted_at: "2026-12-31T02:00:00Z",
});

for (const viewAll of [false, true]) {
  test(viewAll ? "查看全部只扩展可读范围" : "个人指派可用 ARR-05 专用审批流程", async ({ page }) => {
    const own = item("own", "本人已驳回申请", "rejected");
    const pending = item("pending", "其他人的待办", "submitted", !viewAll);
    const writes: string[] = [];
    const tabsRead: string[] = [];
    let switched = false;
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()));
    await page.route("**/api/**", async route => {
      const request = route.request();
      const { pathname, searchParams } = new URL(request.url());
      if (!pathname.startsWith("/api/")) return route.fallback();
      if (request.method() === "POST") writes.push(pathname);
      let data: unknown = null;
      let meta: unknown = null;
      if (pathname === "/api/auth/me") {
        data = { id: switched ? 3 : 1, username: switched ? "other" : "fixture", is_super_admin: false, role_keys: [], role_names: [],
          permissions: viewAll ? [...permissions, "action:data-center:approval-workspace:view-all"] : permissions };
      } else if (pathname === "/api/approvals/workbench/read") {
        const tab = searchParams.get("tab") ?? "";
        tabsRead.push(tab);
        const items = switched ? [] : tab === "my_submissions" ? [own] : tab === "pending" && !writes.length ? [pending] : [];
        data = { items, business_counts: { all: items.length, purchase: 0, wfs: 0, newProduct: 0, clearance: 0 } };
        meta = { page: 1, page_size: 50, total: items.length };
      } else if (pathname === "/api/approvals/own") {
        data = { ...own, events: [], snapshot: { msku: "SELF-001" }, evidence: "", can_supplement: false };
      } else if (pathname === "/api/alert-scripts/arr05/pending") {
        data = { notify_recipients: [{ id: 10, username: "huangshaoru", display_name: "黄少如" }], default_notify_user_id: 10 };
      } else if (pathname === "/api/alert-scripts/arr05/requests/pending/decision") {
        expect(request.postDataJSON().decision).toBe("approved");
        data = { status: "approved" };
      }
      await route.fulfill({ json: { success: true, data, meta, error: null, request_id: "fixture" } });
    });
    await page.goto("/#/data-center/approval-workspace");
    const tabs = page.locator(".approval-workspace__primary-tabs");
    const table = page.getByLabel("审批任务列表");
    await expect(table.getByText(own.title)).toBeVisible({ timeout: 20000 });
    expect(tabsRead[0]).toBe("my_submissions");
    await expect(tabs.locator(".approval-ref-status-label")).toHaveText(["我的提交", "待审批", "已审批", "驳回记录"]);
    await expect(table.getByRole("checkbox")).toHaveCount(0);
    await table.getByRole("button", { name: /详\s*情/ }).click();
    const drawer = page.locator(".ant-drawer-right");
    await expect(drawer.getByText("SELF-001")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
    await tabs.getByText("待审批").click();
    await expect(table.getByText(pending.title)).toBeVisible();
    await expect(table.getByText(/演示/)).toHaveCount(0);
    await expect(page.locator(".approval-workspace__v3-count").first()).toHaveText("1");
    const approve = table.getByRole("button", { name: /^通\s*过$/ });
    if (viewAll) {
      await expect(approve).toHaveCount(0);
      await expect(table.getByRole("button", { name: /^驳\s*回$/ })).toHaveCount(0);
      await expect(table.getByRole("checkbox")).toHaveCount(0);
      expect(writes).toEqual([]);
    } else {
      await table.getByRole("button", { name: /^驳\s*回$/ }).click();
      await expect(page.getByText("黄少如（默认）")).toBeVisible();
      await page.getByRole("button", { name: /取\s*消/ }).click();
      await approve.click();
      await page.getByRole("button", { name: "确认通过" }).click();
      await expect(table.getByText("暂无审批事项")).toBeVisible();
      expect(writes).toEqual(["/api/alert-scripts/arr05/requests/pending/decision"]);
    }
    for (const label of ["已审批", "驳回记录"]) {
      await tabs.getByText(label).click();
      await expect(table.getByText("暂无审批事项")).toBeVisible();
    }
    expect(tabsRead).toEqual(expect.arrayContaining(["approved", "rejected"]));
    await tabs.getByText("我的提交").click();
    await table.getByRole("button", { name: /详\s*情/ }).click();
    await expect(drawer.getByText("SELF-001")).toBeVisible();
    switched = true;
    await page.evaluate(() => {
      const key = "szzsbj_auth_token";
      const oldValue = localStorage.getItem(key);
      const newValue = crypto.randomUUID();
      localStorage.setItem(key, newValue);
      window.dispatchEvent(new StorageEvent("storage", { key, oldValue, newValue }));
    });
    await expect(drawer).toBeHidden();
    await expect(table.getByText("暂无审批事项")).toBeVisible();
    await expect(page.getByText(own.title)).toHaveCount(0);
  });
}

test("旧卡片仍可填写原因，不加载未授权的工作台数据", async ({ page }) => {
  const paths: string[] = [];
  const submitted: unknown[] = [];
  const assignment = { base_key: "fixture|store|sku", target_open_id: "ou_fixture", cycle: 3 };
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", crypto.randomUUID()));
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    if (!pathname.startsWith("/api/")) return route.fallback();
    paths.push(pathname);
    let data: unknown = pathname === "/api/auth/me" ? {
      id: 1, username: "fixture", is_super_admin: false, role_keys: [], role_names: [], permissions: ["page:home:overview:view"],
    } : null;
    if (pathname === "/api/alert-scripts/arr05/pending") {
      expect(new URL(route.request().url()).searchParams.get("target")).toBe(assignment.target_open_id);
      data = { fill_items: submitted.length ? [] : [{ ...assignment, msku: "SKU-001", no_ads_days: 3 }] };
    }
    if (pathname === "/api/alert-scripts/arr05/requests") {
      submitted.push(route.request().postDataJSON());
      data = { status: "submitted" };
    }
    await route.fulfill({ json: { success: true, data, meta: null, error: null, request_id: "fixture" } });
  });
  await page.goto("/#/alert-actions/arr05?target=ou_fixture");
  await expect(page.getByText("SKU-001")).toBeVisible({ timeout: 20000 });
  await page.getByPlaceholder(/请填写未创建广告的原因/).fill("模拟个人申请");
  await page.getByRole("button", { name: "提交审批" }).click();
  await expect(page.getByText("当前没有待填写原因的 ARR-05 记录", { exact: false })).toBeVisible({ timeout: 20000 });
  expect(submitted).toEqual([{ ...assignment, reason: "模拟个人申请" }]);
  await expect(page.getByLabel("审批任务列表")).toHaveCount(0);
  expect(paths).not.toContain("/api/approvals/workbench/read");
});
