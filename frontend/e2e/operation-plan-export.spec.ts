import { expect, test } from "@playwright/test";

test("商品计划展示销量并按查询条件导出所有页", async ({ page }) => {
  page.on("pageerror", error => { throw error; });
  await page.addInitScript(() => {
    localStorage.setItem("szzsbj_auth_token", "synthetic-test");
  });
  await page.route("**/api/**", async route => {
    const {pathname, searchParams} = new URL(route.request().url());
    if (!pathname.startsWith("/api/")) return route.fallback();
    let data: unknown = {items:[],total:0};
    if (pathname === "/api/auth/me") {
      data = {id:12,username:"fixture",display_name:"测试",permissions:["*"],is_super_admin:true,role_keys:[],role_names:[]};
    }
    if (pathname.endsWith("/plans/products")) {
      data = {items:[{plan_id:"one",item_id:"001234",sales_actual_qty:"3456.0000",wfs_available_qty:0,inbound_qty:0,arriving_qty:0,sales_actual_amount:0,sales_target_amount:10,gross_profit_actual_amount:0,gross_profit_target_amount:2,store_names:["测试"],operation_status:"normal",plan_status:"normal",stock_status:"normal"}],total:42};
    }
    if (pathname.endsWith("/plans/products/export")) {
      expect(searchParams.get("keyword")).toBe("001234");
      expect(searchParams.has("page")).toBe(false);
      expect(searchParams.get("period_type")).toBe("quarter");
      return route.fulfill({contentType:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",body:"PK-fixture"});
    }
    await route.fulfill({json:{success:true,data,error:null,meta:{},request_id:"fixture"}});
  });
  await page.goto("/#/operations/plan");
  await page.getByText("商品计划",{exact:true}).first().click();
  await expect(page.getByText("3,456",{exact:true}).first()).toBeVisible();
  await page.getByText("季度",{exact:true}).first().click();
  const input=page.getByPlaceholder("搜索 商品ID / SKU / 品名");
  await input.fill("001234");
  await input.press("Enter");
  const download = page.waitForEvent("download");
  await page.getByRole("button",{name:"导出计划"}).click();
  expect((await download).suggestedFilename()).toMatch(/xlsx$/);
});
