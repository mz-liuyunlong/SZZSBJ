import { expect, test } from "@playwright/test";

test("从创建记录定位到同店货件，查看领星到仓依据", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-pmc-board"));
  const orderId = "00000000-0000-4000-8000-000000000001";
  const operationId = "11111111-1111-4111-8111-111111111111";
  const shipment = { id: "s1", store_name: "中文测试店", store_id: "9001", shipment_id: "SYN001", other_shipping_list_codes: [],
    status_group: "receiving", shipment_type: "normal", arrival_source: "lingxing_eta", arrival_date: "2026-12-23" };
  const ticket = { id: "t1", number: 1, state: "SUCCEEDED", allocation: { boxes: 1, units: 2 }, shipments: [shipment] };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    // Vite also serves TypeScript modules under /src/api/. Only mock backend requests.
    if (!path.startsWith("/api/")) return route.fallback();
    const data = path === "/api/auth/me" ? { id: 16, username: "board-fixture", display_name: "看板验收", is_super_admin: true, permissions: ["*"], role_names: [], role_keys: [] }
      : path.endsWith("/options") ? { stores: [], overdue_days: 3 }
      : path.endsWith("/rows") ? { items: [{ key: "r1", kind: "shipment", status: "created", status_label: "已创建", order_id: orderId, pk: "PK001", store_id: "9001" }], total: 1 }
      : path.endsWith("/creation-operations") ? { items: [{ id: operationId, order_id: orderId, state: "SUCCEEDED", tickets: [ticket] }], total: 1 }
      : path.endsWith("/board/meta") ? { published: true, sources: {}, counts: {} }
      : path.endsWith("/shipments") ? { items: [shipment], total: 1 }
      : path.endsWith("/shipments/9001/SYN001") ? { shipment, items: [] }
      : { items: [], total: 0 };
    await route.fulfill({ json: { success: true, data, error: null, meta: { can_create: false }, request_id: "board-fixture" } });
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const link = page.getByRole("link", { name: "去货件看板" });
  const expand = page.locator(".ant-table-row-expand-icon-collapsed").first();
  await expect(link.or(expand).first()).toBeVisible();
  if (await expand.isVisible()) await expand.click();
  await expect(link).toHaveAttribute("href", /shipments\?store_id=9001&shipment=SYN001/);
  await link.click();
  await expect(page.getByText("货件 SYN001", { exact: true })).toBeVisible();
  await expect(page.getByText("中文测试店 · 9001", {exact:true})).toBeVisible();
  await expect(page.getByText("2026-12-23（领星预计到货）")).toBeVisible();
});
