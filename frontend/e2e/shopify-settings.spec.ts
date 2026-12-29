import { expect, test } from "@playwright/test";

test("Shopify starts disabled and requires a successful identity check", async ({ page }) => {
  let shop: Record<string, unknown> | undefined;
  const calls: string[] = [];
  await page.route("/api/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    if (path === "/api/auth/me" || path.includes("/woocommerce/")) {
      const data = path === "/api/auth/me" ? {id:1,username:"preview",is_super_admin:true,permissions:["*"],role_keys:[],role_names:[]} : [];
      return route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"local"}});
    }
    calls.push(method + " " + path);
    expect(path).toContain("/api/system-config/shopify/stores");
    if (method === "POST" && path.endsWith("/test")) {
      shop = { ...shop, last_test_code: "OK", domain: "store.example", version: 2 };
    } else if (method === "POST") {
      const body = request.postDataJSON();
      expect(body.enabled).toBe(false);
      shop = { host: body.host, enabled: false, id: "test", version: 1 };
    }
    const data = method === "GET" ? {shops:shop ? [shop] : [], woo_id:null, schedules:{}, count:0, reviews:[]} : shop;
    await route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"local"}});
  });
  await page.addInitScript(()=>localStorage.setItem("szzsbj_auth_token","fixture"));
  await page.goto("/e2e/shopify-fixture.html");
  await page.getByText("新增店铺").click();
  await page.getByText("Shopify",{exact:true}).click();
  await page.getByLabel("店铺 API 域名").fill("demo.myshopify.com");
  await page.getByLabel("客户端 ID").fill("test-id");
  await page.getByLabel("客户端加密密钥").fill("test-secret");
  await page.getByText("保存 Shopify 配置").click();
  await expect(page.getByRole("switch",{name:"启用 Shopify"})).toBeDisabled();
  await page.getByRole("button",{name:"测试 Shopify 连接"}).click();
  await expect(page.getByRole("switch",{name:"启用 Shopify"})).toBeEnabled();
  await expect(page.getByText("store.example",{exact:true})).toBeVisible();
  expect(calls.some(call => call.startsWith("PUT"))).toBe(false);
});

test("independent site table edits only the selected Shopify variant", async ({page}) => {
  const writes: string[] = [];
  let price = "25.00";
  await page.route("/api/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const shopify = path === "/api/shopify/products";
    if (req.method() === "PUT") {
      writes.push(path);
      expect(req.postDataJSON()).toEqual({price:"31", expected_price:"25.00", currency:"USD"});
      price = "31.00";
      await route.fulfill({json:{success:true,data:{price},error:null,meta:null,request_id:"local"}});
      return;
    }
    const row = {storeId:"s",id:"123",store:"demo",name:"Pan",sku:"SKU1",status:"publish",price,currency:"USD",canEditPrice:true,brands:["LYL"],variantId:"98765432101234567"};
    const items = shopify ? [row,{...row,variantId:"2",price:"12.00",canEditPrice:false,sku:"SKU2"}] : [{...row,sku:"WooSKU",variantId:undefined,price:"11.00",sources:[],points:[],descriptionLength:0,images:1,canEditPrice:false}];
    const data = {items,total:items.length,summary:{},stores:[],brands:[]};
    await route.fulfill({json:{success:true,data,error:null,meta:null,request_id:"local"}});
  });
  await page.goto("/e2e/shopify-products.html");
  await expect(page.getByText("WooSKU").first()).toBeVisible({timeout:20000});
  await expect(page.getByText("USD 12.00").first()).toBeVisible();
  expect(writes).toEqual([]);
  await page.getByRole("button",{name:"修改价格",exact:true}).click();
  await page.getByLabel("新独立站售价").fill("31");
  await page.getByRole("button",{name:"保存价格"}).click();
  await expect(page.getByText("USD 31.00").first()).toBeVisible();
  expect(writes).toEqual(["/api/shopify/products/s/123/variants/98765432101234567/price"]);
  await expect(page.getByText("USD 11.00").first()).toBeVisible();
});
