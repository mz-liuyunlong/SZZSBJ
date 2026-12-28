import { expect, test } from "@playwright/test";

test("账单筛选、差额与原件下载",async({page})=>{
  await page.addInitScript(()=>localStorage.setItem("szzsbj_auth_token","synthetic-test-token"));
  const item={store:"101",name:"测试店甲",day:"2026-12-15",currency:"USD",key:"A",count:1,
    official:"31.7500",lingxing:"14.9400",difference:"16.8100",accounts:{"Release Reserve":"16.81"},
    complete:true,available:true,fees:{Adjustment:"14.94"}};
  await page.route("**/api/**",async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path.endsWith("/download")){
      expect(route.request().postDataJSON().items).toEqual([{store:"101",day:"2026-12-15"}]);
      return route.fulfill({contentType:"application/octet-stream",body:"fixture"});
    }
    const data=path==="/api/auth/me"?{id:1,username:"synthetic",permissions:["*"],is_super_admin:true,role_names:[],role_keys:[]}:
       path.endsWith("/settlement-bills")?{can_download:true,items:[item,{...item,key:"B",name:"测试店乙",store:"102",available:false,official:null,difference:null},{...item,key:"C",day:"2026-11-17"}]}:[];
    await route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"test"}});
  });
  await page.goto("/#/finance/settlement-bills");
  await expect(page.getByText("测试店甲").first()).toBeVisible({timeout:15000});
  const schedule=page.locator(".sb-page .ant-alert").filter({hasText:"生产同步计划（北京时间）"});
  await expect(schedule).toContainText("领星账单每天 04:00");
  await expect(schedule).toContainText("沃尔玛账单每周三 04:30");
  await expect(schedule).toContainText("原件归档后可下载");
  await page.locator(".sb-page .ant-select-multiple .ant-select-selector").click();
  await page.locator(".ant-select-item-option").filter({hasText:"测试店甲"}).first().click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("row").filter({hasText:"测试店乙"})).toHaveCount(0);
  await page.locator(".ant-table-row-expand-icon").first().click();
  await expect(page.getByText("保证金释放", {exact:true})).toBeVisible();
  await page.getByRole("button",{name:/有差异/}).click();
  await expect(page.getByRole("row").filter({hasText:"测试店乙"})).toHaveCount(0);
  const pending=page.waitForEvent("download");
  await page.getByRole("button",{name:/批量下载原件/}).click();
  expect((await pending).suggestedFilename()).toMatch(/zip$/);
  await page.getByText("2026 年 12 月",{exact:true}).click();
  await page.locator(".ant-select-item-option").filter({hasText:"11 月"}).first().click();
  await expect(page.getByText("2026-11-17")).toBeVisible();
});
