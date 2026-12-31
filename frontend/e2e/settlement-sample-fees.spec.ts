import { expect, test } from "@playwright/test";

test("财务录入整月样品费，修改并撤销", async ({page}) => {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token","synthetic-test-token"));
  const history: Record<string,unknown>[] = [];
  await page.route("**/api/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = { items: [], total: 0, page: 1 };
    if (path.endsWith("/auth/me")) data = { id: 1, username: "test", role_keys: [], role_names: [],
      permissions: ["page:finance:settlement-profit:view","action:finance:settlement-profit:adjust","action:finance:settlement-profit:recalc"] };
    if (path.endsWith("/stores")) data = { items: [{ store_id:"1",store_name:"合成店",has_periods:true,periods:[] }] };
    if (path.includes("/sample-fees")) {
      if (req.method() === "POST") {
        const body = req.postDataJSON();
        expect(req.headers()["idempotency-key"]).toBeTruthy();
        expect(body.store_id).toBe("1");
        expect(body.version).toBe(history.length);
        const revoked = path.endsWith("/revoke");
        if (revoked) expect(body.reason).toBe("重复录入");
        else expect(body.amount).toBe(history.length ? "60" : "100");
        history.unshift({ ...history[0], ...body, id: "sample-" + history.length,
          actor:"财务", created_at:"2026-11-05T12:00:00Z", version:history.length+1, revoked });
      }
      data = { history, locked:false, status:history[0]?.revoked ? "revoked" : history.length ? "allocated" : "empty",
        allocated_cny:history[0]?.amount,allocated_usd:"14.08" };
    }
    await route.fulfill({ json: {success:true,data,error:null,meta:null,request_id:"test"} });
  });
  await page.goto("/#/finance/settlement-profit");
  const click = (name: string) => page.getByRole("button", {name,exact:true}).click();
  await click("费用录入");
  for (const amount of ["100","60"]) {
    await page.getByLabel("样品费总额").fill(amount);
    await click("保存并分摊");
    await click("确认保存");
    await expect(page.getByText("整月合计 " + amount + ".00 CNY / 14.08 USD")).toBeVisible();
  }
  await page.getByLabel("样品费备注").fill("重复录入");
  await click("撤销样品费");
  await click("确认撤销");
  await expect(page.getByText(/V3 · 撤销/)).toBeVisible();
  expect(history.length).toBe(3);
});
