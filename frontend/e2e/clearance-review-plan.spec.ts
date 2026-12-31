import { expect, test } from "@playwright/test";

test("清货审批可修改数量和日期，驳回不提交调整", async ({ page }) => {
  const item = {
    id: "review-1", approval_type: "clearance_request", business_ref: "A/123",
    title: "清货测试商品", status: "submitted", risk_level: "low", amount: null,
    applicant_name: "申请人", can_review: true, submitted_at: "2026-12-01T00:00:00Z",
    clearance_details: { requested_qty: 5, methods: ["降价"], store_id: "A", item_id: "123" },
  };
  const writes: unknown[] = [];
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-review"));
  await page.route("**/api/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = { items: [] };
    if (path === "/api/auth/me") {
      data = { id: 1, username: "reviewer", is_super_admin: true, role_keys: [], role_names: [], permissions: ["*"] };
    } else if (path === "/api/approvals/workbench/read") {
      data = { items: [item], business_counts: { clearance: 1 } };
    } else if (path === "/api/clearance/applications/review-1") {
      data = {
        application: { id: item.id, version: 3, status: "pending", requested_qty: 5, planned_completion_date: "2099-01-01" },
        current: { available: 10, metrics: {} }, events: [],
      };
    } else if (path.endsWith("/review")) {
      writes.push(req.postDataJSON());
      data = { status: "running" };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: {page: 1, page_size: 20, total: 1}, request_id: "mock" } });
  });
  await page.goto("/#/data-center/approval-workspace");
  await page.locator(".approval-workspace__primary-tabs").getByText("待审批").click();
  const row = page.getByRole("row").filter({ hasText: "清货测试商品" }).first();
  await row.getByRole("button", { name: /通\s*过/ }).click();
  const qty = page.getByLabel("清货数量（件）");
  const due = page.getByLabel("计划完成日期");
  await expect(qty).toHaveValue("5");
  await expect(due).toHaveValue("2099/01/01");
  await qty.fill("11");
  await expect(page.getByRole("button", { name: "确认通过" })).toBeDisabled();
  await qty.fill("8");
  await due.click();
  await page.locator('td[title="2099-01-15"]').click();
  await expect(due).toHaveValue("2099/01/15");
  await due.blur();
  await expect(page.locator(".ant-picker-dropdown:visible")).toHaveCount(0);
  await page.getByRole("button", { name: "确认通过" }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toEqual({ decision: "approved", expected_version: 3, note: "", approved_qty: 8, planned_completion_date: "2099-01-15" });
  await row.getByRole("button", { name: /详\s*情/ }).click();
  await page.locator(".approval-demo__clearance-footer").getByRole("button", { name: "审批通过" }).click();
  await expect(qty).toHaveValue("5");
  await page.getByRole("button", { name: /取\s*消/ }).click();
  await page.locator(".approval-demo__clearance-footer button").first().click();
  await expect(qty).toHaveCount(0);
  await page.getByPlaceholder("请填写驳回原因").fill("需重新申请");
  await page.getByText("确认驳回").click();
  await expect.poll(() => writes.length).toBe(2);
  expect(writes[1]).toEqual({ decision: "rejected", expected_version: 3, note: "需重新申请" });
});
