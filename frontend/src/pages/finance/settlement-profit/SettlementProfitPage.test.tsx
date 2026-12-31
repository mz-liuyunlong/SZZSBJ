// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import type { NavigationPage } from "@/config/navigation";
import SettlementProfitPage from "./SettlementProfitPage";
import { readSummary } from "./settlementProfitApi";
import { SP_ROOT_KEY, hasAdGaps, isGap, previousMonth, reconcileText, type ApiProfitRow, type ApiReconcileRow } from "./settlementProfitApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));
vi.mock("@/pages/auth/authApi", () => ({ fetchCurrentUser: vi.fn() }));
vi.mock("@/components/page/PageShell", () => ({ default: ({ children, headerActions }: { children: ReactNode; headerActions?: ReactNode }) => <div>{headerActions}{children}</div> }));
vi.mock("@/pages/finance/FinanceBoardFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/pages/finance/FinanceBoardFrame")>()),
  default: ({ toolbar, summary, children }: { toolbar?: ReactNode; summary?: ReactNode; children?: ReactNode }) => <div>{toolbar}{summary}{children}</div>,
}));
vi.mock("@/pages/finance/payout-recon/BoardTable", () => ({
  default: ({ rows, columns, emptyTitle }: { rows: Record<string, unknown>[]; columns: { key?: string; render?: (dom: unknown, row: unknown) => ReactNode }[]; emptyTitle: string }) => (
    <div>{rows.length === 0 ? <p>{emptyTitle}</p> : rows.map((row, i) => <div key={i} data-testid="row">{columns.map((c) => <span key={c.key} data-testid={c.key}>{c.render?.(null, row)}</span>)}</div>)}</div>
  ),
}));

const VIEW = "page:finance:settlement-profit:view";
const PAGE = { key: "finance_settlement_profit", title: "结算利润" } as NavigationPage;
const zero = "0.0000";
const row = (patch: Partial<ApiProfitRow> = {}): ApiProfitRow => ({
  store_id: "1", store_name: "合成店", item_id: "111", msku: null, sku: "SKU-1", owner_id: null, bill_month: "2026-10-01", period_start: null, period_end: null,
  quantity: "2.0000", sales_usd: "30.0000", refund_usd: zero, promotion_usd: zero, commission_usd: "-4.5000", return_fee_usd: zero, tax_withheld_usd: zero,
  wfs_fulfillment_fee_usd: zero, mcf_fee_usd: zero, storage_fee_usd: zero, transfer_fee_usd: "-2.0000", review_accelerator_usd: zero, other_wfs_service_usd: zero,
  disposal_loss_usd: zero, packing_fee_usd: null, ad_sp_usd: zero, ad_sb_usd: zero, ad_sv_usd: zero, sem_usd: zero, purchase_cny: null, head_cny: null, last_leg_cny: null,
  cost_total_cny: "21.0000", cost_total_usd: "3.0000", cost_incomplete_lines: 1, settlement_profit_usd: "20.5000", settlement_profit_cny: null, company_cost_cny: null,
  net_profit_cny: null, profit_margin: "0.6833", fx_status: "mixed", fx_rate: null, data_gaps: ["ad_sp", "ad_sv", "packing_fee", "pending_layer2"], flags: ["cost_incomplete"],
  display: { components: {}, values: { offsite: "0", sales_usd: "30", commission_usd: "-4.5", transfer_fee_usd: "-2", sem_usd: "0" },
    cost_difference: false, ad_count: 1, split: false, fields: [], version: null },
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
  if (url.endsWith("/table-views")) return { data: { applied: null, templates: [] } };
  // SP-2 审核区（本页用例不关心，给空）
  if (url.includes("/store-items")) return { data: { items: [], total: 0 } };
  if (url.includes("/adjustments")) return { data: { items: [] } };
  if (url.includes("/stores")) {
    // 店铺维表里的全部店铺：「新店」这个月一行结果都没有、也没有账单期，照样能选
    return { data: { items: [{ store_id: "1", store_name: "CN2501-合成店", has_periods: true, periods: [{ value: "a/b", label: "第一期", period_key: "k1" }, { value: "b/c", label: "第二期", period_key: "k2" }] }, { store_id: "2", store_name: "新店", has_periods: false }] } };
  }
  if (url.includes("/summary")) {
    return { data: { items: [row(), row({ item_id: null, msku: "SYN-X", flags: ["unmatched_item"], cost_incomplete_lines: 0 })], total: 2, page: 1, page_size: 100, store_columns: [{ store_id: "1", kind: "discount_back", period_key: "2026-10-21", amount_usd: "1.5000", assign_status: "not_applicable", notes: [] }], totals: { settlement_profit_usd: "20.5000" }, months: ["2026-10-01"] } };
  }
  return { data: { items: [{ store_id: "1", store_name: "合成店", period_key: "2026-10-21", bill_month: "2026-10-01", bill_total_usd: "10.0000", order_lines_usd: "10.0000", item_allocated_usd: zero, store_items_usd: zero, store_columns_usd: zero, pending_usd: "-5.0000", diff_usd: zero, wfs_detail_vs_bill_usd: zero, inbound_vs_bill_usd: zero, ad_vs_bill_usd: zero, company_income_usd: zero, status: "unassigned_pending", walmart_payable_usd: null, detail: {} }] } };
};

describe("结算利润只读页", () => {
  it("明细还在读取时先展示原结算利润，不显示旧快照的利润率", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    let finish!: () => void;
    const details = new Promise<void>(resolve => { finish = resolve; });
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.includes("platform_view=true")) await details;
      return answer(url);
    }) as never);
    show();
    expect(await screen.findByText(/已显示第 1 页入账数据/)).toBeTruthy();
    expect(screen.getAllByTestId("profit_usd")[0].textContent).toContain("20.50");
    expect(screen.getAllByTestId("margin")[0].textContent).toBe("…");
    finish();
    await waitFor(() => expect(screen.queryByText(/已显示第/)).toBeNull());
    expect(screen.getAllByTestId("margin")[0].textContent).not.toBe("…");
  });

  it("明细失败保留入账金额，重试后补齐明细", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    let attempts = 0;
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.includes("platform_view=true") && ++attempts === 1) throw new Error("offline");
      return answer(url);
    }) as never);
    show();
    const retry = await screen.findByText("重试明细");
    expect(screen.getAllByTestId("profit_usd")[0].textContent).toContain("20.50");
    expect(screen.getAllByTestId("margin")[0].textContent).toBe("…");
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getAllByTestId("margin")[0].textContent).not.toBe("…"));
    expect(attempts).toBe(2);
  });

  it("快照成功后明细拒绝访问，立即隐藏入账金额", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    let deny!: () => void;
    const wait = new Promise<void>(resolve => { deny = resolve; });
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.includes("platform_view=true")) { await wait; throw new BackendRequestError(403, "FORBIDDEN"); }
      return answer(url);
    }) as never);
    show();
    await screen.findByText(/已显示第 1 页入账数据/);
    deny();
    await screen.findByText(/无法查看结算利润/);
    expect(screen.queryAllByTestId("profit_usd")).toHaveLength(0);
  });

  it("切换店铺取消旧明细，迟到的旧结果不覆盖新店铺", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    let finish!: () => void;
    let oldSignal: AbortSignal | undefined;
    const pending = new Promise<void>(resolve => { finish = resolve; });
    vi.mocked(backendRequest).mockImplementation((async (url: string, options: { signal: AbortSignal }) => {
      if (url.includes("/summary") && url.includes("store_id=1")) {
        return { data: { ...answer(url).data, items: [row({ settlement_profit_usd: "42", cost_incomplete_lines: 0 })], total: 1 } };
      }
      if (url.includes("platform_view=true")) { oldSignal = options.signal; await pending; }
      return answer(url);
    }) as never);
    show();
    await screen.findByText(/已显示第 1 页入账数据/);
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "店铺" }));
    fireEvent.click((await screen.findAllByText("CN2501-合成店")).at(-1)!);
    await waitFor(() => expect(oldSignal?.aborted).toBe(true));
    finish();
    await waitFor(() => expect(screen.getAllByTestId("profit_usd").map(c => c.textContent)).toEqual(["$42.00"]));
  });

  it("全局排序只请求当前页，不预取 10001 行", async () => {
    vi.mocked(backendRequest).mockResolvedValueOnce({ data: { items: [row()], total: 10001, page: 101 } } as never);
    const result = await readSummary({ bill_month: previousMonth(), page: 101, page_size: 100, currency: "CNY",
      platform_view: true, sort_key: "profit_usd", sort_order: "descend" }, new AbortController().signal);
    expect(result.items).toHaveLength(1);
    expect(backendRequest).toHaveBeenCalledTimes(1);
    expect(String(vi.mocked(backendRequest).mock.calls[0][0])).toContain("page=101&page_size=100&currency=CNY&platform_view=true&sort_key=profit_usd&sort_order=descend");
  });
  it("拒绝混入其他版本的明细", async () => {
    vi.mocked(backendRequest).mockResolvedValueOnce({ data: { items: [row()], total: 1, page: 1 } } as never);
    await expect(readSummary({ bill_month: previousMonth(), page: 1, page_size: 100, currency: "USD", detail: "a".repeat(64) }, new AbortController().signal)).rejects.toThrow();
  });
  it("待核实的格子显示「待核实」，不是 0", () => {
    expect(isGap(row(), "ad_sp_usd")).toBe(true);
    expect(isGap(row(), "sem_usd")).toBe(false);
    expect(isGap(row({ data_gaps: ["sample_fee_pending"] }), "sample_fee_usd")).toBe(true);
    expect(isGap(row({ data_gaps: [] }), "sample_fee_usd")).toBe(false);
    expect(isGap(row({ data_gaps: ["ad_sb_no_source"] }), "ad_sb_usd")).toBe(true);
    expect(isGap(row({ data_gaps: ["ad_coverage_incomplete"] }), "sem_usd")).toBe(false);
    expect(previousMonth(new Date(2026, 0, 15))).toBe("2025-12-01");
  });

  it("只列商品行、未匹配 ItemID、货本不全；没有重算权限不出按钮", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => answer(url)) as never);
    show();
    expect(await screen.findByText(/未匹配 ItemID · SYN-X/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "费用录入" })).toBeNull();
    expect(screen.getByRole("button", { name: "样品费记录" })).toBeTruthy();
    expect(screen.getAllByText("（部分缺数）").length).toBeGreaterThan(0);
    expect(screen.getAllByText("货本不全").length).toBeGreaterThan(0);
    expect(screen.queryByText("WFS 费用返还")).toBeNull();
    expect(screen.queryByText("待指定未清")).toBeNull();
    expect(screen.queryByRole("button", { name: /重\s*算/ })).toBeNull();
  });

  it("商品无缺数时仍检查跨页的待核扣款和仅归店广告，不把未扣的日报消耗当成缺数", () => {
    const warning = (detail: Record<string, unknown>) => hasAdGaps([], [{ detail } as ApiReconcileRow]);
    expect(warning({ sem_pending_charges: [{ usd: "1" }] })).toBe(true);
    expect(warning({ offsite_pending_debits: 1 })).toBe(true);
    expect(warning({ ad_store_only_usd: { sv: "0.55" } })).toBe(true);
    expect(warning({ ad_store_only_usd: { sv: "0.00" }, offsite_unmatched_usd: { sp: "10" } })).toBe(false);
  });

  it("SEM 已核清时无花费商品显示零，其他缺口不触发广告警告", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (!url.includes("/summary")) return answer(url);
      const items = [row({ data_gaps: ["packing_fee"] }), row({ item_id: "222", sem_usd: "12.34", display: { ...row().display!, values: { sem_usd: "12.34" } }, data_gaps: [] })];
      return { data: { ...answer(url).data, items } };
    }) as never);
    show();
    expect((await screen.findAllByTestId("sem")).map((cell) => cell.textContent)).toEqual(["$0.00", "$12.34"]);
    expect(screen.queryByText(/广告数据不全/)).toBeNull();
  });

  it("账期筛选和重置只请求商品汇总与店铺选项", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => url.includes("/summary")
      ? { data: { ...answer(url).data, periods: [{ value: "a/b", label: "第一期" }] } }
      : answer(url)) as never);
    show();
    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "账期" }));
    fireEvent.click((await screen.findAllByText("第一期")).at(-1)!);
    await waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([url]) => String(url).includes("period=a%2Fb"))).toBe(true));
    fireEvent.click(await screen.findByRole("button", { name: /重\s*置/ }));
    await waitFor(() => expect(vi.mocked(backendRequest).mock.calls.filter(([url]) => String(url).includes("/summary")).at(-1)?.[0]).not.toContain("period="));
    expect(vi.mocked(backendRequest).mock.calls.every(([url]) => String(url).endsWith("/table-views") || /\/(summary|stores)\?/.test(String(url)))).toBe(true);
  });

  it("广告缺数时保留 SB 和已确认零，SEM 等待核实", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (!url.includes("/summary")) return answer(url);
      const item = row({ display: { ...row().display!, ad_count: 2, values: { offsite: "32.45" } }, ad_sb_usd: "32.4500", data_gaps: ["sem", "ad_sv", "ad_coverage_incomplete"] });
      return { data: { ...answer(url).data, items: [item], total: 1 } };
    }) as never);
    show();
    await screen.findByTestId("offsite");
    expect(screen.getByTestId("offsite").textContent).toContain("32.45");
    expect(screen.getByTestId("sem").textContent).toBe("缺数据");
    expect(screen.getByTestId("offsite").textContent).toContain("部分缺数");
  });

  it("缺少查看权限时不请求财务数据", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [] } as never);
    show();
    expect(await screen.findByText(/无法查看结算利润/)).toBeTruthy();
    expect(backendRequest).not.toHaveBeenCalled();
  });

  it.each(["summary", "stores"])("%s 拒绝访问时隐藏其他区域的金额", async (endpoint) => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.includes("/" + endpoint)) throw new BackendRequestError(403, "FORBIDDEN");
      return answer(url);
    }) as never);
    show();
    expect(await screen.findByText(/无法查看结算利润/)).toBeTruthy();
    expect(screen.queryAllByTestId("row")).toHaveLength(0);
    expect(document.body.textContent).not.toMatch(/[$¥]|合成店|20\.50/);
  });

  it("重新打开时等待读取权限确认，避免先显示缓存的金额", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const filter = { bill_month: previousMonth() };
    client.setQueryData([...SP_ROOT_KEY, "summary", { ...filter, platform_view: true, income_view: true, split_fees: true, hide_zero: true, currency: "USD", page: 1, page_size: 100 }, undefined], answer("/summary").data);
    client.setQueryData([...SP_ROOT_KEY, "reconcile", filter], answer("/reconcile").data.items);
    let deny!: (error: BackendRequestError) => void;
    const pending = new Promise<never>((_, reject) => { deny = reject; });
    vi.mocked(backendRequest).mockImplementation((async (url: string) =>
      url.includes("/summary") ? pending : answer(url)) as never);
    render(<QueryClientProvider client={client}><SettlementProfitPage page={PAGE} /></QueryClientProvider>);
    await waitFor(() => expect(backendRequest).toHaveBeenCalledTimes(3));
    expect(screen.queryAllByTestId("row")).toHaveLength(0);
    expect(document.body.textContent).not.toContain("合成店");
    deny(new BackendRequestError(401, "UNAUTHORIZED"));
    expect(await screen.findByText(/无法查看结算利润/)).toBeTruthy();
    expect(screen.queryAllByTestId("row")).toHaveLength(0);
  });

  it("非美元账单行：对平显示「有非美元账单行，不能对平」", () => {
    expect(reconcileText({ status: "reconcile_failed", detail: { non_usd_rows: 2 } })).toBe("有非美元账单行，不能对平");
    expect(reconcileText({ status: "ok", detail: {} })).toBe("平");
  });

  it("右上角「？帮助」打开说明，介绍分期与费用", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string) => answer(url)) as never);
    show();
    const help = await screen.findByRole("link", { name: /帮助/ });
    expect(help.getAttribute("target")).toBe("_blank");
    expect(help.getAttribute("href")).toBe("/help/settlement-profit.html");
  });

  it("重算的店铺选项来自店铺接口：本月没算过的店也能选，没有账单期提示不用算", async () => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW, "action:finance:settlement-profit:recalc"] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) => (init?.method === "POST" ? { data: { status: "no_period", items_written: 0, elapsed_ms: 10, warnings: [], replayed: false } } : answer(url))) as never);
    show();
    fireEvent.click(await screen.findByRole("button", { name: /重\s*算/ }));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "重算的店铺" }));
    fireEvent.click((await screen.findAllByText("新店（这个月没有账单期）")).at(-1)!);
    expect(await screen.findByText("这个月这家店没有账单期，不用算")).toBeTruthy();
    expect((screen.getByRole("button", { name: "确认重算" }) as HTMLButtonElement).disabled).toBe(true);
    expect(vi.mocked(backendRequest).mock.calls.some(([url]) => String(url).includes("/recalc"))).toBe(false);
  });

  it.each([false, true])("重算弹窗传递店铺、月份、账期和幂等键，是否单期 %s", async (single) => {
    vi.mocked(fetchCurrentUser).mockResolvedValue({ permissions: [VIEW, "action:finance:settlement-profit:recalc"] } as never);
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) => (init?.method === "POST" ? { data: { status: "calculated", items_written: 2, elapsed_ms: 800, warnings: [] } } : answer(url))) as never);
    show();
    fireEvent.click(await screen.findByRole("button", { name: /重\s*算/ }));
    expect(await screen.findByText(/重算结算利润/)).toBeTruthy();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "重算的店铺" }));
    // 选项来自店铺接口（异步）：等下拉里的「合成店」出来再点，别点到表格里同名的文字
    const option = await waitFor(() => {
      const found = document.querySelector<HTMLElement>('.ant-select-item-option[title="CN2501-合成店"]');
      expect(found).toBeTruthy();
      return found!;
    });
    fireEvent.click(option);
    expect(await screen.findByText(/本次涉及 2 个账期/)).toBeTruthy();
    if (single) {
      fireEvent.mouseDown(screen.getByRole("combobox", { name: "重算的账期" }));
      fireEvent.click((await screen.findAllByText("第二期")).at(-1)!);
      expect(await screen.findByText(/本次涉及 1 个账期/)).toBeTruthy();
    }
    fireEvent.click(screen.getByRole("button", { name: "确认重算" }));
    await waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([, init]) => (init as { method?: string } | undefined)?.method === "POST")).toBe(true));
    const post = vi.mocked(backendRequest).mock.calls.find(([, init]) => (init as { method?: string } | undefined)?.method === "POST");
    expect(post?.[0]).toBe("/api/finance/settlement-profit/recalc");
    const init = post?.[1] as { body: string; headers: Record<string, string> };
    expect(JSON.parse(init.body)).toEqual({ store_id: "1", bill_month: previousMonth(), ...(single ? { period_key: "k2" } : {}) });
    expect(init.headers["Idempotency-Key"]).toBeTruthy();
  });
});
