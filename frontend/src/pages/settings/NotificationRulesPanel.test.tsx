// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Modal } from "antd";
import { BackendRequestError } from "@/api/backendApi";
import type { NotificationMetric, NotificationRule, StoredNotificationRule } from "@/api/notificationRulesApi";

const mocks = vi.hoisted(() => ({
  getPages: vi.fn(), getMetrics: vi.fn(), getRules: vi.fn(), getFields: vi.fn(), getTargets: vi.fn(),
  putRule: vi.fn(), simulate: vi.fn(), getRevisions: vi.fn(), restore: vi.fn(),
  getDeliveries: vi.fn(), savePerson: vi.fn(),
}));
vi.mock("@/api/notificationRulesApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/notificationRulesApi")>();
  return {
    ...actual,
    getNotificationPages: mocks.getPages, getNotificationMetrics: mocks.getMetrics,
    getNotificationRules: mocks.getRules, getNotificationFields: mocks.getFields,
    getNotificationTargets: mocks.getTargets, putNotificationRule: mocks.putRule,
    simulateNotificationRule: mocks.simulate, getNotificationRevisions: mocks.getRevisions,
    restoreNotificationRevision: mocks.restore, getNotificationDeliveries: mocks.getDeliveries,
    saveNotificationPerson: mocks.savePerson,
  };
});

import NotificationRulesPanel from "./NotificationRulesPanel";

const overdueMetric: NotificationMetric = {
  page_key: "pmc_purchase_board", metric_key: "pmc_purchase_board.overdue_purchase_order",
  event_key: "metric_alert", label: "采购逾期", description: "采购看板行逾期天数（刷新快照）",
  condition_fields: [
    { key: "overdue_days", label: "逾期天数", kind: "number", operators: ["gt", "gte", "lt", "lte", "eq", "ne", "between"], unit: "天", default_op: "gt", default_value: 0 },
    { key: "stage_code", label: "采购单阶段", kind: "enum", operators: ["eq", "in", "not_in"], unit: null, enum_values: ["S2", "S3", "S4", "S9", "S0", "UNKNOWN"], default_op: null, default_value: null },
    { key: "wfs_not_ready", label: "WFS 未就绪", kind: "bool", operators: ["eq"], unit: null, default_op: null, default_value: null },
  ],
  scope_fields: { store: "store_id", sku: "sku" },
  business_timezone: "UTC", freshness_max_minutes: null, trigger_cadence: "after_refresh",
};
// Test-only injected catalog entry; it is never part of the production registry.
const injectedMetric: NotificationMetric = {
  ...overdueMetric, metric_key: "pmc_purchase_board.injected_second_metric", label: "注入测试指标",
  condition_fields: [{ key: "wfs_not_ready", label: "WFS 未就绪", kind: "bool", operators: ["eq"], unit: null, default_op: "eq", default_value: false }],
};
const pages = [{ page_key: "pmc_purchase_board", label: "采购看板", permission_key: "page:pmc:purchase-board:view", metrics_count: 2 }];
const fields = { inventory_alert: { available_stock: "number", risk_level: "enum", sku: "text" }, sync_failed: { failed_minutes: "number" } };
const targets = { groups: [], people: [] };
const savedSpec: NotificationRule = {
  name: "采购逾期草稿", event_key: "metric_alert", enabled: false,
  page_key: "pmc_purchase_board", metric_key: overdueMetric.metric_key, scope: {},
  condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "overdue_days", op: "gt", value: 0 }] }] },
  recovery_condition: null, branches: [], recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false },
  group_template: "【{event_key}】{message}", personal_template: "【{event_key}】{message}",
  policy: { mode: "immediate", daily_time: "09:00", timezone: "UTC", aggregate_minutes: 30, quiet_from: null, quiet_until: null,
    cooldown_minutes: 60, daily_limit: 100, trigger: "on_enter", send_recovery: false, debounce_samples: 1, escalation_minutes: 0,
    escalation_recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false } },
};
const stored: StoredNotificationRule = { id: "metric-1", name: savedSpec.name, event_key: "metric_alert", enabled: false, version: 1, updated_at: "2026-12-18T00:00:00Z", spec: savedSpec };

const legacyRule: StoredNotificationRule = {
  id: "legacy-1", name: "库存旧草稿", event_key: "inventory_alert", enabled: false, version: 2, updated_at: "2026-12-18T00:00:00Z",
  spec: {
    name: "库存旧草稿", event_key: "inventory_alert", enabled: false, scope: {},
    condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "available_stock", op: "lt", value: 10 }] }] },
    recovery_condition: null, branches: [], recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false },
    group_template: "【{event_key}】{message}", personal_template: "【{event_key}】{message}",
    policy: { mode: "immediate", daily_time: "09:00", timezone: "Asia/Shanghai", aggregate_minutes: 30, quiet_from: null, quiet_until: null,
      cooldown_minutes: 60, daily_limit: 100, trigger: "on_enter", send_recovery: true, debounce_samples: 1, escalation_minutes: 0,
      escalation_recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false } },
  },
};

const scopedSpec: NotificationRule = {
  ...savedSpec, name: "采购逾期范围草稿",
  scope: { store_id: ["S1"], sku: ["SKU-1"] },
  condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "overdue_days", op: "gt", value: 5 }] }] },
  recovery_condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "overdue_days", op: "lte", value: 1 }] }] },
  group_template: "【{event_key}】逾期 {overdue_days} 天",
  personal_template: "【{event_key}】请处理 {overdue_days}",
  policy: { ...savedSpec.policy, cooldown_minutes: 45, daily_limit: 7 },
};
const storedScoped: StoredNotificationRule = { ...stored, id: "metric-scope-1", name: scopedSpec.name, spec: scopedSpec };

function selectOption(label: string, optionText: string | RegExp) {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: label }));
  const option = screen.getAllByText(optionText).at(-1);
  if (!option) throw new Error(`option not found: ${String(optionText)}`);
  fireEvent.click(option);
}
function selectText(label: string): HTMLElement {
  const input = screen.getByRole("combobox", { name: label });
  const wrapper = input.closest(".ant-select");
  if (!wrapper) throw new Error(`select wrapper not found: ${label}`);
  return wrapper as HTMLElement;
}

beforeEach(() => {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }));
  globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  mocks.getPages.mockReset().mockResolvedValue(pages);
  mocks.getMetrics.mockReset().mockResolvedValue([overdueMetric, injectedMetric]);
  mocks.getRules.mockReset().mockResolvedValue([]);
  mocks.getFields.mockReset().mockResolvedValue(fields);
  mocks.getTargets.mockReset().mockResolvedValue(targets);
  mocks.putRule.mockReset();
  mocks.simulate.mockReset();
});
afterEach(cleanup);

async function openNewMetricEditor() {
  render(<NotificationRulesPanel canManage />);
  await screen.findByText("通知指标草稿（P1）");
  await waitFor(() => expect(mocks.getPages).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("button", { name: /新增规则/ }));
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => expect(within(dialog).getByRole("combobox", { name: "业务页面" })).toBeEnabled());
  selectOption("业务页面", "采购看板（2 个已批准指标）");
  await waitFor(() => expect(mocks.getMetrics).toHaveBeenCalledWith("pmc_purchase_board"));
  selectOption("预警指标", "采购逾期");
  await waitFor(() => expect(selectText("预警指标")).toHaveTextContent("采购逾期"));
  return dialog;
}

describe("NotificationRulesPanel catalog drafts", () => {
  it("shows an explicit empty catalog and never requests live targets", async () => {
    mocks.getPages.mockResolvedValue([]);
    render(<NotificationRulesPanel canManage />);
    await waitFor(() => expect(mocks.getPages).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: /新增规则/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("暂无可配置预警的业务页面，需先完成通知用途的数据源决策")).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "业务页面" })).toBeDisabled();
    expect(mocks.getTargets).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /启用/ })).not.toBeInTheDocument();
  });

  it("shows a catalog load error and recovers after retry", async () => {
    mocks.getPages.mockReset().mockRejectedValueOnce(new BackendRequestError(500, "INTERNAL_ERROR")).mockResolvedValue([]);
    render(<NotificationRulesPanel canManage />);
    fireEvent.click(await screen.findByRole("button", { name: /新增规则/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("预警页面目录加载失败")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "重试页面" }));
    await waitFor(() => expect(mocks.getPages).toHaveBeenCalledTimes(2));
    expect(await within(dialog).findByText("暂无可配置预警的业务页面，需先完成通知用途的数据源决策")).toBeInTheDocument();
  });

  it("derives condition defaults and operators from the catalog and resets on metric switch", async () => {
    const confirmSpy = vi.spyOn(Modal, "confirm").mockImplementation((config) => {
      (config as { onOk?: () => void }).onOk?.();
      return { destroy: vi.fn(), update: vi.fn() } as never;
    });
    const dialog = await openNewMetricEditor();
    fireEvent.click(within(dialog).getByRole("tab", { name: "触发条件" }));
    expect(within(dialog).getByText(/硬准入条件由系统固定/)).toBeInTheDocument();
    expect(selectText("条件字段")).toHaveTextContent("逾期天数");
    expect(within(dialog).getByRole("combobox", { name: "条件运算符" })).toBeInTheDocument();
    expect(within(dialog).getByRole("spinbutton", { name: "条件值" })).toHaveValue("0");
    expect(within(dialog).getByText(/新指标的恢复条件与条件分支同样只使用该指标的目录字段/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByText("单独设置恢复阈值（避免指标在边界波动）"));
    expect(within(dialog).getByText("恢复条件：符合时解除当前异常")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: /添加条件分支/ }));
    expect(within(dialog).getByDisplayValue("严重分支")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("tab", { name: "基本信息" }));
    selectOption("预警指标", "注入测试指标");
    await waitFor(() => expect(confirmSpy).toHaveBeenCalled());
    expect(confirmSpy.mock.calls[0][0]).toMatchObject({ title: "切换预警指标？" });
    await waitFor(() => expect(selectText("预警指标")).toHaveTextContent("注入测试指标"));
    fireEvent.click(within(dialog).getByRole("tab", { name: "触发条件" }));
    await waitFor(() => expect(selectText("条件字段")).toHaveTextContent("WFS 未就绪"));
    expect(within(dialog).queryByText("恢复条件：符合时解除当前异常")).not.toBeInTheDocument();
    expect(within(dialog).queryByDisplayValue("严重分支")).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("tab", { name: "发送策略" }));
    expect(within(dialog).getByText(/新指标发送策略仅随草稿保存/)).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /启用/ })).not.toBeInTheDocument();
    confirmSpy.mockRestore();
  });

  it("saves an enabled=false draft and re-reads it", async () => {
    mocks.putRule.mockResolvedValue(stored);
    mocks.getRules.mockResolvedValueOnce([]).mockResolvedValue([stored]);
    mocks.getRevisions.mockResolvedValue([{ version: 1, actor: "synthetic", created_at: "2026-12-18T00:00:00Z" }]);
    mocks.restore.mockResolvedValue(undefined);
    const dialog = await openNewMetricEditor();
    fireEvent.change(within(dialog).getByPlaceholderText("例如：库存低于7天通知负责人"), { target: { value: "采购逾期草稿" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存草稿" }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalled());
    const [spec, id] = mocks.putRule.mock.calls[0];
    expect(id).toBeUndefined();
    expect(spec).toMatchObject({ page_key: "pmc_purchase_board", metric_key: overdueMetric.metric_key, event_key: "metric_alert", enabled: false });
    expect(spec.recipients).toEqual({ group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false });
    expect(mocks.getTargets).not.toHaveBeenCalled();
    await waitFor(() => expect(mocks.getRules).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(selectText("预警指标")).toHaveTextContent("采购逾期"));
  });

  it("restores a metric rule version from the list", async () => {
    mocks.getRules.mockResolvedValue([stored]);
    mocks.getRevisions.mockResolvedValue([{ version: 1, actor: "synthetic", created_at: "2026-12-18T00:00:00Z" }]);
    mocks.restore.mockResolvedValue(undefined);
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("采购逾期草稿")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "版本" }));
    fireEvent.click(await screen.findByRole("button", { name: "恢复" }));
    const confirmButton = await waitFor(() => {
      const found = screen.getAllByRole("button").find(b => /^(OK|确\s*定)$/.test((b.textContent ?? "").trim()));
      if (!found) throw new Error("confirm button not ready");
      return found;
    });
    fireEvent.click(confirmButton);
    await waitFor(() => expect(mocks.restore).toHaveBeenCalledWith("metric-1", 1));
  });

  it("explains unknown results with zero delivery and retries a failed simulation", async () => {
    mocks.simulate.mockRejectedValueOnce(new BackendRequestError(422, "NOTIFICATION_METRIC_FIELD_UNREGISTERED"));
    const dialog = await openNewMetricEditor();
    fireEvent.click(within(dialog).getByRole("tab", { name: "模拟验证" }));
    expect(within(dialog).getByText(/不连接业务库、不读取收件人目录、不发送消息/)).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "样本 采购单阶段" })).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "样本 已归属店铺" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "运行合成模拟" }));
    expect(await within(dialog).findByText("模拟验证失败")).toBeInTheDocument();
    expect(within(dialog).getByText(/NOTIFICATION_METRIC_FIELD_UNREGISTERED/)).toBeInTheDocument();

    mocks.simulate.mockResolvedValueOnce({ total: 1, matches: 0, unknowns: 1, no_matches: 0, delivery_count: 0,
      results: [{ object_key: "UI_SYNTHETIC_SAMPLE_1", result: "unknown", reason: "MISSING_HARD_FACT", branches: [],
        trace: [{ logic: "and", result: "unknown", conditions: [{ field: "overdue_days", op: "gt", expected: 0, actual: null, result: "unknown" }] }],
        rendered: { group: "【metric_alert】", personal: "【metric_alert】" } }] });
    fireEvent.click(within(dialog).getByRole("button", { name: "重试模拟" }));
    expect(await within(dialog).findByText(/无法判断 1/)).toBeInTheDocument();
    expect(within(dialog).getByText(/投递数量 0/)).toBeInTheDocument();
    expect(within(dialog).getByText(/MISSING_HARD_FACT/)).toBeInTheDocument();
    expect(within(dialog).getByText(/群消息预览（不发送）/)).toBeInTheDocument();
    const [, samples] = mocks.simulate.mock.calls[1];
    expect(samples[0].facts).toEqual({});
    expect(mocks.getTargets).not.toHaveBeenCalled();
  });

  it("keeps the legacy editor path and loads live targets only there", async () => {
    mocks.getRules.mockResolvedValue([legacyRule]);
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("库存旧草稿")).toBeInTheDocument();
    expect(mocks.getTargets).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole("button", { name: /编辑/ })[0]);
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(mocks.getTargets).toHaveBeenCalled());
    expect(within(dialog).getByRole("combobox", { name: "业务事件" })).toBeInTheDocument();
    expect(within(dialog).getByText(/通知发送暂不可启用/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "保存配置" })).toBeInTheDocument();
  });
});

describe("NotificationRulesPanel F-05/F-06/F-07 regressions", () => {
  it("F-05: a failed list refresh after save is not a save failure and retry is GET-only; next save is PUT", async () => {
    mocks.putRule.mockResolvedValue(stored);
    const dialog = await openNewMetricEditor();
    fireEvent.change(within(dialog).getByPlaceholderText("例如：库存低于7天通知负责人"), { target: { value: "采购逾期草稿" } });
    mocks.getRules.mockRejectedValueOnce(new BackendRequestError(500, "INTERNAL_ERROR")).mockResolvedValueOnce([stored]);

    fireEvent.click(within(dialog).getByRole("button", { name: "保存草稿" }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(1));
    expect(await within(dialog).findByText("保存成功，但列表刷新失败")).toBeInTheDocument();
    expect(within(dialog).queryByText(/^保存失败/)).not.toBeInTheDocument();
    expect(mocks.putRule.mock.calls[0][1]).toBeUndefined();

    fireEvent.click(within(dialog).getByRole("button", { name: "重试刷新列表" }));
    await waitFor(() => expect(mocks.getRules).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(within(dialog).queryByText("保存成功，但列表刷新失败")).not.toBeInTheDocument());
    expect(mocks.putRule).toHaveBeenCalledTimes(1);

    fireEvent.click(within(dialog).getByRole("button", { name: /保存草稿/ }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(2));
    expect(mocks.putRule.mock.calls[1][1]).toBe("metric-1");
  });

  it("F-05: ignores repeated save clicks while the first request is in flight", async () => {
    let resolveSave: (v: StoredNotificationRule) => void = () => {};
    mocks.putRule.mockImplementation(() => new Promise<StoredNotificationRule>(resolve => { resolveSave = resolve; }));
    const dialog = await openNewMetricEditor();
    fireEvent.change(within(dialog).getByPlaceholderText("例如：库存低于7天通知负责人"), { target: { value: "采购逾期草稿" } });
    const button = within(dialog).getByRole("button", { name: "保存草稿" });
    fireEvent.click(button);
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(1));
    await act(async () => { resolveSave(stored); });
    await waitFor(() => expect(mocks.getRules).toHaveBeenCalledTimes(2));
  });

  it("F-05: a locally merged saved row keeps the server id after closing and reopening the editor", async () => {
    mocks.putRule.mockResolvedValue(stored);
    const dialog = await openNewMetricEditor();
    fireEvent.change(within(dialog).getByPlaceholderText("例如：库存低于7天通知负责人"), { target: { value: "采购逾期草稿" } });
    mocks.getRules.mockRejectedValueOnce(new BackendRequestError(500, "INTERNAL_ERROR"));
    fireEvent.click(within(dialog).getByRole("button", { name: "保存草稿" }));
    expect(await within(dialog).findByText("保存成功，但列表刷新失败")).toBeInTheDocument();
    await waitFor(() => expect(within(dialog).getByRole("button", { name: /取\s*消/ })).toBeEnabled());

    fireEvent.click(within(dialog).getByRole("button", { name: /取\s*消/ }));
    expect(await screen.findByText("采购逾期草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /编辑/ }));
    await screen.findByText("编辑通知规则");
    const reopened = screen.getAllByRole("dialog").at(-1)!;
    fireEvent.click(within(reopened).getByRole("button", { name: /保存草稿/ }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(2));
    expect(mocks.putRule.mock.calls[1][1]).toBe("metric-1");
  });

  it("F-06: an existing metric draft recovers after a failed catalog load and keeps its draft fields", async () => {
    mocks.getRules.mockResolvedValue([storedScoped]);
    mocks.getMetrics.mockRejectedValueOnce(new BackendRequestError(500, "INTERNAL_ERROR"));
    mocks.putRule.mockResolvedValue({ ...storedScoped, version: 2 });
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("采购逾期范围草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /编辑/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("预警指标目录加载失败")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("tab", { name: "触发条件" }));
    expect(within(dialog).getByText("未读取到指标目录定义，无法编辑条件；请重新选择已批准指标。")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("tab", { name: "基本信息" }));

    fireEvent.click(within(dialog).getByRole("button", { name: "重试指标" }));
    await waitFor(() => expect(mocks.getMetrics).toHaveBeenCalledTimes(2));
    expect(await within(dialog).findByText(overdueMetric.description)).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("tab", { name: "触发条件" }));
    expect(within(dialog).getAllByRole("spinbutton", { name: "条件值" })[0]).toHaveValue("5");
    fireEvent.click(within(dialog).getByRole("tab", { name: "基本信息" }));
    expect(within(dialog).getByText("S1")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "保存草稿" }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(1));
    const [spec, id] = mocks.putRule.mock.calls[0];
    expect(id).toBe("metric-scope-1");
    expect(spec.scope).toEqual({ store_id: ["S1"], sku: ["SKU-1"] });
    expect(spec.condition).toEqual(scopedSpec.condition);
    expect(spec.recovery_condition).toEqual(scopedSpec.recovery_condition);
    expect(spec.group_template).toBe(scopedSpec.group_template);
    expect(spec.policy.cooldown_minutes).toBe(45);
    expect(spec.policy.daily_limit).toBe(7);
  });

  it("F-06: a stale metric response cannot overwrite the current editor", async () => {
    let resolveSlow: (v: NotificationMetric[]) => void = () => {};
    mocks.getRules.mockResolvedValue([storedScoped]);
    mocks.getMetrics.mockImplementationOnce(() => new Promise<NotificationMetric[]>(resolve => { resolveSlow = resolve; }))
      .mockResolvedValue([overdueMetric, injectedMetric]);
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("采购逾期范围草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /编辑/ }));
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(mocks.getMetrics).toHaveBeenCalledTimes(1));

    fireEvent.click(within(dialog).getByRole("button", { name: /取\s*消/ }));
    fireEvent.click(screen.getByRole("button", { name: /新增规则/ }));
    await screen.findByText("新增通知规则");
    const blankDialog = screen.getAllByRole("dialog").at(-1)!;

    await act(async () => { resolveSlow([overdueMetric, injectedMetric]); });
    expect(within(blankDialog).queryByText(overdueMetric.description)).not.toBeInTheDocument();
    expect(within(blankDialog).queryByText("采购逾期")).not.toBeInTheDocument();
  });

  it("F-06: reports a missing draft metric and a permission failure clearly", async () => {
    const gone: StoredNotificationRule = { ...storedScoped, id: "metric-gone-1",
      spec: { ...scopedSpec, metric_key: "pmc_purchase_board.gone_metric" } };
    mocks.getRules.mockResolvedValue([gone]);
    const { unmount } = render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("采购逾期范围草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /编辑/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/当前草稿引用的预警指标已失效或不可见/)).toBeInTheDocument();
    unmount();

    mocks.getRules.mockResolvedValue([storedScoped]);
    mocks.getMetrics.mockRejectedValueOnce(new BackendRequestError(403, "FORBIDDEN"));
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("采购逾期范围草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /编辑/ }));
    const denied = await screen.findByRole("dialog");
    expect(await within(denied).findByText("预警指标目录加载失败")).toBeInTheDocument();
    expect(within(denied).getByText(/当前账号无权限配置预警规则/)).toBeInTheDocument();
  });

  it("F-07: a legacy rule editor hides the metric catalog selector and stays on the legacy path", async () => {
    mocks.getRules.mockResolvedValue([legacyRule]);
    mocks.putRule.mockResolvedValue({ ...legacyRule, version: 3 });
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("库存旧草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /编辑/ }));
    const dialog = await screen.findByRole("dialog");

    expect(within(dialog).getByRole("combobox", { name: "业务事件" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("combobox", { name: "业务页面" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("combobox", { name: "预警指标" })).not.toBeInTheDocument();
    expect(within(dialog).getByText("旧通知规则保持业务事件配置")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("tab", { name: "模拟验证" }));
    expect(within(dialog).getByText("离线样本模拟，不产生发送记录，也不会通知飞书。")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("tab", { name: "基本信息" }));

    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(1));
    const [spec, id] = mocks.putRule.mock.calls[0];
    expect(id).toBe("legacy-1");
    expect(spec.event_key).toBe("inventory_alert");
    expect(spec.page_key).toBeUndefined();
    expect(spec.metric_key).toBeUndefined();
  });

  it("F-07: a metric rule editor hides the business-event selector and metric copy POSTs a new id", async () => {
    mocks.getRules.mockResolvedValue([stored]);
    mocks.putRule.mockResolvedValue({ ...stored, id: "metric-copy-2", name: "采购逾期草稿（副本）" });
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("采购逾期草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "复制" }));
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(within(dialog).getByText(overdueMetric.description)).toBeInTheDocument());
    expect(within(dialog).queryByRole("combobox", { name: "业务事件" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "业务页面" })).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "保存草稿" }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(1));
    expect(mocks.putRule.mock.calls[0][1]).toBe("");
    expect(mocks.putRule.mock.calls[0][0]).toMatchObject({ name: "采购逾期草稿（副本）", event_key: "metric_alert", metric_key: overdueMetric.metric_key });
    await waitFor(() => expect(mocks.getRules).toHaveBeenCalledTimes(2));
    fireEvent.click(within(dialog).getByRole("button", { name: /保存草稿/ }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(2));
    expect(mocks.putRule.mock.calls[1][1]).toBe("metric-copy-2");
  });

  it("F-07: copying a legacy rule cannot switch it to the metric type", async () => {
    mocks.getRules.mockResolvedValue([legacyRule]);
    mocks.putRule.mockResolvedValue({ ...legacyRule, id: "legacy-copy-2" });
    render(<NotificationRulesPanel canManage />);
    expect(await screen.findByText("库存旧草稿")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "复制" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByRole("combobox", { name: "业务页面" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "业务事件" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => expect(mocks.putRule).toHaveBeenCalledTimes(1));
    expect(mocks.putRule.mock.calls[0][0].event_key).toBe("inventory_alert");
    expect(mocks.putRule.mock.calls[0][1]).toBe("");
  });
});
