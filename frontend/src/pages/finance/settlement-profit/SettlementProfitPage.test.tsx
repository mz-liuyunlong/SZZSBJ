// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import type { NavigationPage } from "@/config/navigation";
import SettlementProfitPage from "./SettlementProfitPage";
import { isGap, previousMonth, reconcileText, type ApiProfitRow } from "./settlementProfitApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));
vi.mock("@/pages/auth/authApi", () => ({ fetchCurrentUser: vi.fn() }));
vi.mock("@/components/page/PageShell", () => ({ default: ({ children, headerActions }: { children: ReactNode; headerActions?: ReactNode }) => <div>{headerActions}{children}</div> }));
vi.mock("@/pages/finance/FinanceBoardFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/pages/finance/FinanceBoardFrame")>()),
  default: ({ toolbar, summary, children }: { toolbar?: ReactNode; summary?: ReactNode; children?: ReactNode }) => <div>{toolbar}{summary}{children}</div>,
}));
vi.mock("@/pages/finance/payout-recon/BoardTable", () => ({
  default: ({ rows, columns, emptyTitle }: { rows: Record<string, unknown>[]; columns: { key?: string; render?: (dom: unknown, row: unknown) => ReactNode }[]; emptyTitle: string }) => (
    <div>{rows.length === 0 ? <p>{emptyTitle}</p> : rows.map((row, i) => <div key={i} data-testid="row">{columns.map((c) => <span key={c.key}>{c.render?.(null, row)}</span>)}</div>)}</div>
  ),
}));

const PAGE = { key: "finance_settlement_profit", title: "结算利润" } as NavigationPage;
const zero = "0.0000";
const row = (patch: Partial<ApiProfitRow> = {}): ApiProfitRow => ({
  store_id: "1", store_name: "合成店", item_id: "111", msku: null, sku: "SKU-1", owner_id: null, bill_month: "2026-10-01", period_start: null, period_end: null,
  quantity: "2.0000", sales_usd: "30.0000", refund_usd: zero, promotion_usd: zero, commission_usd: "-4.5000", return_fee_usd: zero, tax_withheld_usd: zero,
  wfs_fulfillment_fee_usd: zero, mcf_fee_usd: zero, storage_fee_usd: zero, transfer_fee_usd: "-2.0000", review_accelerator_usd: zero, other_wfs_service_usd: zero,
  disposal_loss_usd: zero, packing_fee_usd: null, ad_sp_usd: zero, ad_sb_usd: zero, ad_sv_usd: zero, sem_usd: zero, purchase_cny: null, head_cny: null, last_leg_cny: null,
  cost_total_cny: "21.0000", cost_total_usd: "3.0000", cost_incomplete_lines: 1, settlement_profit_usd: "20.5000", settlement_profit_cny: null, company_cost_cny: null,
  net_profit_cny: null, profit_margin: "0.6833", fx_status: "mixed", fx_rate: null, data_gaps: ["ad_sp", "ad_sv", "packing_fee", "pending_layer2"], flags: ["cost_incomplete"],
  calc_version: 1, updated_at: "2026-12-14T00:00:00Z", ...patch,
});

const show = () => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <SettlementProfitPage page={PAGE} />
  </QueryClientProvider>,
);

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
    })),
  });
});
beforeEach(() => {
  vi.mocked(backendRequest).mockReset();
  vi.mocked(fetchCurrentUser).mockReset();
});
afterEach(cleanup);

const answer = (url: string) => {
  // SP-2 审核区（本页用例不关心，给空）
  if (url.includes("/store-items")) return { data: { items: [], total: 0 } };
  if (url.includes("/adjustments")) return { data: { items: [] } };
  if (url.includes("/company-cost")) return { data: { bill_month: "2026-10-01", calculated: false, status: null, total_cny: null, g_cny: null, f_cny: null, fixed_cny: null, owner_count: 0, remainder_cny: null, groups: [], provisional_reasons: [], gaps: [], journal_not_final: 0, journal_cny_missing: 0, calculated_at: null } };
  if (url.includes("/stores")) {
    // 店铺维表里的全部店铺：「新店」这个月一行结果都没有、也没有账单期，照样能选
    return { data: { items: [{ store_id: "1", store_name: "合成店", has_periods: true }, { store_id: "2", store_name: "新店", has_periods: false }] } };
  }
  if (url.includes("/summary")) {
    return { data: { items: [row(), row({ item_id: null, msku: "SYN-X", flags: ["unmatched_item"], cost_incomplete_lines: 0 })], total: 2, page: 1, page_size: 100, store_columns: [{ store_id: "1", kind: "discount_back", period_key: "2026-10-21", amount_usd: "1.5000", assign_status: "not_applicable", notes: [] }], totals: { settlement_profit_usd: "20.5000" }, months: ["2026-10-01"] } };
  }
  return { data: { items: [{ store_id: "1", store_name: "合成店", period_key: "2026-10-21", bill_month: "2026-10-01", bill_total_usd: "10.0000", order_lines_usd: "10.0000", item_allocated_usd: zero, store_items_usd: zero, store_columns_usd: zero, pending_usd: "-5.0000", diff_usd: zero, wfs_detail_vs_bill_usd: zero, inbound_vs_bill_usd: zero, ad_vs_bill_usd: zero, company_income_usd: zero, status: "unassigned_pending", walmart_payable_usd: null, detail: {} }] } };
};

describe("结算利润只读页", () => {
  it("待数据的格子显示「待数据」，不是 0", () => {
    expect(isGap(row(), "ad_sp_usd")).toBe(true);
    expect(isGap(row(), "sem_usd")).toBe(false);
    expect(previousMonth(new Date(2026, 0, 15))).toBe("2025-12-01");
  });

  it("列出商品行、未匹配 ItemID、货本不全、店铺合计单列和对平状态；没有重算权限不出按钮", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue(undefined);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => answer(url)) as never);
    show();
    expect(await screen.findByText(/未匹配 ItemID · SYN-X/)).toBeTruthy();
    expect(screen.getAllByText("待数据").length).toBeGreaterThan(0);
    expect(screen.getAllByText("货本不全").length).toBeGreaterThan(0);
    expect(screen.getByText("WFS 费用返还")).toBeTruthy();
    expect(screen.getByText("待指定未清")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /重\s*算/ })).toBeNull();
  });

  it("非美元账单行：对平显示「有非美元账单行，不能对平」", () => {
    expect(reconcileText({ status: "reconcile_failed", detail: { non_usd_rows: 2 } })).toBe("有非美元账单行，不能对平");
    expect(reconcileText({ status: "ok", detail: {} })).toBe("平");
  });

  it("当前页没有商品行、对平里有非美元行：顶部红条照样出现", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue(undefined);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.includes("/summary")) return { data: { items: [], total: 0, page: 1, page_size: 100, store_columns: [], totals: {}, months: [] } };
      if (url.includes("/reconcile")) {
        const base = answer(url) as { data: { items: Record<string, unknown>[] } };
        return { data: { items: [{ ...base.data.items[0], status: "reconcile_failed", detail: { non_usd_rows: 1, blocked: "non_usd_bill_rows" } }] } };
      }
      return answer(url);
    }) as never);
    show();
    expect(await screen.findByText(/这个月账单里有非美元的行/)).toBeTruthy();
    expect(screen.getByText("有非美元账单行，不能对平")).toBeTruthy();
  });

  it("右上角「？帮助」打开说明，写了为什么现在结不了账", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue(undefined);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => answer(url)) as never);
    show();
    fireEvent.click(await screen.findByRole("button", { name: /帮助/ }));
    expect(await screen.findByText("为什么现在一个月都结不了")).toBeTruthy();
    expect(screen.getByText(/去订单审核把成本补上/)).toBeTruthy();
    expect(screen.getByText("审核与待指定")).toBeTruthy();
    expect(screen.getByText(/要先补账单类型对照表/)).toBeTruthy();
  });

  it("重算的店铺选项来自店铺接口：本月没算过的店也能选，没有账单期提示不用算", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: ["action:finance:settlement-profit:recalc"] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) => (init?.method === "POST" ? { data: { status: "no_period", items_written: 0, elapsed_ms: 10, warnings: [], replayed: false } } : answer(url))) as never);
    show();
    fireEvent.click(await screen.findByRole("button", { name: /^重\s*算$/ })); // SP-3a 起另有「重算公司级费用」按钮，只匹配「重算」
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "重算的店铺" }));
    fireEvent.click((await screen.findAllByText("新店（这个月没有账单期）")).at(-1)!);
    fireEvent.click(screen.getByRole("button", { name: "开始重算" }));
    await waitFor(() => expect(screen.getByText("这个月这家店没有账单期，不用算")).toBeTruthy());
    expect(vi.mocked(backendRequest).mock.calls.some(([url]) => String(url).startsWith("/api/finance/settlement-profit/stores?bill_month="))).toBe(true);
    const post = vi.mocked(backendRequest).mock.calls.find(([, init]) => (init as { method?: string } | undefined)?.method === "POST");
    expect(JSON.parse((post?.[1] as { body: string }).body)).toEqual({ store_id: "2", bill_month: previousMonth() });
  });

  it("有重算权限：选店后发一次 POST，带 Idempotency-Key", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: ["action:finance:settlement-profit:recalc"] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) => (init?.method === "POST" ? { data: { status: "calculated", items_written: 2, elapsed_ms: 800, warnings: [] } } : answer(url))) as never);
    show();
    fireEvent.click(await screen.findByRole("button", { name: /^重\s*算$/ })); // SP-3a 起另有「重算公司级费用」按钮，只匹配「重算」
    expect(await screen.findByText(/一次算一家店的一个月/)).toBeTruthy();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "重算的店铺" }));
    // 选项来自店铺接口（异步）：等下拉里的「合成店」出来再点，别点到表格里同名的文字
    const option = await waitFor(() => {
      const found = document.querySelector<HTMLElement>('.ant-select-item-option[title="合成店"]');
      expect(found).toBeTruthy();
      return found!;
    });
    fireEvent.click(option);
    fireEvent.click(screen.getByRole("button", { name: "开始重算" }));
    await waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([, init]) => (init as { method?: string } | undefined)?.method === "POST")).toBe(true));
    const post = vi.mocked(backendRequest).mock.calls.find(([, init]) => (init as { method?: string } | undefined)?.method === "POST");
    expect(post?.[0]).toBe("/api/finance/settlement-profit/recalc");
    const init = post?.[1] as { body: string; headers: Record<string, string> };
    expect(JSON.parse(init.body)).toEqual({ store_id: "1", bill_month: previousMonth() });
    expect(init.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("SP-3a：公司级费用和纯利有数就显示金额，这一行还没补上显示「暂算中」，顶部写暂算原因", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: ["page:finance:settlement-profit:view"] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.includes("/company-cost")) return { data: { bill_month: "2026-10-01", calculated: true, status: "provisional", total_cny: "310.0000", g_cny: "260.0000", f_cny: "50.0000", fixed_cny: "100.0000", owner_count: 3, remainder_cny: "10.0000", groups: [], provisional_reasons: ["journal_not_final"], gaps: [], journal_not_final: 4, journal_cny_missing: 0, calculated_at: "2026-12-18T00:00:00Z" } };
      if (url.includes("/summary")) return { data: { items: [row({ company_cost_cny: "79.2800", net_profit_cny: "420.7200", data_gaps: [] }), row({ item_id: "222", data_gaps: ["pending_layer2"] })], total: 2, page: 1, page_size: 100, store_columns: [], totals: {}, months: ["2026-10-01"] } };
      return answer(url);
    }) as never);
    show();
    expect(await screen.findByText(/本月公司级费用/)).toBeTruthy();
    expect(screen.getByText(/日记账还有流水没二审（4 条）/)).toBeTruthy();
    expect(screen.getAllByText("暂算中").length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText("重算公司级费用")).toBeNull(); // 没有重算权限不出按钮
  });

  it("SP-3a：有重算权限点「重算公司级费用」，发一次 POST 带 Idempotency-Key", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: ["page:finance:settlement-profit:view", "action:finance:settlement-profit:recalc"] } as never);
    const posts: { url: string; init?: { method?: string; headers?: Record<string, string>; body?: string } }[] = [];
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string; headers?: Record<string, string>; body?: string }) => {
      if (init?.method === "POST") { posts.push({ url, init }); return { data: { status: "calculated", rows_written: 5, rows_unchanged: 0, stores_skipped: [], elapsed_ms: 10, replayed: false } }; }
      return answer(url);
    }) as never);
    show();
    fireEvent.click(await screen.findByText("重算公司级费用"));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toContain("/company-cost/recalc");
    expect(posts[0].init?.headers?.["Idempotency-Key"]).toBeTruthy();
    expect(JSON.parse(posts[0].init?.body ?? "{}")).toEqual({ bill_month: previousMonth() });
  });
});
