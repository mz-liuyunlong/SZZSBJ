import type { WfsReportProgress } from "../syncTaskTypes";

export const names: Record<string, string> = {
  SETTLEMENT: "结算", WFS_STORAGE_FEE: "仓储费", REVIEW_ACCELERATOR: "评价报名",
};

const NOT_ENROLLED_CODE = "WFS_REVIEW_SELLER_NOT_ENROLLED";
export const NOT_ENROLLED_TEXT = "该店铺尚未开通评论加速器，满 7 天后系统将按排期自动复查。";

/** 评论加速器专用原因：类型、状态、错误码三项同时命中才算未开通，其他报表同状态不受影响。 */
export const reviewNotEnrolled = (report: WfsReportProgress) =>
  report.report_type === "REVIEW_ACCELERATOR" && report.status === "empty" && report.error_code === NOT_ENROLLED_CODE;

export function reportState(report: WfsReportProgress) {
  if (reviewNotEnrolled(report)) return { label: "未开通", color: "warning" };
  if (report.status === "imported") return { label: "已入库", color: "success" };
  if (report.status === "empty") return { label: "空报表", color: "default" };
  if (report.status === "pii_blocked") return { label: "已拦截", color: "error" };
  if (report.status === "failed" && report.error_code === "WFS_REPORT_CANCELLED_BY_USER")
    return { label: "已取消", color: "default" };
  if (report.status === "failed") return { label: "拉取失败", color: "error" };
  if (report.error_code?.includes("PENDING_REVIEW")) return { label: "待核对", color: "warning" };
  if (report.error_code === "WFS_REPORT_PAUSED") return { label: "已暂停", color: "warning" };
  if (report.status === "queued" && report.error_code === "WFS_REPORT_NOT_GENERATED")
    return { label: "生成超时，重新申请中", color: "warning" };
  if (report.error_code) return { label: "失败待重试", color: "warning" };
  if (report.status === "submitted") return { label: report.download_ready ? "待下载" : "等待平台生成", color: "processing" };
  if (report.status === "queued") return { label: "排队中", color: "blue" };
  return { label: "状态待核对", color: "default" };
}

export function reportSummary(rows: WfsReportProgress[]) {
  const counts = new Map<string, number>();
  for (const row of rows) {
    const label = reportState(row).label;
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [`${new Set(rows.map(r => r.store_code)).size} 家店 · ${rows.length} 份报表`,
    ...Array.from(counts, ([name, count]) => `${name} ${count}`)].join("  /  ");
}

export function stamp(value?: string | null) {
  if (!value || !Number.isFinite(Date.parse(value))) return "—";
  return new Date(value).toLocaleString("zh-CN", {
    timeZone: "Asia/Taipei", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

export function reportEvents(rows: WfsReportProgress[]) {
  return rows.flatMap(r => [
    { time: r.submitted_at, label: "已提交" },
    { time: r.finished_at, label: reportState(r).label },
  ].flatMap(({ time, label }) => time ? [{
    key: [r.store_code, r.report_type, r.period_start, r.period_end, label, time].join("/"),
    label: `${r.store_code} · ${names[r.report_type] ?? r.report_type} · ${label}`,
    children: `${stamp(time)} · ${r.period_start} ～ ${r.period_end}`,
    at: Date.parse(time),
  }] : [])).sort((a, b) => a.at - b.at);
}

export function syncProgress(rows: WfsReportProgress[] = []) {
  if (!rows.length) return "已调度";
  if (rows.some(r => ["failed", "pii_blocked"].includes(r.status)
      || r.error_code?.includes("PENDING_REVIEW") || r.error_code === "WFS_REPORT_PAUSED"))
    return "需关注";
  if (rows.some(r => ["queued", "submitted"].includes(r.status))) return "进行中";
  return rows.every(r => ["imported", "empty"].includes(r.status)) ? "已完成" : "需关注";
}
