import { expect, test } from "@playwright/test";
import { patrolPrompt } from "../src/pages/data-center/syncPatrolDocs";

test("接口文档可独立复制巡检提示词，剪贴板受限时可手动复制", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    if (!new URL(route.request().url()).pathname.startsWith("/api/")) return route.fallback();
    const data = new URL(route.request().url()).pathname === "/api/auth/me"
      ? { id: 1, username: "synthetic", is_super_admin: true, permissions: ["*"], role_keys: [], role_names: [] }
      : null;
    await route.fulfill({ json: { success: true, data, error: null, meta: null, request_id: "test" } });
  });
  await page.goto("/#/data-center/api-docs");
  const search = page.getByLabel("接口文档搜索");
  await search.fill("sync-failures", { timeout: 30000 });
  const copy = page.getByRole("button", { name: "复制巡检提示词" });
  await copy.click();
  await expect.poll(async () => {
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    return copied.replaceAll("\r\n", "\n");
  }).toBe(patrolPrompt);
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", { value: undefined }));
  await copy.click();
  await expect(page.getByText("请点击上方提示词并手动复制")).toBeVisible();
  await expect(page.getByLabel("Agent 巡检提示词")).toHaveValue(patrolPrompt);
  await search.fill("wfs-fee-alerts");
  await expect(copy).toHaveCount(0);
});
