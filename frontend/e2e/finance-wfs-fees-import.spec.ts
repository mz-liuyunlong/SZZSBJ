import { expect, test } from "@playwright/test";

test("WFS 手工导入只展示入库运输报告", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path === "/api/auth/me") {
      data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
    } else if (path.endsWith("/fee-types")) {
      data = [];
    } else if (["/lines", "/periods", "/checks"].some((suffix) => path.endsWith(suffix))) {
      data = { items: [], total: 0 };
    }
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees");
  await page.getByRole("button", { name: /^导\s*入$/ }).click();
  const drawer = page.getByRole("dialog", { name: "导入入库运输报告" });
  await expect(drawer.getByText(/Inbound Transportation/)).toBeVisible();
  await expect(drawer.getByText(/结算报表|仓储费报表/)).toHaveCount(0);
  await expect(drawer.getByRole("button", { name: "选择文件上传" })).toBeVisible();
});

test("WFS 跨期费用按原账期展示，不重复计费", async ({ page }) => {
  const period = {
    store_id: "99001", store_code: "TEST", report_key: "p1", report_date: "2026-10-20",
    bill_month: "2026-10", status: "missing_report", missing_sources: ["inbound"],
    bill_amount: "-10.00", report_amount: "-9.30", delta: "-0.70", original_total: "-9.30",
    confirmation_status: "incomplete", review_status: "disabled", categories: [], differences: 1,
    cross_period: [
      { kind: "disposal", total: "-0.7", bill_date: "2026-10-20", settlement_date: "2026-11-03",
        shares: [{ report_date: "2026-11-03", amount: "-0.7", rows: 2 }] },
      { kind: "inbound", total: "-10", shares: [
        { report_date: "2026-10-20", amount: "-7", rows: 2 },
        { report_date: "2026-11-03", amount: "-3", rows: 1 },
      ] },
    ],
  };
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (["/lines", "/periods", "/checks"].some((suffix) => path.endsWith(suffix))) {
      data = { items: [], total: 0 };
    }
    if (path === "/api/auth/me")
      data = { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] };
    else if (path.endsWith("/fee-types")) data = [];
    else if (path.endsWith("/periods/reconciliation")) data = { items: [period], total: 1, months: ["2026-10"] };
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/finance/wfs-fees");
  await page.getByRole("button", {name: "跨期核对"}).click();
  await expect(page.getByText("处置费跨期", {exact: true})).toBeVisible();
  await expect(page.getByText("运输费跨期", {exact: true})).toBeVisible();
  const detail = page.locator(".fin-wfs__detail");
  await expect(detail).toContainText("2 笔合计 -$0.70");
  await expect(detail).toContainText("2026-10-20（本期） -$7.00");
  await expect(detail).toContainText("2026-11-03 -$3.00");
  await expect(detail).toContainText("缺少报表");
});
