// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { backendDownload, backendRequest, BackendRequestError } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import FinanceOrderReviewPage from "./FinanceOrderReviewPage";
import { OR_DEFAULT_KEYS } from "./orderReviewColumns";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn(), backendDownload: vi.fn() }));
vi.mock("@/pages/auth/authApi", () => ({ fetchCurrentUser: vi.fn() }));
vi.mock("@/components/page/PageShell", () => ({ default: ({ children }: { children: ReactNode }) => <div>{children}</div> }));
vi.mock("@/pages/finance/payout-recon/HelpButton", () => ({ default: () => null }));
vi.mock("@/components/report-table/RuntimeColumnConfigDrawer", () => ({ default: () => null }));
vi.mock("@/pages/finance/FinanceBoardFrame", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/pages/finance/FinanceBoardFrame")>()),
  default: ({ toolbar, summary, children, loading }: { toolbar?: ReactNode; summary?: ReactNode; children?: ReactNode; loading?: boolean }) => (
    <div><output data-testid="loading">{loading ? "加载中" : "就绪"}</output>{toolbar}{summary}{children}</div>
  ),
}));
// 筛选下拉：只渲染一个按钮，点了选第一个选项（期的下拉把选项文字写出来，便于断言）
vi.mock("@/shared/report-filters", () => ({
  default: ({ ariaLabel, options, onChange, mode }: { ariaLabel: string; options: { value: string; label: string }[]; onChange: (v: string | string[]) => void; mode?: string }) => (
    <div>
      <button type="button" onClick={() => onChange(mode === "multiple" ? [options[options.length - 1].value] : options[0].value)}>{`选${ariaLabel}`}</button>
      {ariaLabel === "期" && options.map((o) => <span key={o.value}>{o.label}</span>)}
    </div>
  ),
}));
vi.mock("@/pages/finance/payout-recon/BoardTable", () => ({
  default: ({ rows, columns, emptyTitle, onSort, rowSelection }: { rows: Record<string, unknown>[]; columns: { key?: string; title?: unknown; sortOrder?: string | null; render?: (dom: unknown, row: unknown) => ReactNode }[]; emptyTitle: string; onSort?: (key: string, order: "ascend" | "descend" | null) => void; rowSelection?: { onChange: (keys: string[]) => void } }) => (
    <div>
      <button type="button" onClick={() => rowSelection?.onChange(rows.map((r) => String(r.review_id)))}>全选</button>
      {columns.map((c) => <button key={c.key} type="button" data-sort={c.sortOrder ?? ""} onClick={() => onSort?.(String(c.key), "ascend")}>{`表头${String(c.title)}`}</button>)}
      {rows.length === 0 ? <p>{emptyTitle}</p> : rows.map((row, i) => <div key={i} data-testid="row">{columns.map((c) => <span key={c.key}>{c.render?.(null, row)}</span>)}</div>)}
    </div>
  ),
}));

const PERIODS = [
  { store_id: "9001", store_name: "SYN01", period_key: "k1", report_date: "2026-11-17", period_start_date: null, period_end_date: null, bill_month: null, line_count: 1, pending_count: 1, auto_count: 0, first_passed_count: 0, final_passed_count: 0, rejected_count: 0, calc_version: 1, calculated_at: null },
  { store_id: "9002", store_name: "SYN02", period_key: "k2", report_date: "2026-11-17", period_start_date: null, period_end_date: null, bill_month: null, line_count: 1, pending_count: 1, auto_count: 0, first_passed_count: 0, final_passed_count: 0, rejected_count: 0, calc_version: 1, calculated_at: null },
];
const money = (amount: string, currency_code = "USD") => ({ amount, currency_code });
const line = (store_id: string, order: string) => ({
  id: order, review_id: `r-${order}`, store_id, period_key: store_id === "9001" ? "k1" : "k2", bill_month: "2026-11-01", line_key: order,
  line_kind: "sale", fulfillment_type: "seller", platform_order_no: order, order_line_no: "3", purchase_order_no: `129${order.slice(3)}`, gtin: null, item_id: "1001", sku: "SYN-SKU", msku: "SYN-SKU-1A",
  owner_id: null, posted_date: "2026-11-12", order_date: "2026-11-10", quantity: "1", transaction_types: [],
  sales: money("10"), refund: money("0"), promotion: money("0"), commission: money("-1"), return_fee: money("0"), tax_withheld: money("0"),
  wfs_fulfillment_fee: money("0"), mcf_fee: money("0"), settlement_amount: money("9"),
  purchase: null, head: null, last_leg: null, cost_total: null, cost_total_usd: null, profit_usd: null, fx_rate: null, fx_status: "final",
  cost_sources: [{ kind: "missing", scope_ref: `order:${order}`, quantity: "1" }], cost_entry_ids: [], reasons: ["self_fulfilled"], auto_passed: false,
  review_status: "pending", review_reasons: [], first_reviewed_by: null, first_reviewed_at: null, final_reviewed_by: null, final_reviewed_at: null, version: 1, calc_version: 1,
});

/** 最近一次订单行查询（POST /lines/query）的请求体 */
const lastLinesBody = (): Record<string, unknown> => {
  const call = [...vi.mocked(backendRequest).mock.calls].reverse().find(([u]) => String(u).endsWith("/lines/query"));
  return call ? JSON.parse(String((call[1] as { body: string }).body)) : {};
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

/** 首个用例要加载 antd / ProTable 等模块，默认 1 秒等不到首屏数据 */
const LOAD_TIMEOUT = 5000;

const show = () => render(
  <QueryClientProvider client={new QueryClient()}>
    <FinanceOrderReviewPage page={{ key: "finance_order_review", title: "订单审核" } as NavigationPage} />
  </QueryClientProvider>,
);

// antd 的 Form / 响应式栅格要 matchMedia，jsdom 没有（同 AdsCampaignsPage.test）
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
  vi.mocked(backendDownload).mockReset().mockResolvedValue(undefined);
  vi.mocked(fetchCurrentUser).mockReset().mockResolvedValue({ permissions: ["*"] } as never);
});
afterEach(cleanup);

describe("订单审核页", () => {
  it("账期和明细超时后可分别重试，保留默认账期", async () => {
    let periods = 0;
    let lines = 0;
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: RequestInit) => {
      if (url.endsWith("/periods") || url.endsWith("/lines/query")) {
        expect(init?.signal).toBeDefined();
        const attempt = url.endsWith("/periods") ? ++periods : ++lines;
        if (attempt === 1) throw new BackendRequestError(0, "REQUEST_TIMEOUT", undefined, "timeout");
        return { data: { items: url.endsWith("/periods") ? PERIODS : [line("9001", "900001")] } };
      }
      return { data: { items: [] } };
    }) as never);
    show();
    fireEvent.click(await screen.findByText("重新加载账期", {}, { timeout: LOAD_TIMEOUT }));
    fireEvent.click(await screen.findByText("重新加载订单", {}, { timeout: LOAD_TIMEOUT }));
    expect(await screen.findByTestId("row")).toBeTruthy();
    expect(lastLinesBody().periods).toHaveLength(2);
    expect([periods, lines]).toEqual([2, 2]);
  });

  it("期显示「回款日 · 店铺名」，默认选最新回款日全部店铺；订单号不带行号，SKU、发货类型、单据号单独显示", async () => {
    const urls: string[] = [];
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      urls.push(url);
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      return { data: { items: [line("9001", "900001")] }, meta: { total: 1 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    expect(screen.getByText("2026-11-17 · SYN01（最新）")).toBeTruthy();
    expect(screen.getByText("2026-11-17 · SYN02（最新）")).toBeTruthy();
    // 每个结算日一行，一次选这天全部店铺（Rocky 2026-12-08）
    expect(screen.getByText("2026-11-17（2 家店 · 最新）")).toBeTruthy();
    expect(urls.some((u) => u.endsWith("/lines/query"))).toBe(true);
    // 默认期 = 最新回款日的全部店铺，按 (店铺, 期编号) 成对传；默认每页 200 条
    expect(lastLinesBody().periods).toEqual([{ store_id: "9001", period_key: "k1" }, { store_id: "9002", period_key: "k2" }]);
    expect(lastLinesBody().page_size).toBe(200);
    const row = screen.getByTestId("row");
    expect(row.textContent).toContain("900001");
    expect(row.textContent).toContain("129001"); // 采购订单号默认显示
    expect(row.textContent).not.toContain("/ 3");
    expect(row.textContent).toContain("SYN-SKU");
    expect(row.textContent).toContain("自发货");
    expect(row.textContent).toContain("无来源");
    // 订单时间（领星下单日期）默认显示；结算时间照旧是账单日期
    expect(row.textContent).toContain("2026-11-10");
    expect(row.textContent).toContain("2026-11-12");
    expect(screen.queryByText("排序：")).toBeNull();
  });

  it("这一期在等后台重算的行，待审原因里标「重算中」（录成本后只入队、不当场算）", async () => {
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      return { data: { items: [{ ...line("9001", "900001"), recalc_pending: true }] }, meta: { total: 1 } };
    }) as never);
    show();
    const row = await screen.findByTestId("row", {}, { timeout: LOAD_TIMEOUT });
    expect(row.textContent).toContain("重算中");
  });

  it("换店铺后，新数据回来前不显示上一轮的行；点表头按后端字段排序", async () => {
    const later = deferred<unknown>();
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { body?: string }) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      if (init?.body && (JSON.parse(init.body) as { store_ids: string[] }).store_ids.includes("9002")) return later.promise;
      return { data: { items: [line("9001", "900001")] }, meta: { total: 1 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);

    fireEvent.click(screen.getByText("选店铺"));
    await waitFor(() => expect(screen.getByTestId("loading").textContent).toBe("加载中"));
    expect(screen.queryAllByTestId("row")).toHaveLength(0);
    expect(screen.getByText("正在加载")).toBeTruthy();
    later.resolve({ data: { items: [line("9002", "900002")] }, meta: { total: 1 } });
    await waitFor(() => expect(screen.getByTestId("row").textContent).toContain("900002"), { timeout: LOAD_TIMEOUT });

    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByText("表头店铺"));
    await waitFor(() => {
      // 店铺列按店铺名排（后端外连店铺维表）
      expect(lastLinesBody().sort_by).toBe("store_name");
    });
  });

  it("统计卡片按所选期、店铺统计；点「待审」按状态筛选；可以隐藏", async () => {
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      return { data: { items: [line("9001", "900001")] }, meta: { total: 1 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "全部：2 行" })).toBeTruthy();

    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: /^待审：/ }));
    await waitFor(() => {
      expect(lastLinesBody().statuses).toEqual(["pending"]);
    });

    fireEvent.click(screen.getByText("隐藏统计"));
    expect(screen.queryByRole("button", { name: /^待审：/ })).toBeNull();
    expect(screen.getByText("显示统计")).toBeTruthy();
  });
});

/** 期列表 + 交易类型 + 订单行（第二批用例共用） */
const serveLines = (rows: ReturnType<typeof line>[], total = rows.length) =>
  vi.mocked(backendRequest).mockImplementation((async (url: string) => {
    if (url.endsWith("/periods")) return { data: { items: PERIODS } };
    if (url.includes("/transaction-types")) return { data: { items: [] } };
    if (url.endsWith("/review")) return { data: { items: [], succeeded: 1, failed: 0 } };
    return { data: { items: rows }, meta: { total } };
  }) as never);

describe("订单审核页 · 第二批：备注、行上撤销、导出", () => {
  it("审核备注列显示最近一次的备注；已终审的行可以在行上撤销终审，备注可不填", async () => {
    const reviewed = {
      ...line("9001", "900001"), review_status: "final_passed", final_reviewed_by: "7", final_reviewed_by_name: "合成用户乙", final_reviewed_at: "2026-12-03T01:00:00Z",
      last_action: { stage: "final", decision: "pass", comment: "已核对发货单", actor_id: "7", actor_name: "合成用户乙", acted_at: "2026-12-03T01:00:00Z" },
    };
    serveLines([reviewed as unknown as ReturnType<typeof line>]);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    expect(screen.getByTestId("row").textContent).toContain("已核对发货单");

    fireEvent.click(screen.getByRole("button", { name: "撤销终审" }));
    // 弹窗：备注可不填；确定按钮也叫「撤销终审」，是第二个
    expect(await screen.findByLabelText("审核备注")).toBeTruthy();
    const buttons = screen.getAllByRole("button", { name: "撤销终审" });
    expect(buttons).toHaveLength(2);
    fireEvent.click(buttons[1]);
    await waitFor(() => {
      const call = vi.mocked(backendRequest).mock.calls.find(([u]) => String(u).endsWith("/review"));
      expect(call).toBeTruthy();
      expect(JSON.parse(String((call?.[1] as { body: string }).body))).toEqual({
        review_ids: ["r-900001"], stage: "final", decision: "revert", comment: null, confirm_token: null,
      });
    });
  });

  it("导出按当前筛选和排序、不带分页；超过 5 万行先提示，不发请求", async () => {
    serveLines([line("9001", "900001")]);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    await waitFor(() => expect(vi.mocked(backendDownload)).toHaveBeenCalledTimes(1));
    const [url, , init] = vi.mocked(backendDownload).mock.calls[0] as [string, string, { method: string; body: string }];
    expect(url).toBe("/api/finance/order-review/lines/export");
    expect(init.method).toBe("POST");
    const body = JSON.parse(init.body) as Record<string, unknown>;
    expect(body.periods).toEqual([{ store_id: "9001", period_key: "k1" }, { store_id: "9002", period_key: "k2" }]);
    expect(body).not.toHaveProperty("page");
    // 只导列设置里选中的列、按页面顺序（Rocky 2026-12-08）；采购订单号在最前
    expect(body.columns).toEqual(OR_DEFAULT_KEYS);
    expect((body.columns as string[])[0]).toBe("purchaseOrder");

    cleanup();
    vi.mocked(backendDownload).mockClear();
    serveLines([line("9001", "900001")], 60000);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    expect(await screen.findByText(/超过 5 万行/)).toBeTruthy();
    expect(vi.mocked(backendDownload)).not.toHaveBeenCalled();
  });
});

describe("订单审核页 · 第三批：批量录成本", () => {
  it("勾选同一本地 SKU 的行后，一组价格按范围去重录到每条；一律修正、填了原因就带上", async () => {
    const rows = [line("9001", "900001"), line("9001", "900002"), { ...line("9002", "900003"), sku: "SYN-OTHER" }];
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      if (url.endsWith("/cost-entries/batch")) return { data: { items: [{ index: 0, ok: true, replayed: false, scope_ref: "order:900001", entry: null, affected_lines: 1, error_code: null, message: null }, { index: 1, ok: true, replayed: false, scope_ref: "order:900002", entry: null, affected_lines: 1, error_code: null, message: null }], succeeded: 2, failed: 0, recalculated_periods: 0, queued_periods: 1, queued_until_resume: false, dry_run: false } };
      return { data: { items: rows.slice(0, 2) }, meta: { total: 2 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    fireEvent.click(screen.getByRole("button", { name: /批量录成本/ }));
    expect(await screen.findByText(/共 2 个订单/)).toBeTruthy();

    const [purchase, head, lastLeg] = screen.getAllByRole("spinbutton");
    fireEvent.change(purchase, { target: { value: "29" } });
    fireEvent.change(head, { target: { value: "13.87" } });
    fireEvent.change(lastLeg, { target: { value: "6.5" } });
    fireEvent.change(screen.getByLabelText(/修正原因/), { target: { value: "按采购合同" } });
    fireEvent.click(screen.getByRole("button", { name: /录\s*入/ }));
    await waitFor(() => {
      const call = vi.mocked(backendRequest).mock.calls.find(([u]) => String(u).endsWith("/cost-entries/batch"));
      expect(call).toBeTruthy();
      const init = call?.[1] as { body: string; headers: Record<string, string> };
      expect(init.headers["Idempotency-Key"]).toBeTruthy();
      const body = JSON.parse(init.body) as { items: unknown[]; entry_kind: string; reason: string; dry_run: boolean };
      expect([body.entry_kind, body.reason, body.dry_run]).toEqual(["override", "按采购合同", false]);
      expect(body.items).toEqual([
        { store_id: "9001", scope: { msku: "SYN-SKU-1A", shipping_list_code: null, outbound_order_no: null, platform_order_no: "900001" }, purchase_cny: "29", head_cny: "13.87", last_leg_cny: "6.5" },
        { store_id: "9001", scope: { msku: "SYN-SKU-1A", shipping_list_code: null, outbound_order_no: null, platform_order_no: "900002" }, purchase_cny: "29", head_cny: "13.87", last_leg_cny: "6.5" },
      ]);
    });
  });

  it("关掉批量录成本弹窗、换一批 SKU 再打开：价格、原因全清空，提交只带新价格（#408 审核）", async () => {
    const first = [line("9001", "900001"), { ...line("9001", "900002"), sku: "SYN-B", msku: "SYN-B-1A" }];
    const second = [{ ...line("9002", "900003"), sku: "SYN-C", msku: "SYN-C-1A" }, { ...line("9002", "900004"), sku: "SYN-D", msku: "SYN-D-1A" }];
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { body?: string }) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      if (url.endsWith("/cost-entries/batch")) return { data: { items: [], succeeded: 2, failed: 0, recalculated_periods: 0, queued_periods: 1, queued_until_resume: false, dry_run: false } };
      const picked = init?.body ? (JSON.parse(init.body) as { store_ids: string[] }).store_ids : [];
      const rows = picked.includes("9002") ? second : first;
      return { data: { items: rows }, meta: { total: rows.length } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(2);

    // 第一批 A、B：两组各填价格和原因，不提交，点取消
    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    fireEvent.click(screen.getByRole("button", { name: /批量录成本/ }));
    expect(await screen.findByText("本地 SKU SYN-B")).toBeTruthy();
    const old = ["29", "13", "6", "21", "9", "4"];
    screen.getAllByRole("spinbutton").forEach((input, i) => fireEvent.change(input, { target: { value: old[i] } }));
    fireEvent.change(screen.getByLabelText(/修正原因/), { target: { value: "上一批的原因" } });
    // 弹窗没设 cancelText，测试里没有中文 locale 时取消按钮是「Cancel」，页面上是「取 消」
    fireEvent.click(screen.getByRole("button", { name: /^(取\s*消|Cancel)$/ }));

    // 换一批 C、D 再打开：采购价、头程、尾程、原因全部为空
    fireEvent.click(screen.getByText("选店铺"));
    await waitFor(() => expect(screen.getAllByTestId("row")[0].textContent).toContain("900003"), { timeout: LOAD_TIMEOUT });
    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    fireEvent.click(screen.getByRole("button", { name: /批量录成本/ }));
    expect(await screen.findByText("本地 SKU SYN-D")).toBeTruthy();
    await waitFor(() => expect(screen.getAllByRole("spinbutton").map((input) => (input as HTMLInputElement).value)).toEqual(["", "", "", "", "", ""]));
    expect((screen.getByLabelText(/修正原因/) as HTMLTextAreaElement).value).toBe("");

    // 填新价格提交：请求里只有这次的价格，没有上一批的
    const fresh = ["31", "15", "7", "33", "17", "8"];
    screen.getAllByRole("spinbutton").forEach((input, i) => fireEvent.change(input, { target: { value: fresh[i] } }));
    fireEvent.click(screen.getByRole("button", { name: /录\s*入/ }));
    await waitFor(() => {
      const call = vi.mocked(backendRequest).mock.calls.find(([u]) => String(u).endsWith("/cost-entries/batch"));
      expect(call).toBeTruthy();
      const body = JSON.parse(String((call?.[1] as { body: string }).body)) as { items: { scope: { msku: string }; purchase_cny: string; head_cny: string; last_leg_cny: string }[]; reason: string | null };
      expect(body.reason).toBeNull();
      expect(body.items.map((item) => [item.scope.msku, item.purchase_cny, item.head_cny, item.last_leg_cny])).toEqual([
        ["SYN-C-1A", "31", "15", "7"], ["SYN-D-1A", "33", "17", "8"],
      ]);
    });
    expect(vi.mocked(backendRequest).mock.calls.filter(([u]) => String(u).endsWith("/cost-entries/batch"))).toHaveLength(1);
  });

  it("不同本地 SKU 一起勾选：按 SKU 分组各填各的价；原因不填也能录（Rocky 2026-12-08）", async () => {
    const rows = [line("9001", "900001"), { ...line("9001", "900002"), sku: "SYN-OTHER", msku: "SYN-OTHER-1A" }];
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      if (url.endsWith("/cost-entries/batch")) return { data: { items: [], succeeded: 2, failed: 0, recalculated_periods: 0, queued_periods: 1, queued_until_resume: false, dry_run: false } };
      return { data: { items: rows }, meta: { total: 2 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    fireEvent.click(screen.getByRole("button", { name: /批量录成本/ }));
    expect(await screen.findByText(/分 2 组，共 2 个订单/)).toBeTruthy();
    expect(screen.getByText("本地 SKU SYN-SKU")).toBeTruthy();
    expect(screen.getByText("本地 SKU SYN-OTHER")).toBeTruthy();

    const inputs = screen.getAllByRole("spinbutton");
    expect(inputs).toHaveLength(6);
    ["29", "13.87", "6.5", "21.93", "9.07", "4"].forEach((value, i) => fireEvent.change(inputs[i], { target: { value } }));
    fireEvent.click(screen.getByRole("button", { name: /录\s*入/ }));
    await waitFor(() => {
      const call = vi.mocked(backendRequest).mock.calls.find(([u]) => String(u).endsWith("/cost-entries/batch"));
      expect(call).toBeTruthy();
      const body = JSON.parse(String((call?.[1] as { body: string }).body)) as { items: unknown[]; reason: string | null };
      expect(body.reason).toBeNull();
      expect(body.items).toEqual([
        { store_id: "9001", scope: { msku: "SYN-SKU-1A", shipping_list_code: null, outbound_order_no: null, platform_order_no: "900001" }, purchase_cny: "29", head_cny: "13.87", last_leg_cny: "6.5" },
        { store_id: "9001", scope: { msku: "SYN-OTHER-1A", shipping_list_code: null, outbound_order_no: null, platform_order_no: "900002" }, purchase_cny: "21.93", head_cny: "9.07", last_leg_cny: "4" },
      ]);
    });
  });
});

describe("订单审核页 · PR-B：成本格直接录入", () => {
  const cellResult = { entry: { id: "e-1", purchase_cny: "4.7000", head_cny: null, last_leg_cny: null, actor_id: "u1", created_at: "2026-12-11T02:00:00Z", field: "purchase", before: {} }, review_status: "pending", version: 2, queued_periods: 1, queued_until_resume: false, replayed: false };

  it("点采购价格上的铅笔，填数字点「确定」：按订单录这一项，带当前录入编号和请求编号", async () => {
    const row = { ...line("9001", "900001"), purchase: money("3", "CNY"), head: money("3.5", "CNY") };
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      if (url.endsWith("/cost")) return { data: cellResult };
      return { data: { items: [row] }, meta: { total: 1 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "改采购价" }));
    const input = await screen.findByRole("spinbutton", { name: "采购价" });
    expect((input as HTMLInputElement).value).toBe("3.0000");
    fireEvent.change(input, { target: { value: "4.7" } });
    fireEvent.click(screen.getByRole("button", { name: /^确\s*定$/ }));
    await waitFor(() => {
      const call = vi.mocked(backendRequest).mock.calls.find(([u]) => String(u).endsWith("/cost"));
      expect(call).toBeTruthy();
      expect(call?.[0]).toBe("/api/finance/order-review/lines/900001/cost");
      const init = call?.[1] as { method: string; body: string; headers: Record<string, string> };
      expect(init.method).toBe("PUT");
      expect(init.headers["Idempotency-Key"]).toBeTruthy();
      expect(JSON.parse(init.body)).toEqual({ field: "purchase", value: "4.7000", expected_entry_id: null });
    });
  });

  it("已审核的行铅笔置灰；录过的格子标「录」，还没重算完标「录入待重算」", async () => {
    const reviewed = { ...line("9001", "900001"), review_status: "first_passed" };
    const entered = {
      ...line("9001", "900002"), purchase: money("4.7", "CNY"), pending_entry: true,
      cost_entry: { id: "e-1", purchase_cny: "4.7000", head_cny: null, last_leg_cny: null, actor_id: "u1", actor_name: "合成用户甲", created_at: "2026-12-11T02:00:00Z", field: "purchase", before: { purchase_cny: "3.0000" } },
    };
    serveLines([reviewed, entered] as unknown as ReturnType<typeof line>[]);
    show();
    const rows = await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT });
    expect(rows).toHaveLength(2);
    const pencils = screen.getAllByRole("button", { name: "改采购价" });
    expect((pencils[0] as HTMLButtonElement).disabled).toBe(true);
    expect((pencils[1] as HTMLButtonElement).disabled).toBe(false);
    expect(rows[1].textContent).toContain("录");
    expect(rows[1].textContent).toContain("录入待重算");
    expect(rows[0].textContent).not.toContain("录入待重算");
    // 「录成本」抽屉已去掉
    expect(screen.queryByRole("button", { name: "录成本" })).toBeNull();
  });

  it("点「录」看这一行完整的成本修改历史（Rocky 2026-12-11：不只最后一次）", async () => {
    const entered = {
      ...line("9001", "900002"), purchase: money("4.7", "CNY"),
      cost_entry: { id: "e-2", purchase_cny: "4.7000", head_cny: "3.6000", last_leg_cny: null, actor_id: "u1", created_at: "2026-12-11T03:00:00Z", field: "head", before: { head_cny: "3.5000" } },
    };
    const history = [
      { id: "e-2", scope_ref: "order:900002", scope_kind: "order", purchase_cny: "4.7000", head_cny: "3.6000", last_leg_cny: null, field: "head", before: { head_cny: "3.5000" }, reason: null, status: "pending_first", actor_id: "u1", actor_name: "合成用户甲", created_at: "2026-12-11T03:00:00Z", replaces_entry_id: "e-1" },
      { id: "e-1", scope_ref: "order:900002", scope_kind: "order", purchase_cny: "4.7000", head_cny: null, last_leg_cny: null, field: "purchase", before: { purchase_cny: "3.0000" }, reason: null, status: "revoked", actor_id: "u1", actor_name: "合成用户甲", created_at: "2026-12-11T02:00:00Z", revoke_reason: "被新录入替换" },
    ];
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      if (url.endsWith("/periods")) return { data: { items: PERIODS } };
      if (url.includes("/transaction-types")) return { data: { items: [] } };
      if (url.endsWith("/cost-history")) return { data: { items: history } };
      return { data: { items: [entered] }, meta: { total: 1 } };
    }) as never);
    show();
    expect(await screen.findAllByTestId("row", {}, { timeout: LOAD_TIMEOUT })).toHaveLength(1);
    fireEvent.click(screen.getAllByRole("button", { name: "成本修改历史" })[0]);
    expect(await screen.findByText(/已失效（被新录入替换）/)).toBeTruthy();
    expect(screen.getByText("生效 · 待初审")).toBeTruthy();
    expect(vi.mocked(backendRequest).mock.calls.some(([u]) => String(u) === "/api/finance/order-review/lines/900002/cost-history")).toBe(true);
  });
});
