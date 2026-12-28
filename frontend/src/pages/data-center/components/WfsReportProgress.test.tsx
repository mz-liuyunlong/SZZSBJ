import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { integrationRunDisplayStatus } from "../integrationSyncTaskApi";
import { reportEvents, reportSummary, syncProgress } from "./wfsReportDetails";
import { WfsBatch, WfsProgress } from "./WfsReportProgress";

it("keeps a successful WFS dispatch separate from a confirmed import", () => {
  const run = {
    provider: "walmart", interface_key: "walmartWfsFeeReports",
    status: "succeeded", records_written: 1, error_code: null,
  };
  expect(integrationRunDisplayStatus(run)).toBe("已调度");
  expect(integrationRunDisplayStatus({ ...run, status: "failed" })).toBe("失败");
  expect(integrationRunDisplayStatus({ ...run, interface_key: "other" })).toBe("成功");
});

it.each([
  ["queued", null, "排队中"],
  ["queued", "WFS_REPORT_HTTP_400", "失败待重试"],
  ["queued", "WFS_REPORT_SUBMIT_PENDING_REVIEW", "待核对"],
  ["submitted", null, "等待平台生成"],
  ["queued", "WFS_REPORT_NOT_GENERATED", "生成超时，重新申请中"],
  ["failed", "WFS_REPORT_CANCELLED_BY_USER", "已取消"],
  ["failed", "WFS_REPORT_HTTP_400", "拉取失败"],
  ["empty", null, "空报表"],
  ["imported", null, "已入库"],
  ["pii_blocked", null, "已拦截"],
] as const)("shows %s and %s as %s", (status, error, label) => {
  const html = renderToStaticMarkup(<WfsProgress reports={[{
    store_code: "CN9901", report_type: "WFS_STORAGE_FEE",
    period_start: "2026-11-01", period_end: "2026-11-30",
    status, error_code: error, next_action_at: "2026-12-22T06:05:00Z",
  }]} />);
  expect(html).toContain(label);
  expect(html).toContain("仓储费");
  if (status === "submitted") expect(html).toContain("14:05");
  if (error) expect(html).toContain(error);
  if (status !== "imported") expect(html).not.toContain("已入库");
});

it("shows a ready report separately from platform generation", () => {
  const html = renderToStaticMarkup(<WfsProgress reports={[{
    store_code: "CN9901", report_type: "WFS_STORAGE_FEE",
    period_start: "2026-11-01", period_end: "2026-11-30",
    status: "submitted", download_ready: true, error_code: null, next_action_at: null,
  }]} />);
  expect(html).toContain("待下载");
  expect(html).not.toContain("等待平台生成");
});

it("separates batch counts, zero new rows and pending downloads", () => {
  const imported = {
    store_code: "CN9901", report_type: "SETTLEMENT", period_start: "2026-11-13",
    period_end: "2026-12-27", status: "imported", error_code: null, next_action_at: null,
    submitted_at: "2026-12-28T00:00:00Z", finished_at: "2026-12-28T01:31:00Z",
    rows_new: 0, rows_duplicate: 517,
  };
  const rows = [imported, { ...imported, store_code: "HK9902", status: "submitted",
    download_ready: true, finished_at: null, rows_new: null, rows_duplicate: null }];
  expect(syncProgress(rows)).toBe("进行中");
  expect(syncProgress([imported])).toBe("已完成");
  expect(syncProgress([{ ...imported, status: "empty" }])).toBe("已完成");
  expect(syncProgress([...rows, { ...imported, status: "failed" }])).toBe("需关注");
  expect(syncProgress([])).toBe("已调度");
  expect(reportSummary(rows)).toContain("2 家店 · 2 份报表");
  expect(reportSummary(rows)).toContain("待下载 1");
  expect(reportSummary([imported, { ...imported, report_type: "WFS_STORAGE_FEE" }]))
    .toContain("1 家店 · 2 份报表");
  const html = renderToStaticMarkup(<WfsBatch rows={rows} />);
  for (const text of ["CN9901", "HK9902", "0 / 517", "— / —", "09:31", "待下载"])
    expect(html).toContain(text);
  expect(reportEvents(rows).map(e => e.label)).toEqual([
    "CN9901 · 结算 · 已提交", "HK9902 · 结算 · 已提交", "CN9901 · 结算 · 已入库",
  ]);
});
