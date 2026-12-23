// @vitest-environment jsdom
/** 以无单号多渠道费用为例，核验店铺单列与商品表空状态在同一页的展示。 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import type { NavigationPage } from "@/config/navigation";
import SettlementProfitPage from "./SettlementProfitPage";
import { previousMonth, type ApiReconcileRow, type ApiSummary } from "./settlementProfitApi";

vi.mock("@/components/page/PageShell", () => ({
  default: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("@/pages/auth/authApi", () => ({
  fetchCurrentUser: async () => ({ permissions: ["page:finance:settlement-profit:view"] }),
}));
vi.mock("./StoreItemsSection", () => ({ default: () => null }));
vi.mock("@/api/backendApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/backendApi")>()),
  backendRequest: async (url: string) => {
    if (url.includes("/reconcile")) {
      const zero = "0.0000";
      const period: ApiReconcileRow = {
        store_id: "1", store_name: "合成店", period_key: previousMonth(), bill_month: previousMonth(),
        bill_total_usd: "-4.0000", store_columns_usd: "-4.0000", order_lines_usd: zero,
        item_allocated_usd: zero, store_items_usd: zero, pending_usd: zero, diff_usd: zero,
        wfs_detail_vs_bill_usd: zero, inbound_vs_bill_usd: zero, ad_vs_bill_usd: zero,
        company_income_usd: zero, status: "ok", walmart_payable_usd: null, detail: {},
      };
      return { data: { items: [period] } };
    }
    if (!url.includes("/summary")) throw new Error(`未模拟的请求 ${url}`);
    const data: ApiSummary = {
      items: [], total: 0, page: 1, page_size: 100, totals: {}, months: [previousMonth()],
      store_columns: [{
        store_id: "1", kind: "mcf", period_key: previousMonth(), amount_usd: "-4.0000",
        assign_status: "not_applicable", notes: [],
      }],
    };
    return { data };
  },
}));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("仅有无订单号多渠道配送费时，商品空表提示查看店铺单列费用", async () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: false, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }));
  const page = {
    key: "finance_settlement_profit", title: "结算利润", path: "/finance/settlement-profit",
    permissionKey: "page:finance:settlement-profit:view",
  } as NavigationPage;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SettlementProfitPage page={page} />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("多渠道配送费（无订单号）")).toBeTruthy();
  expect(await screen.findByText("平")).toBeTruthy();
  const table = within(screen.getByRole("region", { name: "结算利润表格" }));
  expect(table.getByText("当前筛选下没有商品利润明细")).toBeTruthy();
  expect(table.getByText(/本月有店铺单列费用/)).toBeTruthy();
  expect(table.queryByText(/还没有算过/)).toBeNull();
});
