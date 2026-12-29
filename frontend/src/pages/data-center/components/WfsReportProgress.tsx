import { Table, Tag, Tooltip } from "antd";
import type { WfsReportProgress } from "../syncTaskTypes";
import { names, NOT_ENROLLED_TEXT, reportState, reviewNotEnrolled, stamp } from "./wfsReportDetails";

export function WfsProgress({ reports, compact = false }: {
  reports: WfsReportProgress[]; compact?: boolean;
}) {
  const rows = reports.map((r) => {
    const state = reportState(r);
    const notEnrolled = reviewNotEnrolled(r);
    const checkAt = r.next_action_at && r.status === "submitted" && !r.download_ready && !r.error_code
      ? new Date(r.next_action_at) : null;
    return <div key={[r.store_code, r.report_type, r.period_start, r.period_end].join("/")}>
      {r.store_code} · {names[r.report_type] ?? r.report_type} · {r.period_start} ～ {r.period_end}{" "}
      <Tag color={state.color}>{state.label}</Tag>{notEnrolled ? NOT_ENROLLED_TEXT : r.error_code}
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

export function WfsBatch({ rows }: { rows: WfsReportProgress[] }) {
  const type = rows[0]?.report_type;
  const sameType = type && rows.every(row => row.report_type === type);
  return <Table<WfsReportProgress> size="small" pagination={false} scroll={{ x: 785, y: "min(440px, 50vh)" }}
    dataSource={rows} rowKey={r => [r.store_code, r.report_type, r.period_start, r.period_end].join("/")}
    columns={[
      { title: "店铺", dataIndex: "store_code", width: 82 },
      { title: sameType ? `${names[type] ?? type}报表范围` : "报表范围", width: 204,
        render: (_, r) => <>{!sameType && <div>{names[r.report_type] ?? r.report_type}</div>}
          {r.period_start} ～ {r.period_end}</> },
      { title: "当前进度", width: 150, render: (_, r) => <>
        <Tag color={reportState(r).color}>{reportState(r).label}</Tag>
        {r.error_code && <div style={{ overflowWrap: "anywhere" }}>{reviewNotEnrolled(r) ? NOT_ENROLLED_TEXT : r.error_code}</div>}
      </> },
      { title: "提交时间", width: 110, render: (_, r) => stamp(r.submitted_at) },
      { title: "完成 / 下次计划", width: 128, render: (_, r) => r.finished_at
        ? stamp(r.finished_at) : r.next_action_at ? `计划 ${stamp(r.next_action_at)}` : "—" },
      { title: "新增 / 重复行", width: 108, align: "right", render: (_, r) =>
        `${r.rows_new ?? "—"} / ${r.rows_duplicate ?? "—"}` },
    ]} />;
}
