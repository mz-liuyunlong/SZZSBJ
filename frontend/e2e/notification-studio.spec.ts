import { expect, test } from "@playwright/test";
test("select page, create, simulate, activate, pause and reload rule", async ({
  page,
}, testInfo) => {
  const studio = "/api/business-rules/notification-studio";
  const backend = process.env.STUDIO_ISOLATED_TEST === "1";
  const field = (label: string, value: string) => ({
    label,
    choices: { code: value },
    unit: "",
    op: "属于",
    initial: 0,
    sample: value,
  });
  const pages = {
    warehouse_wfs_fee_alert: { status: field("核对状态", "差异") },
    warehouse_inventory_alert: {
      wfs_available_quantity: field("WFS可售库存", "少"),
      inbound_quantity: field("在途数量", "少"),
      sales_7d: field("近7天销量", "高"),
    },
    pmc_purchase_board: { stage_code: field("采购阶段", "S2") },
    data_center_task_center: {
      status: field("运行状态", "失败"),
      interface_key: field("同步任务", "采购计划同步"),
    },
  };
  const rules = new Map<string, unknown>();
  let automatic = false;
  let trials = 0;
  const target = "oc_" + "a".repeat(32);
  await page.addInitScript(() =>
    localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"),
  );
  await page.route("**/api/**", async (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    let data: unknown = null;
    if (path === "/api/auth/me")
      data = {
        id: 1,
        username: "synthetic",
        display_name: "Synthetic",
        is_super_admin: true,
        role_keys: [],
        role_names: [],
        permissions: ["*"],
      };
    else if (path.endsWith("/decodo"))
      data = {
        configured: true,
        enabled: true,
        us_zip: "10001",
        mode: "database",
      };
    else if (path.endsWith("/usage")) data = { days: [], today: "2026-12-18" };
    else if (path.endsWith("/connectors")) {
      const robot = {
        kind: "feishu_webhook",
        enabled: true,
        id: "dc2a2c60-da38-4832-9946-42e14ce27890",
        name: "测试群机器人",
      };
      data =
        req.method() === "GET"
          ? [robot]
          : {
              ...robot,
              id: "7fa93b81-72b4-4548-aa46-4c2c7c455da8",
              name: req.postDataJSON().name,
            };
    } else if (path.endsWith("/targets"))
      data = {
        groups: [
          { id: target, name: "测试群", enabled: true },
          { id: "oc_testgroup2", name: "仓库群", enabled: true },
        ],
        people: [
          { id: "ou_testuser1", name: "测试员工甲", enabled: true },
          { id: "ou_testuser2", name: "测试员工乙", enabled: true },
        ],
      };
    else if (path.startsWith(studio)) {
      if (backend) {
        const response = await route.fetch({
          url: "http://127.0.0.1:18127" + path + new URL(req.url()).search,
        });
        return route.fulfill({ response });
      }
      if (req.method() === "GET")
        data = {
          pages,
          rules: [...rules.values()],
          accounts: ["primary", "secondary"],
          scopes: { warehouse_inventory_alert: ["store", "sku", "owner"] },
          options: [{ ref: "primary", code: "s1", label: "仓库店铺" }],
          outbound: automatic,
          trial_enabled: !automatic,
          auto_enabled: automatic,
          installed: true,
        };
      else {
        if (path === studio + "/trial") {
          expect(req.postDataJSON().spec.to).toHaveLength(6);
          trials += 1;
          return route.fulfill({
            json: {
              success: true,
              data: { count: 6 },
              error: null,
              meta: null,
              request_id: "test",
            },
          });
        }
        const { id, spec, version, action } = req.postDataJSON();
        if (action !== "暂停") expect(spec.account).toBeNull();
        if (action === "保存草稿") {
          expect(spec.k).toBe("warehouse_inventory_alert");
          expect(spec.to).toHaveLength(6);
          expect(spec.scope).toBe("store");
          expect(spec.selections[0].code).toBe("s1");
          expect(spec.maxAge).toBe(1440);
          expect(spec.to).toEqual(
            expect.arrayContaining([
              target,
              "oc_testgroup2",
              "ou_testuser1",
              "ou_testuser2",
            ]),
          );
        } else {
          expect(spec.k).toBe("data_center_task_center");
          expect(spec.conditions[0].key).toBe("status");
          expect(spec.to).toEqual([target]);
        }
        data = {
          ...spec,
          id,
          version: version + 1,
          status:
            action === "保存草稿"
              ? "草稿"
              : action === "上线"
                ? "运行中"
                : "已暂停",
        };
        rules.set(id, data);
      }
    }
    await route.fulfill({
      json: {
        success: true,
        data,
        error: null,
        meta: null,
        request_id: "test",
      },
    });
  });
  page.on("pageerror", (e) => console.log(e.message, e.stack?.slice(0, 400)));
  test.setTimeout(60000);
  page.setDefaultNavigationTimeout(25000);
  page.setDefaultTimeout(7000);
  await page.goto("/#/settings/business-config?tab=notifications");
  await page.locator(".tree button").filter({ hasText: "WFS费用异常" }).click();
  await page.getByRole("button", { name: /新增规则/ }).click();
  const panel = page.locator(".nr-editor");
  async function select(label: string, option: string) {
    await panel.getByRole("combobox", { name: label }).press("ArrowDown");
    await page
      .locator(
        ".ant-select-dropdown:not(.ant-slide-up-leave):visible .ant-select-item-option-content",
      )
      .filter({ hasText: option })
      .first()
      .click();
  }
  await select("数据源页面", "库存预警");
  await page.getByText("切换页面", { exact: true }).click();
  await expect(panel.locator(".conditions")).toContainText("WFS可售库存");
  await expect(panel.locator(".conditions")).not.toContainText("核对状态");
  await panel.getByRole("tab", { name: /通知内容/ }).click();
  await select("消息展示字段", "近7天销量");
  await page.keyboard.press("Escape");
  await expect(page.locator(".cardBody")).toContainText("近7天销量");
  await select("插入变量", "近7天销量");
  await expect(panel.locator("textarea").first()).toHaveValue(/近7天销量/);
  await panel.getByRole("tab", { name: /通知对象/ }).click();
  await panel.locator(".ant-select-selector").first().click();
  await page
    .locator(".ant-select-item-option-content:visible")
    .filter({ hasText: "测试群机器人" })
    .click();
  await page.keyboard.press("Escape");
  await panel.getByText(/新增群聊机器人/).click();
  await panel.getByPlaceholder("例如：仓库预警群").fill("新增测试机器人");
  await panel
    .getByPlaceholder("粘贴飞书机器人 Webhook 地址")
    .fill("https://example.invalid/synthetic");
  await panel.getByText("保存并选用").click();
  await expect(panel.locator(".ant-select-selector").first()).toContainText(
    "新增测试机器人",
  );
  await panel.getByRole("button", { name: "读取飞书目录" }).click();
  await select("飞书群", "测试群");
  await page.keyboard.press("Escape");
  await select("飞书群", "仓库群");
  await page.keyboard.press("Escape");
  await select("指定人员", "测试员工甲");
  await page.keyboard.press("Escape");
  await select("指定人员", "测试员工乙");
  await page.keyboard.press("Escape");
  await expect(panel).toContainText("合计已选 6 / 10");
  await expect(panel).toContainText("群及机器人仅接收任务状态通用提醒");
  await panel.getByRole("tab", { name: /条件设置/ }).click();
  await expect(
    panel.getByText("全部有权限的数据", { exact: true }),
  ).toBeVisible();
  await expect(panel.locator("#notice-account")).toHaveCount(0);
  await expect(panel.locator("#notice-age")).not.toBeVisible();
  await panel.getByPlaceholder("例如：采购逾期提醒").fill("库存草稿测试");
  await select("监控范围", "指定店铺");
  await panel.getByRole("tab", { name: /模拟验证/ }).click();
  await page.getByText("保存草稿", { exact: true }).click({ clickCount: 2 });
  await expect(panel.locator("#notice-selection")).toBeFocused();
  await expect(page.getByText("请先选择店铺", { exact: true })).toHaveCount(1);
  await select("范围明细", "仓库店铺");
  await page.keyboard.press("Escape");
  if (!backend) {
    await page.getByText("保存并上线", { exact: true }).click();
    await expect(
      page.getByText("自动发送已暂停，请先保存草稿。", { exact: true }),
    ).toBeVisible();
    await page
      .getByRole("button", { name: /试\s*发/ })
      .last()
      .click();
    await page.getByText("确认试发", { exact: true }).click();
    await expect(page.getByText(/6 条试发消息已入队/)).toBeVisible();
    expect(trials).toBe(1);
    expect(rules.size).toBe(0);
    automatic = true;
  }
  await panel.getByRole("tab", { name: /模拟验证/ }).click();
  await page.getByText("保存草稿", { exact: true }).click();
  await expect(
    page.locator("tr").filter({ hasText: "库存草稿测试" }),
  ).toContainText("草稿");
  await page.reload();
  await expect(
    page.locator("tr").filter({ hasText: "库存草稿测试" }),
  ).toContainText("草稿");
  await page
    .locator("tr")
    .filter({ hasText: "库存草稿测试" })
    .getByText("编辑", { exact: true })
    .click();
  await panel.getByRole("tab", { name: /通知对象/ }).click();
  await expect(panel).toContainText("合计已选 6 / 10");
  for (const prefix of ["webhook:", "oc_", "ou_"])
    await expect(
      panel.locator(
        '[data-recipient="' + prefix + '"] .ant-select-selection-item',
      ),
    ).toHaveCount(2);
  await panel.getByRole("tab", { name: /条件设置/ }).click();
  await expect(panel.getByText("仓库店铺", { exact: true })).toBeVisible();
  await select("业务菜单", "数据中心");
  await page.getByText("切换页面", { exact: true }).click();
  await expect(panel.locator(".conditions")).toContainText("运行状态");
  await page.reload();
  await page.locator(".tree button").filter({ hasText: "任务中心" }).click();
  await page.getByRole("button", { name: /新增规则/ }).click();
  const editor = page.locator(".nr-editor");
  await expect(
    editor.locator(".conditions").getByText("运行状态", { exact: true }),
  ).toBeVisible();
  await editor.getByPlaceholder("例如：采购逾期提醒").fill("端到端任务提醒");
  await editor.getByText("高级设置", { exact: true }).click();
  await editor.getByPlaceholder("最长允许多少分钟").fill("60");
  await page.screenshot({
    path: testInfo.outputPath("editor.png"),
    animations: "disabled",
  });
  await editor.getByRole("tab", { name: /通知对象/ }).click();
  await editor.getByRole("button", { name: "读取飞书目录" }).click();
  await editor.getByRole("combobox", { name: "飞书群" }).press("ArrowDown");
  await page
    .locator(".ant-select-item-option-content")
    .filter({ hasText: /^测试群$/ })
    .click();
  await page.keyboard.press("Escape");
  await editor.getByRole("tab", { name: /模拟验证/ }).click();
  await expect(editor.getByText("示例命中")).toBeVisible();
  if (!backend) {
    await page
      .getByRole("button", { name: /试\s*发/ })
      .last()
      .click();
    await expect(
      page.getByText("试发已暂停，请使用模拟验证。", { exact: true }),
    ).toBeVisible();
    expect(trials).toBe(1);
  }
  await page.getByText("保存并上线", { exact: true }).click();
  await page.getByText("确认上线", { exact: true }).click();
  const row = page.locator("tr").filter({ hasText: "端到端任务提醒" });
  await expect(row).toContainText("运行中");
  await row.getByText("暂停", { exact: true }).click();
  await page.getByText("确认暂停", { exact: true }).click();
  await expect(row).toContainText("已暂停");
  await page.reload();
  await expect(row).toContainText("已暂停");
});
