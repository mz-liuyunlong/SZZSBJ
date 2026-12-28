import { expect, test } from "@playwright/test";

test("账单筛选、差额与原件下载",async({page})=>{
  await page.addInitScript(()=>localStorage.setItem("szzsbj_auth_token","synthetic-test-token"));
  let paused=false;
  const item={store:"101",name:"测试店甲",day:"2026-12-15",currency:"USD",key:"A",count:1,
    official_count:2,official_types:{Sale:"31.75"},official:"31.7500",lingxing:"14.9400",difference:"16.8100",accounts:{"Release Reserve":"16.81"},
    complete:true,available:true,fees:{Adjustment:"14.94"}};
  await page.route("**/api/**",async route=>{
    const path=new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    if(path.endsWith("/download")){
      expect(route.request().postDataJSON().items).toEqual([{store:"101",day:"2026-12-15"}]);
      return route.fulfill({contentType:"application/octet-stream",body:"fixture"});
    }
    const data=path==="/api/auth/me"?{id:1,username:"synthetic",permissions:["*"],is_super_admin:true,role_names:[],role_keys:[]}:
       path.endsWith("/settlement-bills")?{can_download:true,schedules:{
          environment:"staging",lingxing:paused?{state:"disabled"}:{state:"enabled",frequency:"每天 07:35",next_at:"2026-12-29T23:35:00Z"},
          walmart:{state:"overdue",frequency:"每周二 04:30",next_at:"2026-12-28T20:30:00Z"},
        },items:[item,{...item,key:"F",name:"边界店",store:"105",official_count:6,available:false},{...item,key:"B",name:"测试店乙",store:"102",available:false,official:null,difference:null},{...item,key:"C",day:"2026-11-17",official:"10.0000",difference:"-4.9400",complete:false},
          {...item,key:"D",day:"2026-11-03",official:"12.0000",difference:"-2.9400",accounts:{Reserve:"-2.94"}},
          {...item,key:"E",day:"2026-11-02",official:"12.0000",difference:"-2.9400",accounts:{Reserve:"-2.9401"}}]}:[];
    await route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"test"}});
  });
  await page.goto("/#/finance/settlement-bills");
  await expect(page.getByText("测试店甲").first()).toBeVisible({timeout:15000});
  const schedule=page.locator(".sb-page .ant-alert").filter({hasText:"测试环境同步计划（北京时间）"});
  await expect(schedule).toContainText("每天 07:35");
  await expect(schedule).toContainText("每周二 04:30");
  await expect(schedule).toContainText("原件归档后可下载");
  await expect(schedule).toContainText("下次计划 2026/12/30 07:35");
  await expect(schedule).toContainText("计划已逾期");
  paused=true;
  await page.locator(".sb-page button").filter({hasText:/刷\s*新/}).first().click();
  await expect(schedule).toContainText("未启用");
  await expect(page.getByText("领星明细可能不完整",{exact:true})).toBeVisible();
  await expect(page.getByText("1 / 1",{exact:true})).toBeVisible();
  await page.getByRole("button",{name:/待核对 2/}).click();
  await page.getByRole("row").filter({hasText:"边界店"}).locator(".ant-table-row-expand-icon").click();
  await expect(page.locator(".sb-detail")).toContainText("沃尔玛 6 条，领星 1 条");
  await page.getByRole("button",{name:/全部账单 3/}).click();
  await expect(schedule).not.toContainText("07:35");
  await expect(page.getByRole("columnheader",{name:"差额（沃尔玛 − 领星）"})).toBeVisible();
  await expect(page.getByText("保证金释放 +16.81",{exact:true})).toBeVisible();
  await expect(page.getByText("沃尔玛更高",{exact:true})).toBeVisible();
  await expect(page.getByText("缺沃尔玛金额",{exact:true})).toBeVisible();
  await page.locator(".sb-page .ant-select-multiple .ant-select-selector").click();
  await page.locator(".ant-select-item-option").filter({hasText:"测试店甲"}).first().click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("row").filter({hasText:"测试店乙"})).toHaveCount(0);
  await page.locator(".ant-table-row-expand-icon").first().click();
  await expect(page.locator(".sb-detail")).toContainText("沃尔玛结算单应付（Total Payable） 31.75 − 领星账单 1 条有效明细合计 14.94 = +16.81");
  await expect(page.getByText("沃尔玛交易明细 · 2 条")).toBeVisible();
  await expect(page.getByText("保证金释放", {exact:true})).toBeVisible();
  await page.getByRole("button",{name:/有差异/}).click();
  await expect(page.getByRole("row").filter({hasText:"测试店乙"})).toHaveCount(0);
  const pending=page.waitForEvent("download");
  await page.getByRole("button",{name:/批量下载原件/}).click();
  expect((await pending).suggestedFilename()).toMatch(/zip$/);
  await page.getByText("2026 年 12 月",{exact:true}).click();
  await page.locator(".ant-select-item-option").filter({hasText:"11 月"}).first().click();
  await expect(page.getByText("2026-11-17")).toBeVisible();
  await expect(page.getByText("领星更高",{exact:true})).toHaveCount(3);
  await expect(page.getByText("保证金扣留 -2.94",{exact:true})).toBeVisible();
  await expect(page.getByText("原因待核实",{exact:true})).toBeVisible();
  await expect(page.getByText("明细未齐，待核实",{exact:true})).toBeVisible();
  await page.locator(".ant-table-row-expand-icon").first().click();
  await expect(page.locator(".sb-detail")).toContainText("暂不能确认差异原因");
});


test("超过 100 期分包，缺原件不打包",async({page})=>{
  await page.addInitScript(()=>localStorage.setItem("szzsbj_auth_token","synthetic-test-token"));
  const items=Array.from({length:102},(_,i)=>({store:String(1000+i),key:String(i),day:"2026-12-15",name:"模拟店"+i,currency:"USD",official:"9.83",lingxing:null,difference:null,count:0,accounts:{},fees:{},official_count:8,official_net_gap:"-10.73",available:i<101,complete:true}));
  const sizes:number[]=[];
  await page.route("**/api/**",async route=>{
    const path=new URL(route.request().url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    if(path.endsWith("/download")){
      const posted=route.request().postDataJSON().items;
      sizes.push(posted.length);
      expect(posted.map((x:{store:string})=>x.store)).not.toContain("1101");
      return route.fulfill({contentType:"application/octet-stream",body:"fixture"});
    }
    const data=path==="/api/auth/me"?{id:1,username:"synthetic",permissions:["*"],is_super_admin:true,role_names:[],role_keys:[]}:
      path.endsWith("/settlement-bills")?{can_download:true,items}:[];
    await route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"test"}});
  });
  await page.goto("/#/finance/settlement-bills");
  await expect(page.getByText("官方明细待核实").first()).toBeVisible({timeout:15000});
  await page.getByRole("button",{name:/批量下载原件/}).click();
  for(const i of [1,2]){
    const pending=page.waitForEvent("download");
    await page.getByRole("dialog").getByRole("button",{name:new RegExp("第 "+i+" 批")}).click();
    expect((await pending).suggestedFilename()).toBe("Walmart-Settlement-"+i+".zip");
  }
  expect(sizes).toEqual([100,1]);
});
