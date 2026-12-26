import { expect, test } from "@playwright/test";

for (const role of ["self-review", "view", "exclude", "root", "export", "void-import", "batch", "batch-denied"]) {
  const title = role === "self-review"
    ? "日记账 · 同一普通用户依次初审和终审，未授权驳回"
    : "日记账详情 · 剔除权限及确认 " + role;
  test(title, async ({page}) => {
    const writes: Record<string, unknown>[] = [];
    await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token","synthetic-restore"));
    const permissions = ["page:finance:cash-flow:view"];
    if (role==="export" || role==="void-import") permissions.push("action:finance:cash-flow:journal-"+role);
    if(role==="void-import") permissions.push("action:finance:cash-flow:journal-imports-view");
    if (role === "exclude" || role.startsWith("batch")) permissions.push("action:finance:cash-flow:journal-exclude");
    if (role === "root") permissions.push("*");
    if (role === "self-review") {
      permissions.push("action:finance:cash-flow:journal-review1", "action:finance:cash-flow:journal-review2");
    }
    await page.route("**/api/**", async route => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (!path.startsWith("/api/")) return route.fallback();
      let data: unknown = [];
      if (path === "/api/auth/me") data = {id:1,username:"synthetic",is_super_admin:role==="root",permissions,role_keys:[],role_names:[]};
      if (path.endsWith("/accounts")) data = [{ account_key: "A1", display_name: "假账户", entity: "甲", currency_code: "USD", kind: "平台", provider: "boc", account_no_last4: "0011", is_active: true, line_count: 1, last_file_name: "a.xlsx", cover_from: "2026-10-01", cover_to: "2026-10-31", cover_source: "表头" }];
      if (path.endsWith("/lines")) data = {total:1,items:[{
  line_uid: "0123456789abcdef", account_key: "A1", business_date: "2026-10-10", month: "2026-10", time: "10:00:00", currency_code: "USD",
  amount: "-12.5000", amount_cny: null, balance_after: "100.0000", description: "摘要", memo: "", counterparty_name: "对方", counterparty_account_last4: "1234",
  source_ref: "R1", file_row_order: 3, category_code: null, category_source: "", pair_id: null, flags: [], refs: [],
  exclude_amount: null, exclude_reason: null, list_excluded_cny: "0", stage: "todo", stage_reason: null, review_note: null, version: 2,
      }]};
      if (role === "self-review" && path.endsWith("/lines")) {
        const [sample] = (data as { items: Record<string, unknown>[] }).items;
        sample.stage = ["todo", "ok1", "ok2"][writes.length];
        sample.version = 2 + writes.length;
      }
      if (role==="batch-denied" && path.endsWith("/lines")) {
        const [sample] = (data as {items:Record<string,unknown>[]}).items;
        data={total:4,items:[1,2,3,4].map(k=>({...sample,line_uid:"0123456789abcde"+k,stage:k===4?"ok1":"todo"}))};
      }
      if (path.endsWith("/exports") || path.endsWith("/void")) {
        writes.push(req.postDataJSON());data={count:1};
      }
      if(path.endsWith("/imports")) data={total:1,items:[{import_id:"abc",status:"parsed",created_at:"2026-10-01T00:00:00Z",files:[{file_name:"example.xlsx",rows_parsed:2}]}]};
      if(path.endsWith("/imports/abc")) data={void_impact:{total:2,shared:1,reviewed:0,locked:0}};
      if (path.endsWith("/events")) {
        writes.push(req.postDataJSON());
        if (role==="batch-denied" && writes.length===2) {
          return route.fulfill({status:403,json:{success:false,data:null,error:{code:"FORBIDDEN",message:"撤权"},meta:null,request_id:"fixture"}});
        }
        data = {version:2 + writes.length,auto_reset:false};
      }
      await route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"fixture"}});
    });
    await page.goto("/#/finance/cash/journal");
    await expect(page.getByText("详情",{exact:true}).first()).toBeVisible();
    if (role === "self-review") {
      const row = page.locator("tbody tr[data-row-key]").first();
      for (const name of ["初审", "终审"]) {
        const pass = row.getByRole("button", { name: name + "通过", exact: true });
        await expect(pass).toBeEnabled();
        await expect(row.getByRole("button", { name: name + "不通过" })).toHaveCount(0);
        await pass.click();
      }
      await expect.poll(() => writes.length).toBe(2);
      expect(writes).toMatchObject([
        { kind: "review1_pass", expected_version: 2 },
        { kind: "review2_pass", expected_version: 3 },
      ]);
      return;
    }
    if(role==="void-import"){
      await page.getByText("导入记录",{exact:true}).click();
      await page.getByText("整批作废",{exact:true}).click();
      await expect(page.getByText(/共享 1 笔/)).toBeVisible();
      await page.getByPlaceholder("必填：作废原因").fill("传错文件");
      await page.getByText("确认作废",{exact:true}).click();
      await expect.poll(()=>writes.length).toBe(1);
      expect(writes[0]).toEqual({reason:"传错文件"});return;
    }
    if(role==="export"||role.startsWith("batch")){
      const boxes=page.locator("tbody tr[data-row-key] input[type=checkbox]");
      for (let index=0;index<(role==="batch-denied"?4:1);index++) await boxes.nth(index).check();
      if(role==="export"){
        await expect(page.getByText(/批量操作/)).toHaveCount(0);
        const file=page.waitForEvent("download");
        await page.getByText("导出 Excel",{exact:true}).click();
        expect((await file).suggestedFilename()).toContain("1笔.xlsx");
        expect(writes[0]).toEqual({versions:{"0123456789abcdef":2}});
      }else{
        await page.getByText(/批量操作/).first().click();
        await page.getByText("批量剔除",{exact:true}).click();
        const dialog=page.locator(".ant-modal:visible");
        if(role==="batch-denied") await expect(dialog.getByText(/缺少对应的撤审权限/)).toBeVisible();
        await dialog.locator("textarea").fill("整笔剔除");
        await dialog.getByRole("button",{name:/确定/}).click();
        if(role==="batch-denied"){
          await expect(page.getByRole('dialog',{name:/成功 1 笔，失败 1 笔，未执行 1 笔，跳过 1 笔/})).toBeVisible();
          expect(writes).toHaveLength(2);
          return;
        }
        await expect.poll(()=>writes.length).toBe(1);
        expect(writes[0]).toMatchObject({kind:"exclude",reason:"整笔剔除"});
      }
      return;
    }
    await page.getByText("详情",{exact:true}).first().click();
    const drawer = page.locator(".ant-drawer-content-wrapper:visible").last();
    await expect(drawer).toBeVisible();
    const exclude = drawer.getByRole("button",{name:/^剔\s*除$/});
    if(role==="view"){
      await expect(exclude).toHaveCount(0);
      expect(writes).toEqual([]);
      return;
    }
    await exclude.click();
    const modal = page.locator(".ant-modal:visible").last();
    const confirm = modal.getByText("确定剔除");
    await expect(confirm.locator("..")).toBeDisabled();
    await modal.getByRole("button",{name:/取\s*消/}).click();
    expect(writes).toEqual([]);
    await exclude.click();
    await modal.getByPlaceholder("必填：为什么剔除").fill("重复费用");
    if(role==="exclude") await modal.getByLabel("剔除金额").fill("2.3456");
    await confirm.click();
    await expect.poll(()=>writes.length).toBe(1);
    expect(writes[0]).toMatchObject({kind:"exclude",reason:"重复费用",expected_version:2,payload:role==="exclude"?{amount:"2.3456"}:{}});
  });
}
