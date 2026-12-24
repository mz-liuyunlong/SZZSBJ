// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Parameter, Studio } from "@/api/notificationStudio";

const mocks = vi.hoisted(() => ({ fetchStudio: vi.fn() }));
vi.mock("@/api/notificationStudio", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/notificationStudio")>();
  return { ...actual, fetchStudio: mocks.fetchStudio };
});

import NotificationStudio from "./NotificationStudio";

const parameter = (
  label: string,
  unit: string,
  sample: string | number,
  initial: number,
  op: string,
  choices: Record<string, string> = {},
): Parameter => ({ label, unit, choices, sample, initial, op });

const pages: Studio["pages"] = {
  pmc_purchase_board: {
    overdue_days: parameter("逾期天数", "天", 5, 3, "大于"),
    stage_code: parameter("采购阶段", "", "S2", 0, "属于", {
      S2: "S2",
      S3: "S3",
      S4: "S4",
    }),
    purchase_cycle_days: parameter("采购交期", "天", 7, 7, "大于"),
    sku_cycle_days: parameter("实际采购交期", "天", 7, 7, "大于"),
    progress_percent: parameter("收货进度", "%", 40, 50, "小于"),
  },
  sales_daily_sales: {
    sales_amount: parameter("日销售额", "USD", 840, 1000, "小于"),
    order_count: parameter("订单量", "单", 36, 50, "小于"),
    ad_spend_amount: parameter("广告费", "USD", 25, 20, "大于"),
    gross_margin: parameter("利润率", "%", 15, 10, "小于"),
  },
  ads_sem_campaigns: {
    impressions: parameter("展示", "次", 1200, 1000, "大于"),
    clicks: parameter("点击", "次", 60, 50, "大于"),
    ad_spend: parameter("花费", "USD", 25, 20, "大于"),
    sales: parameter("销售额", "USD", 100, 80, "大于"),
    ctr: parameter("点击率", "%", 0.5, 1, "小于"),
    roas: parameter("ROAS", "倍", 1.5, 2, "小于"),
  },
  products_new_product_analysis: {
    score: parameter("自动评分", "分", 55, 60, "小于"),
    sales_units: parameter("销量", "件", 120, 100, "大于"),
  },
};

const studio: Studio = {
  pages,
  accounts: ["primary"],
  scopes: {
    pmc_purchase_board: ["store", "owner", "sku"],
    sales_daily_sales: ["store", "sku"],
    ads_sem_campaigns: ["store"],
    products_new_product_analysis: ["store", "sku"],
  },
  options: [],
  people: {},
  rules: [],
  installed: true,
  outbound: false,
  trial_enabled: true,
  auto_enabled: false,
};

beforeEach(() => {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  window.scrollTo = vi.fn();
  mocks.fetchStudio.mockReset().mockResolvedValue(studio);
});
afterEach(cleanup);

async function openNewRule(pageName?: RegExp) {
  render(<NotificationStudio canManage connectors={[]} onCreated={() => undefined} />);
  const add = await screen.findByRole("button", { name: /新增规则/ });
  if (pageName) {
    fireEvent.click(screen.getByRole("button", { name: pageName }));
  }
  fireEvent.click(add);
  await screen.findByText("新增通知规则");
}

function openConditionFieldSelect(index = 0): HTMLInputElement {
  const inputs = screen.getAllByRole("combobox", { name: "条件字段" });
  fireEvent.mouseDown(inputs[index]);
  return inputs[index] as HTMLInputElement;
}

function optionTexts(): string[] {
  return Array.from(
    document.querySelectorAll<HTMLElement>(".ant-select-item-option-content"),
  ).map((node) => node.textContent?.trim() ?? "");
}

describe("NotificationStudio 条件字段字段覆盖", () => {
  it("条件字段 options 包含新增字段并保留旧字段", async () => {
    await openNewRule();
    openConditionFieldSelect();
    await waitFor(() => expect(optionTexts()).toContain("采购交期"));
    expect(optionTexts()).toContain("逾期天数");
    expect(optionTexts()).toContain("收货进度");
  });

  it("条件字段 showSearch 可按中文 label 过滤", async () => {
    await openNewRule();
    const input = openConditionFieldSelect();
    await waitFor(() => expect(optionTexts()).toContain("采购交期"));
    fireEvent.change(input, { target: { value: "采购交期" } });
    await waitFor(() => expect(optionTexts()).toContain("采购交期"));
    expect(optionTexts()).not.toContain("逾期天数");
  });

  it("每日销售页输入「广告」能筛到「广告费」", async () => {
    await openNewRule(/每日销售/);
    const input = openConditionFieldSelect();
    await waitFor(() => expect(optionTexts()).toContain("广告费"));
    fireEvent.change(input, { target: { value: "广告" } });
    await waitFor(() => expect(optionTexts()).toContain("广告费"));
    expect(optionTexts()).not.toContain("日销售额");
  });

  it("消息展示字段 options 也包含新增字段", async () => {
    await openNewRule();
    fireEvent.click(screen.getByRole("tab", { name: /通知内容/ }));
    const input = await screen.findByRole("combobox", { name: "消息展示字段" });
    fireEvent.mouseDown(input);
    await waitFor(() => expect(optionTexts()).toContain("采购交期"));
    expect(optionTexts()).toContain("逾期天数");
  });

  it("新增数据源页面 SEM 广告活动由 navigation + data.pages 自动显示并带出新字段", async () => {
    await openNewRule(/SEM 广告活动/);
    openConditionFieldSelect();
    await waitFor(() => expect(optionTexts()).toContain("展示"));
    expect(optionTexts()).toContain("点击率");
    expect(optionTexts()).toContain("ROAS");
  });

  it("新增数据源页面新品表现带出 data.pages 字段，未接入的页面不出现", async () => {
    await openNewRule(/新品表现/);
    openConditionFieldSelect();
    await waitFor(() => expect(optionTexts()).toContain("自动评分"));
    expect(optionTexts()).toContain("销量");
    expect(screen.queryByRole("button", { name: /SEM 账单/ })).toBeNull();
  });
});
