/** Isolated notification metric catalog acceptance. All API responses are in-process synthetic fixtures. */
import { expect, test, type Page } from "@playwright/test";

test.use({ channel: process.env.PLAYWRIGHT_CHANNEL });

const catalogPage = { page_key: "pmc_purchase_board", label: "采购看板", permission_key: "page:pmc:purchase-board:view", metrics_count: 2 };
const overdueMetric = {
  page_key: "pmc_purchase_board", metric_key: "pmc_purchase_board.overdue_purchase_order",
  event_key: "metric_alert", label: "采购逾期", description: "采购看板采购单行逾期天数（刷新快照）",
  condition_fields: [
    { key: "overdue_days", label: "逾期天数", kind: "number", operators: ["gt", "gte", "lt", "lte", "eq", "ne", "between"], unit: "天", enum_values: null, default_op: "gt", default_value: 0 },
    { key: "stage_code", label: "采购单阶段", kind: "enum", operators: ["eq", "in", "not_in"], unit: null, enum_values: ["S2", "S3", "S4", "S9", "S0", "UNKNOWN"], default_op: null, default_value: null },
    { key: "wfs_not_ready", label: "WFS 未就绪", kind: "bool", operators: ["eq"], unit: null, enum_values: null, default_op: null, default_value: null },
  ],
  scope_fields: { store: "store_id", sku: "sku" },
  business_timezone: "UTC", freshness_max_minutes: null, trigger_cadence: "after_refresh",
};
// Test-only catalog entry injected through the mocked directory; not in the production registry.
const injectedMetric = {
  ...overdueMetric, metric_key: "pmc_purchase_board.injected_switch_metric", label: "注入切换指标",
  condition_fields: [{ key: "wfs_not_ready", label: "WFS 未就绪", kind: "bool", operators: ["eq"], unit: null, enum_values: null, default_op: "eq", default_value: false }],
};
const fields = { inventory_alert: { available_stock: "number", risk_level: "enum", sku: "text" } };
type ApiState = {
  pagesFailFirst: boolean; pages: typeof catalogPage[]; rules: Array<Record<string, unknown>>;
  simulateCalls: number; simulateFailFirst: boolean; targetsCalls: number; metrics: typeof overdueMetric[];
  metricsFailFirst?: boolean; metricsCalls?: number;
  postCalls?: number; putCalls?: number; listFailuresAfterPost?: number;
};

async function installRoutes(page: Page, state: ApiState) {
  await page.addInitScript(() => localStorage.setItem("szzsbj_auth_token", "synthetic-test-token"));
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (!path.startsWith("/api/")) return route.fallback();
    const method = request.method();
    let status = 200;
    let data: unknown = null;
    if (path === "/api/auth/me") {
      data = { id: 1, username: "synthetic", display_name: "Synthetic", is_super_admin: true, role_keys: [], role_names: [], permissions: ["*"] };
    } else if (path === "/api/business-rules/decodo") {
      data = { configured: true, enabled: true, us_zip: "10001", updated_at: null, updated_by: null, mode: "database" };
    } else if (path === "/api/business-rules/decodo/usage") {
      data = { timezone: "America/New_York", today: "2026-12-18", days: [] };
    } else if (path === "/api/business-rules/connectors") {
      data = [];
    } else if (path === "/api/business-rules/notification-rules" && method === "GET") {
      if ((state.listFailuresAfterPost ?? 0) > 0 && (state.postCalls ?? 0) > 0) {
        state.listFailuresAfterPost = (state.listFailuresAfterPost ?? 0) - 1;
        status = 500;
      } else data = state.rules;
    } else if (path === "/api/business-rules/notification-rules" && method === "POST") {
      state.postCalls = (state.postCalls ?? 0) + 1;
      const body = JSON.parse(request.postData() ?? "{}");
      const stored = { id: "metric-1", name: body.name, event_key: "metric_alert", enabled: false, version: 1, updated_at: "2026-12-18T00:00:00Z", spec: body };
      state.rules = [stored];
      data = stored;
    } else if (path.startsWith("/api/business-rules/notification-rules/") && method === "PUT") {
      state.putCalls = (state.putCalls ?? 0) + 1;
      const body = JSON.parse(request.postData() ?? "{}");
      const id = path.split("/").pop() ?? "metric-1";
      const stored = { id, name: body.name, event_key: "metric_alert", enabled: false, version: 2, updated_at: "2026-12-18T00:00:00Z", spec: body };
      state.rules = [stored];
      data = stored;
    } else if (path === "/api/business-rules/notification-rules/fields") {
      data = fields;
    } else if (path === "/api/business-rules/notification-rules/pages") {
      if (state.pagesFailFirst) { state.pagesFailFirst = false; status = 500; } else data = state.pages;
    } else if (path === "/api/business-rules/notification-rules/metrics") {
      state.metricsCalls = (state.metricsCalls ?? 0) + 1;
      if (state.metricsFailFirst) { state.metricsFailFirst = false; status = 500; } else data = state.metrics;
    } else if (path === "/api/business-rules/notification-rules/simulate") {
      state.simulateCalls += 1;
      if (state.simulateFailFirst) {
        state.simulateFailFirst = false;
        status = 500;
      } else {
        data = {
          total: 2, matches: 1, unknowns: 1, no_matches: 0, delivery_count: 0,
          results: [
            { object_key: "UI_SYNTHETIC_SAMPLE_1", result: "match", reason: null, branches: [],
              trace: [{ logic: "and", result: "match", conditions: [{ field: "overdue_days", op: "gt", expected: 0, actual: 5, result: "match" }] }],
              rendered: { group: "【metric_alert】采购逾期 5天", personal: "【metric_alert】请处理" } },
            { object_key: "UI_SYNTHETIC_SAMPLE_1", result: "unknown", reason: "MISSING_HARD_FACT:store_attributed", branches: [], trace: [], rendered: { group: "", personal: "" } },
          ],
        };
      }
    } else if (path.endsWith("/targets")) {
      state.targetsCalls += 1;
      status = 500;
    } else if (path.endsWith("/versions")) {
      data = [{ version: 1, actor: "synthetic", created_at: "2026-12-18T00:00:00Z" }];
    } else if (path.includes("/restore/")) {
      data = null;
    } else if (path.endsWith("/deliveries")) {
      data = [];
    }
    await route.fulfill({
      status,
      contentType: "application/json",
      body: JSON.stringify({ success: status === 200, data: status === 200 ? data : null,
        error: status === 200 ? null : { code: "INTERNAL_ERROR" }, meta: null, request_id: "synthetic-e2e" }),
    });
  });
}

async function openNotifications(page: Page) {
  await page.goto("/#/settings/business-config");
  await expect(page.getByText("业务配置中心")).toBeVisible({ timeout: 15000 });
  await page.getByRole("tab", { name: /通知规则/ }).click();
  await page.getByRole("button",{name:"旧版草稿与采购计划试点"}).click();
  await expect(page.getByText("通知指标草稿（P1）")).toBeVisible();
}

async function pick(page: Page, label: string, option: string) {
  await page.locator(".ant-select").filter({ has: page.getByRole("combobox", { name: label }) })
    .locator(".ant-select-selector").click();
  await page.locator(".ant-select-item-option").filter({ hasText: option }).first().click();
}

function editorDialog(page: Page) {
  return page.getByRole("dialog").filter({ has: page.getByRole("tab", { name: "基本信息" }) });
}

test("catalog error retry, empty state and no live targets request", async ({ page }) => {
  const state: ApiState = { pagesFailFirst: true, pages: [], rules: [], simulateCalls: 0, simulateFailFirst: false, targetsCalls: 0, metrics: [] };
  await installRoutes(page, state);
  await openNotifications(page);
  await page.getByRole("button", { name: /新增规则/ }).click();
  const dialog = editorDialog(page);
  await expect(dialog.getByText("预警页面目录加载失败")).toBeVisible();
  await dialog.getByRole("button", { name: "重试页面" }).click();
  await expect(dialog.getByText("暂无可配置预警的业务页面，需先完成通知用途的数据源决策")).toBeVisible();
  expect(state.targetsCalls).toBe(0);
});

test("switches a test catalog metric with confirmation, resets, saves and reads back without enable or targets", async ({ page }) => {
  const state: ApiState = { pagesFailFirst: false, pages: [catalogPage], rules: [], simulateCalls: 0, simulateFailFirst: false, targetsCalls: 0, metrics: [overdueMetric, injectedMetric] };
  await installRoutes(page, state);
  await openNotifications(page);
  await page.getByRole("button", { name: /新增规则/ }).click();
  const dialog = editorDialog(page);
  await expect(dialog.getByText("新增通知规则")).toBeVisible();
  await pick(page, "业务页面", "采购看板");
  await pick(page, "预警指标", "采购逾期");
  await dialog.getByRole("tab", { name: "触发条件" }).click();
  await expect(dialog.getByText("逾期天数").first()).toBeVisible();
  await expect(dialog.getByText(/硬准入条件由系统固定/)).toBeVisible();

  await dialog.getByRole("tab", { name: "基本信息" }).click();
  await pick(page, "预警指标", "注入切换指标");
  await expect(page.getByText("切换预警指标？").first()).toBeVisible();
  await page.getByRole("button", { name: "切换并重置" }).click();
  await dialog.getByRole("tab", { name: "触发条件" }).click();
  await expect(dialog.getByText("WFS 未就绪").first()).toBeVisible();
  await dialog.getByRole("tab", { name: "发送策略" }).click();
  await expect(dialog.getByText(/新指标发送策略仅随草稿保存/)).toBeVisible();
  await expect(page.getByRole("button", { name: /^启用/ })).toHaveCount(0);

  await dialog.getByRole("tab", { name: "基本信息" }).click();
  await dialog.getByPlaceholder("例如：库存低于7天通知负责人").fill("采购逾期草稿");
  await dialog.getByRole("button", { name: "保存草稿" }).click();
  await expect(page.getByText("草稿已保存；未启用，不发送通知")).toBeVisible();
  await dialog.getByRole("button", { name: /取\s*消/ }).click();
  await expect(page.getByText("采购逾期草稿").first()).toBeVisible();
  await expect(page.getByText("指标：pmc_purchase_board.injected_switch_metric").first()).toBeVisible();
  expect(state.targetsCalls).toBe(0);
  expect(state.rules[0]).toMatchObject({ enabled: false, event_key: "metric_alert" });
});

test("simulation failure retries and exposes unknown, explainable trace and zero delivery", async ({ page }) => {
  const state: ApiState = { pagesFailFirst: false, pages: [catalogPage], rules: [], simulateCalls: 0, simulateFailFirst: true, targetsCalls: 0, metrics: [overdueMetric] };
  await installRoutes(page, state);
  await openNotifications(page);
  await page.getByRole("button", { name: /新增规则/ }).click();
  const dialog = editorDialog(page);
  await pick(page, "业务页面", "采购看板");
  await pick(page, "预警指标", "采购逾期");
  await dialog.getByRole("tab", { name: "模拟验证" }).click();
  await dialog.getByRole("combobox", { name: "样本 采购单阶段" }).click();
  await page.locator(".ant-select-item-option").filter({ hasText: /^S3$/ }).last().click();
  await dialog.getByRole("spinbutton", { name: "样本 逾期天数" }).fill("5");
  await dialog.getByRole("combobox", { name: "样本 已归属店铺" }).click();
  await page.locator(".ant-select-item-option").filter({ hasText: /^是$/ }).last().click();
  await dialog.getByRole("button", { name: "运行合成模拟" }).click();
  await expect(dialog.getByText("模拟验证失败")).toBeVisible();
  await dialog.getByRole("button", { name: "重试模拟" }).click();
  await expect(dialog.getByText(/命中 1，无法判断 1/)).toBeVisible();
  await expect(dialog.getByText(/投递数量 0/)).toBeVisible();
  await expect(dialog.getByText(/MISSING_HARD_FACT:store_attributed/)).toBeVisible();
  await expect(dialog.getByText("群消息预览（不发送）").first()).toBeVisible();
  expect(state.simulateCalls).toBe(2);
  expect(state.targetsCalls).toBe(0);
  const post = state.simulateCalls > 0;
  expect(post).toBe(true);
});

const scopedMetricSpec = {
  name: "采购逾期范围草稿", event_key: "metric_alert", enabled: false,
  page_key: "pmc_purchase_board", metric_key: overdueMetric.metric_key,
  scope: { store_id: ["S1"], sku: ["SKU-1"] },
  condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "overdue_days", op: "gt", value: 5 }] }] },
  recovery_condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "overdue_days", op: "lte", value: 1 }] }] },
  branches: [],
  recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false },
  group_template: "【{event_key}】逾期 {overdue_days} 天", personal_template: "【{event_key}】请处理 {overdue_days}",
  policy: { mode: "immediate", daily_time: "09:00", timezone: "UTC", aggregate_minutes: 30,
    quiet_from: null, quiet_until: null, cooldown_minutes: 45, daily_limit: 7, trigger: "on_enter",
    send_recovery: false, debounce_samples: 1, escalation_minutes: 0,
    escalation_recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false } },
};
const scopedMetricRule = { id: "metric-scope-1", name: scopedMetricSpec.name, event_key: "metric_alert", enabled: false, version: 1, updated_at: "2026-12-18T00:00:00Z", spec: scopedMetricSpec };
const legacyRule = {
  id: "legacy-1", name: "库存旧草稿", event_key: "inventory_alert", enabled: false, version: 2, updated_at: "2026-12-18T00:00:00Z",
  spec: {
    name: "库存旧草稿", event_key: "inventory_alert", enabled: false, scope: {},
    condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "available_stock", op: "lt", value: 10 }] }] },
    recovery_condition: null, branches: [],
    recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false },
    group_template: "【{event_key}】{message}", personal_template: "【{event_key}】{message}",
    policy: { mode: "immediate", daily_time: "09:00", timezone: "Asia/Shanghai", aggregate_minutes: 30,
      quiet_from: null, quiet_until: null, cooldown_minutes: 60, daily_limit: 100, trigger: "on_enter",
      send_recovery: true, debounce_samples: 1, escalation_minutes: 0,
      escalation_recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false } },
  },
};

test("F-05 save success with list reload failure retries only GET and a later save uses PUT", async ({ page }) => {
  const state: ApiState = { pagesFailFirst: false, pages: [catalogPage], rules: [], simulateCalls: 0, simulateFailFirst: false,
    targetsCalls: 0, metrics: [overdueMetric], listFailuresAfterPost: 1 };
  await installRoutes(page, state);
  await openNotifications(page);
  await page.getByRole("button", { name: /新增规则/ }).click();
  const dialog = editorDialog(page);
  await pick(page, "业务页面", "采购看板");
  await pick(page, "预警指标", "采购逾期");
  await dialog.getByPlaceholder("例如：库存低于7天通知负责人").fill("采购逾期草稿");
  await dialog.getByRole("button", { name: /保存草稿/ }).click();
  await expect(dialog.getByText("保存成功，但列表刷新失败")).toBeVisible();
  expect(state.postCalls).toBe(1);
  expect(state.putCalls ?? 0).toBe(0);

  await dialog.getByRole("button", { name: "重试刷新列表" }).click();
  await expect(dialog.getByText("保存成功，但列表刷新失败")).toHaveCount(0);
  expect(state.postCalls).toBe(1);
  expect(state.putCalls ?? 0).toBe(0);

  await dialog.getByRole("button", { name: /保存草稿/ }).click();
  await expect.poll(() => state.putCalls ?? 0).toBe(1);
  expect(state.postCalls).toBe(1);
});

test("F-06 an existing metric draft recovers after a failed catalog load and keeps its fields", async ({ page }) => {
  const state: ApiState = { pagesFailFirst: false, pages: [catalogPage], rules: [scopedMetricRule], simulateCalls: 0,
    simulateFailFirst: false, targetsCalls: 0, metrics: [overdueMetric], metricsFailFirst: true };
  await installRoutes(page, state);
  await openNotifications(page);
  await page.getByRole("row", { name: /采购逾期范围草稿/ }).getByRole("button", { name: /编辑/ }).click();
  const dialog = editorDialog(page);
  await expect(dialog.getByText("预警指标目录加载失败")).toBeVisible();
  await dialog.getByRole("button", { name: "重试指标" }).click();
  await expect(dialog.getByText(overdueMetric.description)).toBeVisible();
  await dialog.getByRole("tab", { name: "触发条件" }).click();
  await expect(dialog.getByRole("spinbutton", { name: "条件值" }).first()).toHaveValue("5");
  await dialog.getByRole("tab", { name: "基本信息" }).click();
  await expect(dialog.getByText("S1", { exact: true })).toBeVisible();

  await dialog.getByRole("button", { name: /保存草稿/ }).click();
  await expect.poll(() => state.putCalls ?? 0).toBe(1);
  expect(state.postCalls ?? 0).toBe(0);
  expect((state.rules[0].spec as Record<string, unknown>).scope).toEqual({ store_id: ["S1"], sku: ["SKU-1"] });
  expect((state.rules[0].spec as Record<string, unknown>).group_template).toBe(scopedMetricSpec.group_template);
});

test("F-07 legacy editing hides the metric catalog selector and metric editing hides the business-event selector", async ({ page }) => {
  const state: ApiState = { pagesFailFirst: false, pages: [catalogPage], rules: [legacyRule, scopedMetricRule],
    simulateCalls: 0, simulateFailFirst: false, targetsCalls: 0, metrics: [overdueMetric] };
  await installRoutes(page, state);
  await openNotifications(page);
  await page.getByRole("row", { name: /库存旧草稿/ }).getByRole("button", { name: /编辑/ }).click();
  const legacyDialog = editorDialog(page);
  await expect(legacyDialog.getByRole("combobox", { name: "业务事件" })).toBeVisible();
  await expect(legacyDialog.getByRole("combobox", { name: "业务页面" })).toHaveCount(0);
  await expect(legacyDialog.getByRole("button", { name: "保存配置" })).toBeVisible();
  await legacyDialog.getByRole("button", { name: /取\s*消/ }).click();

  await page.getByRole("row", { name: /采购逾期范围草稿/ }).getByRole("button", { name: /编辑/ }).click();
  const metricDialog = editorDialog(page);
  await expect(metricDialog.getByRole("combobox", { name: "业务事件" })).toHaveCount(0);
  await expect(metricDialog.getByRole("combobox", { name: "业务页面" })).toBeVisible();
});
