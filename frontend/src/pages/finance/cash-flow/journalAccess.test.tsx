// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import { JournalBoard } from "@/pages/finance/cash-flow/JournalBoard";
import { buildLiveSnapshot, type ApiLine } from "@/pages/finance/cash-flow/journalApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/backendApi")>()),
  backendRequest: vi.fn(),
}));
vi.mock("@/components/page/RequestLoadingOverlay", () => ({ default: () => null }));

const line: ApiLine = {
  line_uid: "0123456789abcdef", account_key: "synthetic", business_date: "2026-12-15",
  month: "2026-12", time: null, currency_code: "CNY", amount: "-20.00", amount_cny: "-20.00",
  balance_after: null, description: "测试流水", memo: "", counterparty_name: "",
  counterparty_account_last4: "", source_ref: "", file_row_order: 1, category_code: null,
  category_source: "", pair_id: null, flags: [], refs: [], exclude_amount: null,
  exclude_reason: null, list_excluded_cny: "0", stage: "todo", stage_reason: null,
  review_note: null, version: 1,
};
const snapshot = buildLiveSnapshot([], [], [line], [], []);
const closure = { alert_key: "test-alert", alert_type: "余额不连续", closed_at: "2026-12-15", closed_by: "audit", reason: "验收用关闭原因" };

function showJournal(canManage: boolean, permissions?: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const board = (manage: boolean) => (
    <QueryClientProvider client={client}>
      <JournalBoard data={snapshot} live canManage={manage} permissions={permissions} />
    </QueryClientProvider>
  );
  const view = render(board(canManage));
  return { setCanManage: (manage: boolean) => view.rerender(board(manage)) };
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  vi.mocked(backendRequest).mockImplementation(async (path) => {
    const data = path.endsWith("/alert-closures") ? [closure]
      : path.endsWith("/approvals/sync") ? { status: "never" }
        : path.includes("/lines?") ? { items: [line], total: 1 } : [];
    return { success: true, data, error: null, meta: null, request_id: "synthetic-journal" };
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

describe("cash journal frontend permissions", () => {
  it("allows a first reviewer to approve without import, sync or rejection", () => {
    showJournal(false, ["action:finance:cash-flow:journal-review1"]);
    expect(screen.getByRole("button", { name: "初审通过" })).toBeTruthy();
    for (const name of ["流水导入", "同步审批单", "初审不通过", "终审通过", "导出 Excel"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("shows journal details while hiding write actions and avoiding the sync-status request for a reader", async () => {
    showJournal(false);

    expect(screen.getByText("测试流水")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "同步审批单" })).toBeNull();
    expect(screen.queryByRole("button", { name: "流水导入" })).toBeNull();
    expect(screen.queryByRole("button", { name: "初审通过" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "详情" }));
    const detail = await screen.findByRole("dialog");
    expect(within(detail).getByText("测试流水")).toBeTruthy();
    expect(within(detail).queryByRole("button", { name: "终审通过" })).toBeNull();
    expect(within(detail).queryByRole("button", { name: "改摘要" })).toBeNull();

    fireEvent.click(await screen.findByRole("button", { name: "已关闭的异常（1）" }));
    expect(await screen.findByText("原因：验收用关闭原因")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "重新打开" })).toBeNull();
    expect(vi.mocked(backendRequest).mock.calls.map(([path]) => path)).toEqual(["/api/finance/cashflow/alert-closures"]);
  });

  it("requests sync status for a super admin and hides the write controls when the grant is lost", async () => {
    const { setCanManage } = showJournal(true);

    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.map(([path]) => path)).toContain("/api/finance/cashflow/approvals/sync");
    });
    expect(screen.getByRole("button", { name: "同步审批单" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "流水导入" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "初审通过" })).toBeTruthy();

    setCanManage(false);

    expect(screen.getByText("测试流水")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "同步审批单" })).toBeNull();
    expect(screen.queryByRole("button", { name: "流水导入" })).toBeNull();
    expect(screen.queryByRole("button", { name: "初审通过" })).toBeNull();
  });
});
