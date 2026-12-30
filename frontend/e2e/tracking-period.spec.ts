import { expect, test } from "@playwright/test";

test("打品详情切换周期同步更新销量和利润率", async ({ page }) => {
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
    if (pathname.endsWith("/tracking/board/summary")) return route.fulfill({status:503,json:{success:false}});
    if (pathname.endsWith("/tracking/listings")) {
      const days = Number(searchParams.get("period"));
      data = {items:[{
        listing:{source_account_ref:"test",store_id:"one",item_id:"123",local_name:"周期测试",sales_30d:999},
        evaluation:{dimensions:{},missing:[]}, facts:{gross_margin_pct:99}, tracking_start_date:"2026-01-01",
        tracking_period:{days,elapsed:Math.min(days,70),sales_qty:days+1,gross_margin_pct:days===180?null:days/10},
      }], total:1, counts:{all:1,undecided:1,success:0,failure:0},owner_options:[],grade_options:[],sku_source_options:[]};
    }
    await route.fulfill({json:{success:true,data,error:null,meta:{},request_id:"fixture"}});
  });
  await page.goto("/#/products/launch-tracking");
  await page.getByRole("tab",{name:"打品详情"}).click();
  for (const days of [30,60,180,30]) {
    await page.getByText(days+"天",{exact:true}).first().click();
    if (days === 180) {
      await expect(page.getByText("180天利润率", {exact:true}).first()).toBeVisible();
      await expect(page.getByText("99.00%", {exact:true})).toHaveCount(0);
      await expect(page.getByText("6.00%", {exact:true})).toHaveCount(0);
    } else {
      await expect(page.getByText((days/10).toFixed(2)+"%",{exact:true}).first()).toBeVisible();
    }
    await expect(page.getByText(String(days+1),{exact:true}).first()).toBeVisible();
    if(days===180) await expect(page.getByText("已统计 70 天")).toBeVisible();
  }
});
