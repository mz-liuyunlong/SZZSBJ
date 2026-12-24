import { Tag, Tooltip } from "antd";
import type { WfsReportProgress } from "../syncTaskTypes";

const names: Record<string, string> = {
  SETTLEMENT: "结算", WFS_STORAGE_FEE: "仓储费", REVIEW_ACCELERATOR: "评价报名",
};

function reportState(report: WfsReportProgress) {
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

export function WfsProgress({ reports, compact = false }: {
  reports: WfsReportProgress[]; compact?: boolean;
}) {
  const rows = reports.map((r) => {
    const state = reportState(r);
    const checkAt = r.next_action_at && r.status === "submitted" && !r.download_ready && !r.error_code
      ? new Date(r.next_action_at) : null;
    return <div key={[r.store_code, r.report_type, r.period_start, r.period_end].join("/")}>
      {r.store_code} · {names[r.report_type] ?? r.report_type} · {r.period_start} ～ {r.period_end}{" "}
      <Tag color={state.color}>{state.label}</Tag>{r.error_code}
      {checkAt && Number.isFinite(checkAt.getTime()) && (
        <span> 计划复查 {checkAt.toLocaleString("zh-CN", {
          timeZone: "Asia/Taipei", month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit", hour12: false,
        })}</span>
      )}
    </div>;
  });
  if (!compact) return <>{rows}</>;
  const counts = new Map<string, { color: string; count: number }>();
  for (const r of reports) {
    const { label, color } = reportState(r);
    counts.set(label, { color, count: (counts.get(label)?.count ?? 0) + 1 });
  }
  return <Tooltip title={<>{rows}</>} styles={{ root: { maxWidth: 540 } }}>
    <span>{Array.from(counts, ([label, { count, color }]) =>
      <Tag key={label} color={color}>{label} {count}</Tag>)}</span>
  </Tooltip>;
}
