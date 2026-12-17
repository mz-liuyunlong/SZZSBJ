// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { BackendRequestError, backendRequest } from "@/api/backendApi";
import StoreItemsSection from "./StoreItemsSection";
import { spErrorText } from "./settlementProfitApi";
import type { ApiAdjustment, ApiStoreItem } from "./reviewApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));

const MONTH = "2026-10-01";
const item = (patch: Partial<ApiStoreItem>): ApiStoreItem => ({
  id: "i-1", store_id: "1", store_name: "合成店", bill_month: MONTH, period_key: "2026-10-21", source_kind: "discount_back", source_ref: "2026-10-21", line_key: "l1",
  transaction_type: null, amount_usd: "1.5000", allocation_method: null, allocation: {}, assign_status: "not_applicable", review_status: "pending", needs_review: true,
  reasons: [], notes: [], version: 1, last_action: null, active_adjustment_id: null, ...patch,
});
const DISCOUNT = item({});
const STORAGE_PENDING = item({ id: "i-2", source_kind: "unassigned_bill", source_ref: "2026-10-21:storage_fee", transaction_type: "storage_fee", amount_usd: "-6.0000", assign_status: "pending", review_status: "auto", needs_review: false, line_key: "l2" });
const RA_PENDING = item({ id: "i-3", source_kind: "unassigned_bill", source_ref: "2026-10-21:review_accelerator", transaction_type: "review_accelerator", amount_usd: "-8.0000", assign_status: "pending", review_status: "auto", needs_review: false, reasons: ["price_missing"], line_key: "l3" });
const REJECTED: ApiAdjustment = {
  id: "a-1", store_id: "1", bill_month: MONTH, period_key: "2026-10-21", line_key: "l2", kind: "assign_item", target_item_id: "222", action: null, note: null, reason: "按运营说的",
  status: "revoked", review_status: "rejected", version: 2, actor_id: "u1", created_at: "2026-12-15T00:00:00Z", revoked_by: "u2", revoked_at: "2026-12-15T01:00:00Z", revoke_reason: "指错", last_action: null,
};

const answer = (url: string, init?: { method?: string }) => {
  if (init?.method === "POST") {
    if (url.endsWith("/review")) return { data: { items: [{ id: "i-1", ok: true, review_status: "first_passed", version: 2, error_code: null, message: null }], succeeded: 1, failed: 0 } };
    return { data: { adjustment: { ...REJECTED, status: "active", review_status: "pending_first" }, store_item_version: 2, recalc_status: "calculated", replayed: false } };
  }
  if (url.includes("/adjustments")) return { data: { items: [REJECTED] } };
  if (url.includes("assign_status=pending")) return { data: { items: [STORAGE_PENDING, RA_PENDING], total: 2 } };
  return { data: { items: [DISCOUNT], total: 1 } };
};
const show = (perms: Partial<{ canReview1: boolean; canReview2: boolean; canAdjust: boolean }> = {}) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <StoreItemsSection month={MONTH} canReview1={false} canReview2={false} canAdjust={false} itemOptions={{ "1": ["111", "222"], "2": ["229"] }} {...perms} />
  </QueryClientProvider>,
);
const posts = () => vi.mocked(backendRequest).mock.calls.filter(([, init]) => (init as { method?: string } | undefined)?.method === "POST");

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })),
  });
});
beforeEach(() => {
  vi.mocked(backendRequest).mockReset();
  vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) => answer(url, init)) as never);
});
afterEach(cleanup);

describe("结算利润 SP-2 审核与待指定", () => {
  it("没有动作权限：只看列表，不出审核、指定按钮", async () => {
    show();
    expect(await screen.findByText("WFS 费用返还")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "初审通过" })).toBeNull();
    fireEvent.click(screen.getByText("待指定"));
    expect(await screen.findByText(/待指定（来自账单） · 仓储费/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "指定商品" })).toBeNull();
  });

  it("有初审权限：勾选后初审通过，发一次 POST，带 Idempotency-Key", async () => {
    show({ canReview1: true });
    await screen.findByText("WFS 费用返还");
    fireEvent.click(screen.getAllByRole("checkbox").at(-1)!);
    fireEvent.click(screen.getByRole("button", { name: "初审通过" }));
    await waitFor(() => expect(posts().length).toBe(1));
    const [url, init] = posts()[0] as [string, { body: string; headers: Record<string, string> }];
    expect(url).toBe("/api/finance/settlement-profit/store-items/review");
    expect(JSON.parse(init.body)).toMatchObject({ items: [{ id: "i-1", expected_version: 1 }], stage: "first", decision: "pass" });
    expect(init.headers["Idempotency-Key"]).toBeTruthy();
    expect(screen.queryByRole("button", { name: "终审通过" })).toBeNull();
  });

  it("退回必须写原因", async () => {
    show({ canReview1: true });
    await screen.findByText("WFS 费用返还");
    fireEvent.click(screen.getAllByRole("checkbox").at(-1)!);
    fireEvent.click(screen.getByRole("button", { name: /^退\s*回$/ }));
    const dialog = await screen.findByRole("dialog");
    const ok = within(dialog).getByRole("button", { name: /确认退回/ }) as HTMLButtonElement;
    expect(ok.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText("退回原因"), { target: { value: "金额不对" } });
    fireEvent.click(ok);
    await waitFor(() => expect(posts().length).toBe(1));
    expect(JSON.parse((posts()[0][1] as { body: string }).body)).toMatchObject({ decision: "reject", comment: "金额不对" });
  });

  it("有调整权限：待指定的仓储费「指定商品」，缺售价的评价加速器还能「改按销售额分」", async () => {
    show({ canAdjust: true });
    fireEvent.click(await screen.findByText("待指定"));
    await screen.findByText(/待指定（来自账单） · 评价加速器/);
    expect(screen.getAllByRole("button", { name: "指定商品" }).length).toBe(2);
    expect(screen.getAllByRole("button", { name: "改按销售额分" }).length).toBe(1);
    fireEvent.click(screen.getAllByRole("button", { name: "指定商品" })[0]);
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("combobox", { name: "指定的 ItemID" }), { target: { value: "222" } });
    fireEvent.change(within(dialog).getByLabelText("调整原因"), { target: { value: "按运营说的" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确定并重算/ }));
    await waitFor(() => expect(posts().length).toBe(1));
    const [url, init] = posts()[0] as [string, { body: string; headers: Record<string, string> }];
    expect(url).toBe("/api/finance/settlement-profit/adjustments");
    expect(JSON.parse(init.body)).toEqual({ store_item_id: "i-2", kind: "assign_item", target_item_id: "222", reason: "按运营说的", expected_version: 1 });
    expect(init.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("调整记录：被驳回的显示「已驳回」，没有操作按钮", async () => {
    show({ canReview1: true, canReview2: true, canAdjust: true });
    fireEvent.click(await screen.findByRole("button", { name: "调整记录" }));
    expect(await screen.findByText("已驳回")).toBeTruthy();
    expect(screen.getByText("指定商品 222")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^驳\s*回$/ })).toBeNull();
  });

  it("指定商品的候选只来自本店本月的商品，别的店的 ItemID 不出现", async () => {
    show({ canAdjust: true });
    fireEvent.click(await screen.findByText("待指定"));
    await screen.findByText(/待指定（来自账单） · 仓储费/);
    fireEvent.click(screen.getAllByRole("button", { name: "指定商品" })[0]);
    const box = within(await screen.findByRole("dialog")).getByRole("combobox", { name: "指定的 ItemID" });
    const shown = () => Array.from(document.querySelectorAll(".ant-select-item-option-content")).map((n) => n.textContent);
    // 别的店的 229 也能匹配「2」：候选不按店过滤的话它会出现
    fireEvent.change(box, { target: { value: "2" } });
    await waitFor(() => expect(shown()).toContain("222"));
    expect(shown()).not.toContain("229");
  });

  it("SP-2 的错误码给中文提示", () => {
    expect(spErrorText(new BackendRequestError(422, "TARGET_ITEM_UNKNOWN"))).toContain("只能指定本店本月已有的商品");
    expect(spErrorText(new BackendRequestError(409, "ADJUSTMENT_EXISTS"))).toContain("先撤销");
    expect(spErrorText(new BackendRequestError(409, "SAME_REVIEWER"))).toBe("同一人不能既初审又终审");
    expect(spErrorText(new BackendRequestError(409, "MONTH_CLOSED"))).toBe("该月已结账，先解锁");
  });

  it("一次选 20 行点「初审通过」：先弹确认写明行数，取消不发请求，确认后才带二次确认提交", async () => {
    const many = Array.from({ length: 20 }, (_, i) => item({ id: `m-${i}`, line_key: `m${i}` }));
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) =>
      (init?.method !== "POST" && url.includes("/store-items") ? { data: { items: many, total: 20 } } : answer(url, init))) as never);
    show({ canReview1: true });
    await waitFor(() => expect(screen.getAllByText("WFS 费用返还").length).toBe(20));
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    fireEvent.click(screen.getByRole("button", { name: "初审通过" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/一次初审通过 20 行/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: /^取\s*消$/ }));
    // 弹窗关闭动画期间 antd 会保留旧内容，所以这里只验证「取消没有发请求」，不验证文字消失
    await new Promise((r) => setTimeout(r, 50));
    expect(posts().length).toBe(0);
    fireEvent.click(screen.getByRole("button", { name: "初审通过" }));
    fireEvent.click(await screen.findByRole("button", { name: /确认提交/ }));
    await waitFor(() => expect(posts().length).toBe(1));
    const body = JSON.parse((posts()[0][1] as { body: string }).body);
    expect(body.items.length).toBe(20);
    expect(body.items[0]).toEqual({ id: "m-0", expected_version: 1 });
    expect(body.confirm_token).toBe("CONFIRM_BATCH_REVIEW");
  });

  it("不到 20 行不弹确认，也不带二次确认", async () => {
    show({ canReview1: true });
    await screen.findByText("WFS 费用返还");
    fireEvent.click(screen.getAllByRole("checkbox").at(-1)!);
    fireEvent.click(screen.getByRole("button", { name: "初审通过" }));
    await waitFor(() => expect(posts().length).toBe(1));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(JSON.parse((posts()[0][1] as { body: string }).body).confirm_token).toBeNull();
  });

  it("审核带上每行当前版本；有「数据已变化」的行：提示刷新，列表重新拉取，不自动重试", async () => {
    const changed = item({ version: 3 });
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) => {
      if (init?.method === "POST") return { data: { items: [{ id: "i-1", ok: false, review_status: "pending", version: 4, error_code: "STALE_VERSION", message: "数据已变化，请刷新后再审" }], succeeded: 0, failed: 1 } };
      return url.includes("/store-items") ? { data: { items: [changed], total: 1 } } : answer(url, init);
    }) as never);
    show({ canReview1: true });
    await screen.findByText("WFS 费用返还");
    const listCalls = () => vi.mocked(backendRequest).mock.calls.filter(([u, init]) => String(u).includes("/store-items?") && (init as { method?: string } | undefined)?.method !== "POST").length;
    const before = listCalls();
    fireEvent.click(screen.getAllByRole("checkbox").at(-1)!);
    fireEvent.click(screen.getByRole("button", { name: "初审通过" }));
    await waitFor(() => expect(posts().length).toBe(1));
    expect(JSON.parse((posts()[0][1] as { body: string }).body).items).toEqual([{ id: "i-1", expected_version: 3 }]);
    expect(await screen.findByText("1 行数据已变化，请刷新后再审")).toBeTruthy();
    await waitFor(() => expect(listCalls()).toBeGreaterThan(before));
    expect(posts().length).toBe(1);
  });

  it("已审、后来不在账单里的项目：说明里写「不在账单里」", async () => {
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) =>
      (url.includes("/store-items") && init?.method !== "POST" ? { data: { items: [item({ review_status: "final_passed", reasons: ["not_in_bill"] })], total: 1 } } : answer(url, init))) as never);
    show();
    fireEvent.click(await screen.findByText("全部"));
    expect(await screen.findByText("不在账单里（已审结果保留）")).toBeTruthy();
  });

  it("指定过、后来数据到齐的一笔：说明里提示可改为自动分摊（FU-13 以人工为准）", async () => {
    vi.mocked(backendRequest).mockImplementation((async (url: string, init?: { method?: string }) =>
      (url.includes("/store-items") && init?.method !== "POST" ? { data: { items: [item({ source_kind: "unassigned_bill", assign_status: "assigned", review_status: "auto", needs_review: false, reasons: ["auto_available"] })], total: 1 } } : answer(url, init))) as never);
    show();
    fireEvent.click(await screen.findByText("全部"));
    expect(await screen.findByText("数据已到齐，可改为自动分摊")).toBeTruthy();
  });
});
