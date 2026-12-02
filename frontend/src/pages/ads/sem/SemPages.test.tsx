// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import SemBillingPage from "./SemBillingPage";
import SemCampaignsPage from "./SemCampaignsPage";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));
vi.mock("@/components/page/PageShell", () => ({ default: ({ children, headerActions }: { children: ReactNode; headerActions?: ReactNode }) => <div>{headerActions}{children}</div> }));
vi.mock("@/pages/finance/FinanceBoardFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/pages/finance/FinanceBoardFrame")>()),
  default: ({ title, subtitle, summary, children }: { title: string; subtitle?: ReactNode; summary?: ReactNode; children?: ReactNode }) => <div><h1>{title}</h1><p>{subtitle}</p>{summary}{children}</div>,
}));
vi.mock("@/pages/finance/payout-recon/HelpButton", () => ({ default: () => null }));
vi.mock("./SemFilterBar", () => ({ default: () => <div data-testid="filters" /> }));
vi.mock("@/pages/finance/payout-recon/BoardTable", () => ({
  default: ({ rows, columns, emptyTitle, totals }: { rows: Record<string, unknown>[]; columns: { key?: string; render?: (dom: unknown, row: unknown) => ReactNode }[]; emptyTitle: string; totals?: Record<string, ReactNode> }) => (
    <div>
      {rows.length === 0 ? <p>{emptyTitle}</p> : rows.map((row, index) => (
        <div key={index} data-testid="row">{columns.map((column) => <span key={column.key}>{column.render?.(null, row)}</span>)}</div>
      ))}
      {totals && <div data-testid="totals">{Object.values(totals)}</div>}
    </div>
  ),
}));

const FRESH = { latest_report_date: "2026-11-29", latest_invoice_date: "2026-11-30", last_synced_at: "2026-12-01T09:38:00Z" };
const metrics = { impressions: 100, clicks: 5, ctr: "0.0500", ad_spend: "10.00", sales: "40.00", roas: "4.0000" };
const billingRow = { period: "2026-11-30", store_id: "9001", store_name: "SYN01", bill_charge: "-10.00", bill_refund: "1.00", bill_net: "-9.00", api_charge: "-10.00", api_refund: "0.00", charge_diff: "0.00", refund_diff: "1.00" };

const serve = (routes: Record<string, () => unknown>) => {
  vi.mocked(backendRequest).mockImplementation((async (url: string) => {
    const hit = Object.keys(routes).find((path) => url.startsWith(path));
    if (!hit) throw new Error(`unexpected ${url}`);
    return { data: routes[hit]() };
  }) as never);
};

const show = (node: ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
const page = (key: string, title: string) => ({ key, title } as NavigationPage);

// 用花括号：beforeEach 返回的函数会被当成清理函数调用，mockReset() 返回的正是这个模拟函数
beforeEach(() => { vi.mocked(backendRequest).mockReset(); });
afterEach(cleanup);

describe("SemBillingPage", () => {
  it("asks for this month by day in USD and marks a non-zero difference", async () => {
    serve({
      "/api/ads/sem/billing": () => ({ granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", rows: [billingRow], totals: { ...billingRow }, fx_missing_months: [] }),
      "/api/ads/sem/freshness": () => FRESH,
    });
    show(<SemBillingPage page={page("ads_sem_billing", "SEM 账单")} />);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    const url = vi.mocked(backendRequest).mock.calls.map(([path]) => String(path)).find((path) => path.startsWith("/api/ads/sem/billing")) ?? "";
    expect(url).toContain("granularity=day");
    expect(url).toContain("currency=USD");
    expect(screen.getByText("SYN01")).toBeTruthy();
    // 返还差额 1.00 不为 0：标红（行里一个、合计里一个）；扣费差额 0 不标红
    expect(document.querySelectorAll(".ant-typography-danger")).toHaveLength(2);
    expect(screen.getByText(/扣费记录到 2026-11-30/)).toBeTruthy();
  });

  it("lists months without an exchange rate", async () => {
    serve({
      "/api/ads/sem/billing": () => ({ granularity: "month", currency: "CNY", start: "2026-11-01", end: "2026-12-02", rows: [], totals: null, fx_missing_months: ["2026-12"] }),
      "/api/ads/sem/freshness": () => FRESH,
    });
    show(<SemBillingPage page={page("ads_sem_billing", "SEM 账单")} />);
    expect(await screen.findByText(/还没有财务汇率.*2026-12/)).toBeTruthy();
    expect(screen.getByText("没有 SEM 账单")).toBeTruthy();
  });

  it("shows a plain-language error instead of the table", async () => {
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.startsWith("/api/ads/sem/freshness")) return { data: FRESH };
      throw new BackendRequestError(403, "FORBIDDEN");
    }) as never);
    show(<SemBillingPage page={page("ads_sem_billing", "SEM 账单")} />);
    expect(await screen.findByText(/只开放给超级管理员/)).toBeTruthy();
    expect(screen.queryByTestId("row")).toBeNull();
  });
});

describe("SemCampaignsPage", () => {
  it("shows campaign rows with paging and a page-wide total", async () => {
    serve({
      "/api/ads/sem/campaigns": () => ({
        granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", page: 1, page_size: 50, total: 1, totals: metrics,
        rows: [{ period: "2026-11-30", store_id: "9001", store_name: "SYN01", campaign_id: "77", campaign_name: "活动一", metrics, items: [
          { item_id: "900001", sku: "SYN-1", local_sku: "L-1", product_name: "测试品", owner: "负责人甲", metrics },
        ] }],
        fx_missing_months: [],
      }),
      "/api/ads/sem/freshness": () => ({ latest_report_date: null, latest_invoice_date: null, last_synced_at: null }),
    });
    show(<SemCampaignsPage page={page("ads_sem_campaigns", "SEM 广告活动")} />);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    expect(screen.getByText("活动一")).toBeTruthy();
    expect(screen.getByText("1 个商品")).toBeTruthy();
    expect(screen.getAllByText("5.00%").length).toBeGreaterThan(0);
    const url = vi.mocked(backendRequest).mock.calls.map(([path]) => String(path)).find((path) => path.startsWith("/api/ads/sem/campaigns")) ?? "";
    expect(url).toContain("page=1");
    expect(url).toContain("page_size=50");
    await waitFor(() => expect(screen.getByText(/任务中心/)).toBeTruthy());
  });
});
