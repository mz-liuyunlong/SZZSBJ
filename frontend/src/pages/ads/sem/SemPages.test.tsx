// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { backendDownload, backendRequest, BackendRequestError } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import SemBillingPage from "./SemBillingPage";
import SemCampaignsPage from "./SemCampaignsPage";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn(), backendDownload: vi.fn() }));
vi.mock("@/components/page/PageShell", () => ({ default: ({ children, headerActions }: { children: ReactNode; headerActions?: ReactNode }) => <div>{headerActions}{children}</div> }));
vi.mock("@/pages/finance/FinanceBoardFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/pages/finance/FinanceBoardFrame")>()),
  default: ({ title, subtitle, summary, children, loading, toolbar }: { title: string; subtitle?: ReactNode; summary?: ReactNode; children?: ReactNode; loading?: boolean; toolbar?: ReactNode }) => (
    <div><h1>{title}</h1><p>{subtitle}</p><output data-testid="loading">{loading ? "加载中" : "就绪"}</output>{toolbar}{summary}{children}</div>
  ),
}));
vi.mock("@/pages/finance/payout-recon/HelpButton", () => ({ default: () => null }));
// 筛选条只留一个「换到店铺 9002」按钮（测切换筛选）和本页自己的 extra（搜索框、导出按钮）
vi.mock("./SemFilterBar", () => ({
  default: ({ onChange, extra }: { onChange: (patch: { storeIds: string[] }) => void; extra?: ReactNode }) => (
    <div><button type="button" onClick={() => onChange({ storeIds: ["9002"] })}>换店铺</button>{extra}</div>
  ),
}));
vi.mock("@/pages/finance/payout-recon/BoardTable", () => ({
  default: ({ rows, columns, emptyTitle, totals, serverPage }: { rows: Record<string, unknown>[]; columns: { key?: string; render?: (dom: unknown, row: unknown) => ReactNode }[]; emptyTitle: string; totals?: Record<string, ReactNode>; serverPage?: { total: number } }) => (
    <div>
      {rows.length === 0 ? <p>{emptyTitle}</p> : rows.map((row, index) => (
        <div key={index} data-testid="row">{columns.map((column) => <span key={column.key}>{column.render?.(null, row)}</span>)}</div>
      ))}
      {totals && <div data-testid="totals">{Object.values(totals)}</div>}
      {serverPage && <output data-testid="page-total">{serverPage.total}</output>}
    </div>
  ),
}));

const FRESH = { latest_report_date: "2026-11-29", latest_invoice_date: "2026-11-30", last_synced_at: "2026-12-01T09:38:00Z" };
const metrics = { impressions: 100, clicks: 5, ctr: "0.0500", ad_spend: "10.00", sales: "40.00", roas: "4.0000" };
const billingRow = { period: "2026-11-30", store_id: "9001", store_name: "SYN01", bill_charge: "-10.00", bill_refund: "1.00", bill_net: "-9.00", api_charge: "-10.00", api_refund: "0.00", charge_diff: "0.00", refund_diff: "1.00" };

const STORES = { items: [{ store_id: "9001", store_name: "SYN01" }, { store_id: "9002", store_name: "SYN02" }] };

const serve = (routes: Record<string, () => unknown>) => {
  const all: Record<string, () => unknown> = { "/api/ads/sem/stores": () => STORES, ...routes };
  vi.mocked(backendRequest).mockImplementation((async (url: string) => {
    const hit = Object.keys(all).find((path) => url.startsWith(path));
    if (!hit) throw new Error(`unexpected ${url}`);
    return { data: all[hit]() };
  }) as never);
};

const show = (node: ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
const page = (key: string, title: string) => ({ key, title } as NavigationPage);

// 用花括号：beforeEach 返回的函数会被当成清理函数调用，mockReset() 返回的正是这个模拟函数
beforeEach(() => { vi.mocked(backendRequest).mockReset(); vi.mocked(backendDownload).mockReset(); });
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
    // 标红用本页样式 ads-sem__diff（公共金额样式会盖掉 Typography 的红色，5174 预览发现）
    expect(document.querySelectorAll(".ads-sem__diff")).toHaveLength(2);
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
      if (url.startsWith("/api/ads/sem/stores")) return { data: STORES };
      throw new BackendRequestError(403, "FORBIDDEN");
    }) as never);
    show(<SemBillingPage page={page("ads_sem_billing", "SEM 账单")} />);
    expect(await screen.findByText(/只开放给超级管理员/)).toBeTruthy();
    expect(screen.queryByTestId("row")).toBeNull();
  });
});

const itemRow = (patch: Record<string, unknown> = {}) => ({
  period: "2026-11-30", store_id: "9001", store_name: "SYN01", campaign_id: "77", campaign_name: "活动一",
  item_id: "900001", matched: true, msku: "SYN-1-U", local_sku: "SYN-1", product_name: "测试品", owner: "负责人甲", metrics, ...patch,
});
const campaignList = (rows: unknown[], total = rows.length) => ({
  granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", page: 1, page_size: 50, total, totals: metrics, rows, fx_missing_months: [],
});

describe("SemCampaignsPage", () => {
  it("shows one item per row in the Listing layout, with paging and a page-wide total", async () => {
    serve({
      "/api/ads/sem/campaigns": () => campaignList([itemRow(), itemRow({ campaign_id: "78", campaign_name: "活动二", item_id: "900002", matched: false, msku: "RAW-2", local_sku: null, product_name: null, owner: null })]),
      "/api/ads/sem/freshness": () => ({ latest_report_date: null, latest_invoice_date: null, last_synced_at: null }),
    });
    show(<SemCampaignsPage page={page("ads_sem_campaigns", "SEM 广告活动")} />);
    expect(await screen.findAllByTestId("row")).toHaveLength(2);
    expect(screen.getByText("活动一")).toBeTruthy();
    // 商品ID/品名、SKU/MSKU、店铺/负责人：两行一格
    expect(screen.getByText("测试品")).toBeTruthy();
    expect(screen.getByText("SYN-1")).toBeTruthy();
    expect(screen.getByText("SYN-1-U")).toBeTruthy();
    expect(screen.getByText("负责人甲")).toBeTruthy();
    // Listing 对不上：MSKU 用报表的，品名、负责人写「未匹配」
    expect(screen.getByText("RAW-2")).toBeTruthy();
    expect(screen.getAllByText("未匹配")).toHaveLength(2);
    expect(screen.queryByText(/个商品/)).toBeNull();
    expect(screen.getAllByText("5.00%").length).toBeGreaterThan(0);
    const url = vi.mocked(backendRequest).mock.calls.map(([path]) => String(path)).find((path) => path.startsWith("/api/ads/sem/campaigns")) ?? "";
    expect(url).toContain("page=1");
    expect(url).toContain("page_size=50");
    await waitFor(() => expect(screen.getByText(/任务中心/)).toBeTruthy());
  });

  it("shows 导出 only with the page's export permission and exports without paging", async () => {
    serve({
      "/api/ads/sem/campaigns": () => campaignList([itemRow()]),
      "/api/ads/sem/freshness": () => FRESH,
    });
    const { unmount } = show(<SemCampaignsPage page={page("ads_sem_campaigns", "SEM 广告活动")} permissions={["action:ads:sem-billing:export"]} />);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /导出/ })).toBeNull();
    unmount();

    vi.mocked(backendDownload).mockResolvedValue(undefined);
    show(<SemCampaignsPage page={page("ads_sem_campaigns", "SEM 广告活动")} permissions={["action:ads:sem-campaigns:export"]} />);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    await waitFor(() => expect(backendDownload).toHaveBeenCalledTimes(1));
    const [path] = vi.mocked(backendDownload).mock.calls[0];
    expect(String(path)).toContain("/api/ads/sem/campaigns/export?");
    expect(String(path)).not.toContain("page=");
  });

  it("warns instead of exporting more than 50,000 rows", async () => {
    serve({
      "/api/ads/sem/campaigns": () => campaignList([itemRow()], 50_001),
      "/api/ads/sem/freshness": () => FRESH,
    });
    show(<SemCampaignsPage page={page("ads_sem_campaigns", "SEM 广告活动")} permissions={["*"]} />);
    // 等数据回来（总数 50,001 到了）再点；数据没回来时按钮不知道总数，交给后端判
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    // 提示用 antd message（jsdom 里不一定渲染出来），这里只核对：没有发导出请求
    await new Promise((resolve) => { setTimeout(resolve, 50); });
    expect(backendDownload).not.toHaveBeenCalled();
  });
});

describe("SemBillingPage export", () => {
  it("exports the billing rows with its own permission", async () => {
    serve({
      "/api/ads/sem/billing": () => ({ granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", rows: [billingRow], totals: { ...billingRow }, fx_missing_months: [] }),
      "/api/ads/sem/freshness": () => FRESH,
    });
    vi.mocked(backendDownload).mockResolvedValue(undefined);
    show(<SemBillingPage page={page("ads_sem_billing", "SEM 账单")} permissions={["action:ads:sem-billing:export"]} />);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    await waitFor(() => expect(backendDownload).toHaveBeenCalledTimes(1));
    expect(String(vi.mocked(backendDownload).mock.calls[0][0])).toContain("/api/ads/sem/billing/export?");
  });
});

/** 第二次请求先挂起，手动放行：模拟换筛选后接口晚返回 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

describe("switching filters while the next response is still loading", () => {
  it("SEM 账单: clears the previous store's amounts and shows loading until the new data arrives", async () => {
    const later = deferred<{ data: unknown }>();
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.startsWith("/api/ads/sem/freshness")) return { data: FRESH };
      if (url.startsWith("/api/ads/sem/stores")) return { data: STORES };
      if (url.includes("store_id=9002")) return later.promise;
      return { data: { granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", rows: [billingRow], totals: { ...billingRow }, fx_missing_months: [] } };
    }) as never);
    show(<SemBillingPage page={page("ads_sem_billing", "SEM 账单")} />);
    expect(await screen.findByText("SYN01")).toBeTruthy();

    fireEvent.click(screen.getByText("换店铺"));
    await waitFor(() => expect(screen.getByTestId("loading").textContent).toBe("加载中"));
    expect(screen.queryByText("SYN01")).toBeNull();
    expect(screen.queryAllByTestId("row")).toHaveLength(0);
    expect(screen.queryByTestId("totals")).toBeNull();
    expect(screen.getByText("正在加载")).toBeTruthy();

    later.resolve({ data: { granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", rows: [{ ...billingRow, store_id: "9002", store_name: "SYN02" }], totals: { ...billingRow, store_id: "9002", store_name: "SYN02" }, fx_missing_months: [] } });
    expect(await screen.findByText("SYN02")).toBeTruthy();
    expect(screen.getByTestId("loading").textContent).toBe("就绪");
  });

  it("SEM 广告活动: clears the previous campaigns and shows loading until the new data arrives", async () => {
    const later = deferred<{ data: unknown }>();
    const list = (storeId: string, storeName: string, campaign: string) => ({
      granularity: "day", currency: "USD", start: "2026-12-01", end: "2026-12-02", page: 1, page_size: 50, total: 1, totals: metrics,
      rows: [itemRow({ store_id: storeId, store_name: storeName, campaign_name: campaign })],
      fx_missing_months: [],
    });
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.startsWith("/api/ads/sem/freshness")) return { data: FRESH };
      if (url.startsWith("/api/ads/sem/stores")) return { data: STORES };
      if (url.includes("store_id=9002")) return later.promise;
      return { data: list("9001", "SYN01", "活动一") };
    }) as never);
    show(<SemCampaignsPage page={page("ads_sem_campaigns", "SEM 广告活动")} />);
    expect(await screen.findByText("活动一")).toBeTruthy();

    fireEvent.click(screen.getByText("换店铺"));
    await waitFor(() => expect(screen.getByTestId("loading").textContent).toBe("加载中"));
    expect(screen.queryByText("活动一")).toBeNull();
    expect(screen.queryByTestId("totals")).toBeNull();
    expect(screen.getByText("正在加载")).toBeTruthy();

    // 新数据回来前分页条保留上一次的总条数，不闪成 0
    expect(screen.getByTestId("page-total").textContent).toBe("1");
    later.resolve({ data: list("9002", "SYN02", "活动二") });
    expect(await screen.findByText("活动二")).toBeTruthy();
    expect(screen.getByTestId("loading").textContent).toBe("就绪");
  });
});
