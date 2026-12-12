// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import { PullAlerts, PullButton, PullRecordsDrawer } from "./ReportSync";
import { pullBlockedReason, type ApiReportSyncStatus } from "./wfsFeesApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));

const status = (patch: Partial<ApiReportSyncStatus> = {}): ApiReportSyncStatus => ({
  enabled: true, stores: ["HK2612", "HK2613"],
  planned: [{ report_type: "SETTLEMENT", count: 2 }, { report_type: "WFS_STORAGE_FEE", count: 1 }],
  skipped_today: [{ report_type: "WFS_STORAGE_FEE", count: 1 }],
  running: false, last_run: null, active_jobs: 0, failed_7d: 0, not_ready: [], ...patch,
});
const wrap = (node: ReactNode) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>,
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
beforeEach(() => vi.mocked(backendRequest).mockReset());
afterEach(cleanup);

describe("立即拉取", () => {
  it("没打开、没有店、正在拉、今天都拉过时按钮不能点，并写原因", () => {
    expect(pullBlockedReason(undefined)).toBe("正在读取拉取状态");
    expect(pullBlockedReason(status({ enabled: false }))).toMatch(/还没打开/);
    expect(pullBlockedReason(status({ stores: [] }))).toMatch(/没有能拉的店/);
    expect(pullBlockedReason(status({ running: true }))).toBe("正在拉取，稍等");
    expect(pullBlockedReason(status({ planned: [], skipped_today: [{ report_type: "SETTLEMENT", count: 2 }] }))).toBe("现在没有要新拉的报表（今天已排过 2 份；仓储费上个月已拉过或还没到 3 日）");
    expect(pullBlockedReason(status())).toBeNull();
  });

  it("确认框写店数和报表类型、今天拉过跳过的份数；确认后发一次 POST，不带店和日期", async () => {
    vi.mocked(backendRequest).mockResolvedValue({ data: status({ running: true, started: true }) } as never);
    const done = vi.fn();
    wrap(<PullButton status={status()} onDone={done} />);
    fireEvent.click(screen.getByRole("button", { name: "立即拉取" }));
    expect(await screen.findByText(/HK2612、HK2613/)).toBeTruthy();
    expect(screen.getByText((_, el) => el?.tagName === "SPAN" && /将拉取 2 家店（HK2612、HK2613）：结算报表 2 份、仓储费报表 1 份。/.test(el.textContent ?? ""))).toBeTruthy();
    expect(screen.getByText(/今天已排过的 1 份跳过/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "开始拉取" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    const calls = vi.mocked(backendRequest).mock.calls;
    expect(calls).toHaveLength(1);
    expect(calls[0][0]).toBe("/api/finance/wfs-fees/report-sync");
    expect((calls[0][1] as { method: string; body?: string }).method).toBe("POST");
    expect((calls[0][1] as { body?: string }).body).toBeUndefined();
  });

  it("今天都拉过：按钮置灰，点不开确认框", () => {
    wrap(<PullButton status={status({ planned: [] })} onDone={vi.fn()} />);
    const button = screen.getByRole("button", { name: "立即拉取" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });
});

describe("拉取提示和记录", () => {
  it("线路未就绪、近 7 天失败、最近一次运行失败都提示；点「看拉取记录」带失败筛选", () => {
    const open = vi.fn();
    wrap(<PullAlerts status={status({
      not_ready: [{ store_code: "HK2612", error_code: "WFS_REPORT_ROUTE_SSH_FAILED", since: "2026-12-13T01:00:00Z" }],
      failed_7d: 3,
      last_run: { run_id: "r", status: "failed", trigger_type: "schedule", queued_at: null, finished_at: null, error_code: "WFS_REPORT_ROUTE_NOT_READY", error_message: null },
    })} onOpenRecords={open} />);
    expect(screen.getByText(/店铺子服务器线路未就绪：HK2612/)).toBeTruthy();
    expect(screen.getByText(/份报表拉取失败/)).toBeTruthy();
    expect(screen.getByText(/最近一次拉取运行失败/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "看拉取记录" }));
    expect(open).toHaveBeenCalledWith(["failed", "pii_blocked"]);
  });

  it("一切正常时不显示提示条", () => {
    const { container } = wrap(<PullAlerts status={status()} onOpenRecords={vi.fn()} />);
    expect(container.textContent).toBe("");
  });

  it("记录抽屉按状态筛选查接口，显示状态和中文原因", async () => {
    vi.mocked(backendRequest).mockResolvedValue({ data: { items: [{
      id: "j1", store_code: "HK2612", report_type: "WFS_STORAGE_FEE", period_start: "2026-11-01", period_end: "2026-11-30",
      origin: "manual", requested_by: "7", requested_by_name: "财务甲", status: "failed", walmart_status: "READY", error_code: "WFS_STORAGE_DAYS_MISMATCH",
      warnings: [], file_count: 0, created_at: "2026-12-13T01:00:00Z", updated_at: "2026-12-13T02:00:00Z", finished_at: "2026-12-13T02:00:00Z",
    }], total: 1, page: 1, page_size: 20 } } as never);
    wrap(<PullRecordsDrawer open initialStatus={["failed", "pii_blocked"]} onClose={vi.fn()} />);
    expect(await screen.findByText("仓储费报表天数和账期对不上，没导入，要人看")).toBeTruthy();
    expect(screen.getByText("手动 · 财务甲")).toBeTruthy();
    expect(String(vi.mocked(backendRequest).mock.calls[0][0])).toBe("/api/finance/wfs-fees/report-sync/jobs?status=failed%2Cpii_blocked&page=1&page_size=20");
  });
});
