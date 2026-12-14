// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { backendDownload, backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import ReviewAcceleratorPage from "./ReviewAcceleratorPage";
import { raQuery } from "./reviewAcceleratorApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn(), backendDownload: vi.fn() }));
vi.mock("@/components/page/PageShell", () => ({ default: ({ children, headerActions }: { children: ReactNode; headerActions?: ReactNode }) => <div>{headerActions}{children}</div> }));
vi.mock("@/pages/finance/payout-recon/HelpButton", () => ({ default: () => <button type="button">帮助</button> }));
vi.mock("@/pages/finance/payout-recon/BoardTable", () => ({
  default: ({ rows, columns, emptyTitle, serverPage }: { rows: Record<string, unknown>[]; columns: { key?: string; render?: (dom: unknown, row: unknown) => ReactNode }[]; emptyTitle: string; serverPage?: { total: number } }) => (
    <div>
      {rows.length === 0 ? <p>{emptyTitle}</p> : rows.map((row, index) => (
        <div key={index} data-testid="row">{columns.map((column) => <span key={column.key}>{column.render?.(null, row)}</span>)}</div>
      ))}
      {serverPage && <output data-testid="page-total">{serverPage.total}</output>}
    </div>
  ),
}));

const row = (patch: Record<string, unknown> = {}) => ({
  snapshot_date: "2026-11-23", store_id: "9001", store_name: "SYN01", item_id: "900001", matched: true,
  msku: "SYN-1-U", local_sku: "SYN-1", product_name: "测试品", owner: "负责人甲", status: "ENROLLED",
  enrolled_at: null, reviews_collected: 3, price_usd: "19.99", ...patch,
});
const SUMMARY = { latest_snapshot_date: "2026-11-23", enrolled_items: 12, week_new_reviews: 7, month: "2026-11", month_new_reviews: 20, month_fee_usd: "30.00" };
const OPTIONS = { stores: [{ store_id: "9001", store_name: "SYN01" }], statuses: ["ENROLLED", "COMPLETED"] };

const serve = (items: unknown) => {
  vi.mocked(backendRequest).mockImplementation((async (url: string) => {
    if (url.startsWith("/api/sales/review-accelerator/items")) return { data: items };
    if (url.startsWith("/api/sales/review-accelerator/summary")) return { data: SUMMARY };
    if (url.startsWith("/api/sales/review-accelerator/options")) return { data: OPTIONS };
    throw new Error(`unexpected ${url}`);
  }) as never);
};
const show = (permissions?: string[]) => render(
  <QueryClientProvider client={new QueryClient()}>
    <ReviewAcceleratorPage page={{ key: "sales_review_accelerator", title: "评价加速器" } as NavigationPage} permissions={permissions} />
  </QueryClientProvider>,
);

beforeEach(() => { vi.mocked(backendRequest).mockReset(); vi.mocked(backendDownload).mockReset(); });
afterEach(cleanup);

describe("ReviewAcceleratorPage", () => {
  it("shows the Listing-style columns, unmatched items, summary cards and help", async () => {
    serve({ page: 1, page_size: 50, total: 2, rows: [row(), row({ item_id: "900002", matched: false, msku: "RAW-2", local_sku: null, product_name: null, owner: null, status: "COMPLETED" })] });
    show();
    expect(await screen.findAllByTestId("row")).toHaveLength(2);
    expect(screen.getByText("测试品")).toBeTruthy();
    expect(screen.getByText("SYN-1-U")).toBeTruthy();
    expect(screen.getByText("负责人甲")).toBeTruthy();
    expect(screen.getByText("RAW-2")).toBeTruthy();
    expect(screen.getAllByText("未匹配")).toHaveLength(2);
    expect(screen.getByText("报名中")).toBeTruthy();
    expect(screen.getByText("已完成")).toBeTruthy();
    expect(await screen.findByText("12")).toBeTruthy();
    expect(screen.getByText("本月评价加速器费用")).toBeTruthy();
    expect(screen.getByRole("button", { name: "帮助" })).toBeTruthy();
  });

  it("shows an empty-state hint before any snapshot exists", async () => {
    serve({ page: 1, page_size: 50, total: 0, rows: [] });
    show();
    expect(await screen.findByText("没有评价加速器数据")).toBeTruthy();
  });

  it("shows 导出 only with the export permission and exports without paging", async () => {
    serve({ page: 1, page_size: 50, total: 1, rows: [row()] });
    const { unmount } = show(["page:sales:review-accelerator:view"]);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /导出/ })).toBeNull();
    unmount();
    vi.mocked(backendDownload).mockResolvedValue(undefined);
    show(["action:sales:review-accelerator:export"]);
    expect(await screen.findAllByTestId("row")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    await waitFor(() => expect(backendDownload).toHaveBeenCalledTimes(1));
    const [path] = vi.mocked(backendDownload).mock.calls[0];
    expect(String(path)).toContain("/api/sales/review-accelerator/items/export?");
    expect(String(path)).not.toContain("page=");
  });
});

describe("ReviewAcceleratorPage summary failure", () => {
  it("warns when the summary fails instead of silently showing dashes", async () => {
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.startsWith("/api/sales/review-accelerator/items")) return { data: { page: 1, page_size: 50, total: 1, rows: [row()] } };
      if (url.startsWith("/api/sales/review-accelerator/options")) return { data: OPTIONS };
      throw new Error("boom");
    }) as never);
    show();
    expect(await screen.findByText(/统计加载失败/)).toBeTruthy();
  });
});

describe("raQuery", () => {
  it("repeats store_id, drops empty searches and paging when asked", () => {
    const params = new URLSearchParams(raQuery({ start: "2026-11-01", end: "2026-11-30", storeIds: ["1", "2"], owner: " ", skuOrItem: " A ", page: 2, pageSize: 50 }).slice(1));
    expect(params.getAll("store_id")).toEqual(["1", "2"]);
    expect(params.has("owner")).toBe(false);
    expect(params.get("sku_or_item")).toBe("A");
    expect(params.get("page")).toBe("2");
    const unpaged = new URLSearchParams(raQuery({ start: "2026-11-01", end: "2026-11-30", storeIds: [], page: 2, pageSize: 50 }, false).slice(1));
    expect(unpaged.has("page")).toBe(false);
  });
});
