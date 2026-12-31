// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import { PullAlerts, PullButton, PullRecordsDrawer } from "./ReportSync";
import { pullBlockedReason, type ApiReportJob, type ApiReportSyncStatus } from "./wfsFeesApi";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));

const status = (patch: Partial<ApiReportSyncStatus> = {}): ApiReportSyncStatus => ({
  enabled: true, schedule_enabled: true, unfinished: 0, stores: ["HK2612", "HK2613"],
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
    expect(pullBlockedReason(status({ planned: [], skipped_today: [{ report_type: "SETTLEMENT", count: 2 }] }))).toBe("现在没有要新拉的报表，也没有未完成的任务（今天已排过 2 份；仓储费暂时没有可自动补拉的日期）");
    // 没有新排的、但还有未完成的任务：照样能点，用来推进（终审 P1）
    expect(pullBlockedReason(status({ planned: [], unfinished: 3 }))).toBeNull();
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

  it("没有新排的、还有未完成任务、定时没开：确认框写继续推进几个，并提示隔几分钟再点", async () => {
    vi.mocked(backendRequest).mockResolvedValue({ data: status({ running: true, started: true }) } as never);
    wrap(<PullButton status={status({ planned: [], unfinished: 3, schedule_enabled: false })} onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "立即拉取" }));
    expect(await screen.findByText(/继续推进/)).toBeTruthy();
    expect(screen.queryByText(/将拉取/)).toBeNull();
    expect(screen.getByText(/定向补拉会自动跟进/)).toBeTruthy();
  });

  it("定时开着：确认框写系统自动完成", async () => {
    wrap(<PullButton status={status()} onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "立即拉取" }));
    expect(await screen.findByText(/点一次，系统自动完成/)).toBeTruthy();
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
    expect(screen.getByText(/店铺公共网关未就绪：HK2612/)).toBeTruthy();
    expect(screen.getByText(/份报表拉取失败/)).toBeTruthy();
    expect(screen.getByText(/最近一次拉取运行失败/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "看拉取记录" }));
    expect(open).toHaveBeenCalledWith(["failed", "pii_blocked"]);
  });

  it("定时没开还有未完成任务：提示条写隔几分钟再点", () => {
    wrap(<PullAlerts status={status({ schedule_enabled: false, unfinished: 2 })} onOpenRecords={vi.fn()} />);
    expect(screen.getByText("还有 2 个任务没完成")).toBeTruthy();
    expect(screen.getByText(/请隔几分钟再点/)).toBeTruthy();
  });

  it("一切正常时不显示提示条", () => {
    const { container } = wrap(<PullAlerts status={status()} onOpenRecords={vi.fn()} />);
    expect(container.textContent).toBe("");
  });

  it("手动取消显示为已取消", async () => {
    vi.mocked(backendRequest).mockResolvedValue({ data: { items: [{
      id: "cancel", store_code: "CN2501", report_type: "WFS_STORAGE_FEE", period_start: "2026-11-01", period_end: "2026-11-30",
      origin: "manual", status: "failed", error_code: "WFS_REPORT_CANCELLED_BY_USER", warnings: [], file_count: 0,
    }], total: 1, page: 1, page_size: 20 } } as never);
    wrap(<PullRecordsDrawer open onClose={vi.fn()} />);
    expect(await screen.findByText("已取消")).toBeTruthy();
    expect(screen.getByText(/按原范围重新预览/)).toBeTruthy();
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


describe("拉取记录按店铺筛选（终审 P2）", () => {
  it("选店后按店铺代码查接口", async () => {
    vi.mocked(backendRequest).mockResolvedValue({ data: { items: [], total: 0, page: 1, page_size: 20 } } as never);
    wrap(<PullRecordsDrawer open stores={["HK2612", "HK2613"]} onClose={vi.fn()} />);
    await waitFor(() => expect(vi.mocked(backendRequest)).toHaveBeenCalled());
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "店铺" }));
    // antd 下拉里同一个选项有两个节点（无障碍列表 + 可见的选项），点可见的那个
    fireEvent.click((await screen.findAllByText("HK2613")).at(-1)!);
    await waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([url]) => String(url).includes("store_code=HK2613"))).toBe(true));
  });
});

describe("评论加速器未开通记录展示", () => {
  const job = (patch: Partial<ApiReportJob> = {}): ApiReportJob => ({
    id: "j1", store_code: "HK2612", report_type: "REVIEW_ACCELERATOR", period_start: "2026-11-01", period_end: "2026-11-30",
    origin: "schedule", requested_by: "system", status: "empty", walmart_status: "READY", error_code: null, warnings: [], file_count: 0,
    created_at: "2026-12-13T01:00:00Z", updated_at: "2026-12-13T02:00:00Z", finished_at: "2026-12-13T02:00:00Z", ...patch,
  });
  const renderJobs = async (items: ApiReportJob[]) => {
    vi.mocked(backendRequest).mockResolvedValue({ data: { items, total: items.length, page: 1, page_size: 20 } } as never);
    const rendered = wrap(<PullRecordsDrawer open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getAllByText("HK2612")).toHaveLength(items.length));
    return rendered;
  };

  it("三项命中显示未开通和中文说明，不显示为空报告、失败或原始码", async () => {
    const { container } = await renderJobs([job({ error_code: "WFS_REVIEW_SELLER_NOT_ENROLLED" })]);
    expect(screen.getByText("未开通")).toBeTruthy();
    expect(screen.getByText("该店铺尚未开通评论加速器，满 7 天后系统将按排期自动复查。")).toBeTruthy();
    expect(screen.queryByText("空报告")).toBeNull();
    expect(screen.queryByText("失败")).toBeNull();
    expect(container.innerHTML).not.toContain("WFS_REVIEW_SELLER_NOT_ENROLLED");
  });

  it("普通空报告仍显示空报告；类型、状态、错误码缺一时不判未开通", async () => {
    await renderJobs([
      job({ id: "plain-empty", error_code: null }),
      job({ id: "other-type", report_type: "SETTLEMENT", error_code: "WFS_REVIEW_SELLER_NOT_ENROLLED" }),
      job({ id: "other-status", status: "failed", error_code: "WFS_REVIEW_SELLER_NOT_ENROLLED" }),
      job({ id: "other-code", error_code: "WFS_REPORT_HTTP_400" }),
    ]);
    expect(screen.queryByText("未开通")).toBeNull();
    expect(screen.queryByText("该店铺尚未开通评论加速器，满 7 天后系统将按排期自动复查。")).toBeNull();
    expect(screen.getAllByText("空报告")).toHaveLength(3);
    expect(screen.getAllByText("失败")).toHaveLength(1);
    expect(screen.getAllByText("WFS_REPORT_HTTP_400")).toHaveLength(1);
    expect(screen.getByText("—")).toBeTruthy();
  });
});
