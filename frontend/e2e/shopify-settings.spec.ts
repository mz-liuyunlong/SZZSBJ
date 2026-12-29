import { expect, test } from "@playwright/test";

test("Shopify starts disabled and requires a successful identity check", async ({ page }) => {
  let shop: Record<string, unknown> | undefined;
  const calls: string[] = [];
  await page.route("/api/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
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
  await page.goto("/e2e/shopify-fixture.html");
  await page.getByText("新增 Shopify").click();
  await page.getByLabel("店铺 API 域名").fill("demo.myshopify.com");
  await page.getByLabel("客户端 ID").fill("test-id");
  await page.getByLabel("客户端加密密钥").fill("test-secret");
  await page.getByText("保存 Shopify 配置").click();
  await expect(page.getByText("启用 Shopify", {exact:true})).toBeDisabled();
  await page.getByText("测试 Shopify 连接").click();
  await expect(page.getByText("启用 Shopify", {exact:true})).toBeEnabled();
  await expect(page.getByText("store.example")).toBeVisible();
  expect(calls.some(call => call.startsWith("PUT"))).toBe(false);
});
