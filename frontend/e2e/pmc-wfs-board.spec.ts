import { expect, test } from "@playwright/test";

test("从创建记录定位到同店货件，查看领星到仓依据", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-pmc-board"));
  const orderId = "00000000-0000-4000-8000-000000000001";
  const operationId = "11111111-1111-4111-8111-111111111111";
  const destination_info = { status: "exception", kind: "unknown", basis: "unknown" };
  const shipment = { fc_code: "SYN1", destination_info, id: "s1", store_name: "中文测试店", store_id: "9001", shipment_id: "SYN001", other_shipping_list_codes: [],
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
      : path.endsWith("/board/meta") ? { published: true, built_at: "2026-12-23T00:00:00Z", sources: {}, counts: {} }
      : path.endsWith("/shipments") ? { items: [shipment], total: 1, distribution: [{ fc: "SYN1", total: 1, active: 1, destination_info }] }
      : path.endsWith("/shipments/9001/SYN001") ? { shipment, items: [] }
      : { items: [], total: 0 };
    await route.fulfill({ json: { success: true, data, error: null, meta: { can_create: false }, request_id: "board-fixture" } });
  });
  await page.goto("/#/pmc/wfs/pending-packing");
  await page.getByRole("button", { name: "创建记录" }).click();
  const link = page.getByRole("link", { name: "去货件管理" });
  const expand = page.locator(".ant-table-row-expand-icon-collapsed").first();
  await expect(link.or(expand).first()).toBeVisible();
  if (await expand.isVisible()) await expand.click();
  await expect(link).toHaveAttribute("href", /shipments\?store_id=9001&shipment=SYN001/);
  await link.click();
  await expect(page.getByText("货件 SYN001", { exact: true })).toBeVisible();
  await expect(page.getByText("中文测试店 · 9001", {exact:true})).toBeVisible();
  await expect(page.getByText("2026-12-23（领星预计到货）")).toBeVisible();
});

test("看板按权限内全部货件显示目的仓分布，筛选交给服务端", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-pmc-board"));
  const queries: URLSearchParams[] = [];
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (url.pathname.endsWith("/shipments")) queries.push(url.searchParams);
    const data = url.pathname === "/api/auth/me" ? { id: 16, username: "test", is_super_admin: false, permissions: ["page:pmc:wfs-shipment-board:view"], role_names: [], role_keys: [] }
      : url.pathname.endsWith("/board/meta") ? { published: true, built_at: "2026-12-23T00:00:00Z", sources: {}, counts: {} }
      : { items: [], total: 0, distribution: [{ fc: "SYN2", total: 7, active: 3,
        destination_info: { status: "exception", kind: "unknown", basis: "unknown" } }] };
    await route.fulfill({ json: { success: true, data, error: null, meta: {}, request_id: "board-fixture" } });
  });
  await page.goto("/#/pmc/wfs/shipments");
  await page.getByRole("button", { name: /进行中异常 3 票/ }).click();
  const modal = page.getByRole("dialog", { name: "目的仓分布" });
  await expect(modal.getByText("SYN2")).toBeVisible();
  await expect(modal.getByText("仓型待核实")).toBeVisible();
  await modal.getByRole("button", { name: /关\s*闭/ }).click();
  await expect(modal).toHaveCount(0);
  await page.getByRole("combobox", { name: "分仓状态" }).click();
  await page.getByText("分仓异常", { exact: true }).last().click();
  await expect.poll(() => queries.at(-1)?.get("route_status")).toBe("exception");
});

test("货件管理共用货件列表，跨视角保留筛选并打开入仓明细", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-management"));
  const queries: URLSearchParams[] = [];
  const calls: string[] = [];
  const products: URLSearchParams[] = [];
  const destination_info = { status: "normal", kind: "transfer", basis: "verified" };
  const tracking = { inbound_order_id: "IN-TEST", shipment_type: "its", status_group: "awaiting",
    arrival_date: "2026-12-23", earliest_saleable_date: "2027-01-02", arrival_source: "lingxing_eta",
    in_transit: true, shipped_qty: 30, received_qty: 10, listed_qty: 5, damaged_qty: 0, declared_qty: 30 };
  const item = { key: "s", source: "lingxing", order_id: "lx:s", shipment_id: "SYN001", store_id: "9001",
    store_name: "测试店", kind: "shipment", status: "created", shipment_type: "its", fc: "LAX2T", destination_info, tracking };
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    calls.push(path);
    if (path.endsWith("/products")) products.push(url.searchParams);
    if (path.endsWith("/rows")) queries.push(url.searchParams);
    const data = path === "/api/auth/me" ? { id: 18, username: "both", is_super_admin: false, permissions: [
      "page:pmc:wfs-shipment-board:view", "page:pmc:wfs-pending-packing:view"], role_names: [], role_keys: [] }
      : path.endsWith("/board/meta") ? { published: true, built_at: "2026-12-23T00:00:00Z", sources: {}, counts: {} }
      : path.endsWith("/rows") ? { items: [item], total: 1, destinations: ["LAX2T"], created_counts: { all: 1, unlinked: 1 },
          distribution: [{ fc: "LAX2T", active: 1, total: 1, destination_info }] }
      : path.endsWith("/options") ? { stores: [] }
      : path.endsWith("/shipments/9001/SYN001") ? { shipment: { ...item, ...tracking, other_shipping_list_codes: [] }, items: [] }
      : { items: [], total: 0 };
    await route.fulfill({ json: { success: true, data, error: null, meta: {}, request_id: "qa" } });
  });
  await page.goto("/#/pmc/wfs/created-shipments?store_id=9001");
  await expect(page).toHaveURL(/pmc\/wfs\/shipments\?store_id=9001$/);
  await expect(page.getByText("中转仓", { exact: true })).toBeVisible();
  await expect(page.getByText("2027-01-02", { exact: true })).toBeVisible();
  await page.getByRole("checkbox", { name: "只看在途" }).check();
  await expect.poll(() => queries.at(-1)?.get("in_transit")).toBe("true");
  await page.getByText("产品", { exact: true }).last().click();
  await expect(page.getByRole("columnheader", { name: "在途货件" })).toBeVisible();
  expect(products.at(-1)?.get("store_id")).toBe("9001");
  expect(queries.at(-1)?.get("store_id")).toBe("9001");
  await page.getByText("货件", { exact: true }).last().click();
  await expect(page.getByRole("checkbox", { name: "只看在途" })).toBeChecked();
  await page.getByRole("button", { name: "入仓明细" }).click();
  await expect(page.getByText("货件 SYN001", { exact: true })).toBeVisible();
  expect(calls.some(path => path.endsWith("/wfs/shipments"))).toBe(false);
});
