/** 打包费修改记录（详细版，Rocky 2026-11-05）：每次操作按字段列出 原值 → 新值、原因、操作人和时间。 */
import { Alert, Drawer, Empty, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { useQuery } from "@tanstack/react-query";
import { yuan } from "./packingMaterialsApi";
import { feeStateLabel, getFeeEvents, type FeeAmounts, type FeeEvent, type FeeRow, type FeeState } from "./packingFeeApi";

interface Change { key: string; at: string; actor: string; action: FeeEvent["action"]; field: string; before: string; after: string; reason: string | null; first: boolean; span: number }

const actionLabel = { edit: "修改", approve: "审核通过", return: "退回" } as const;
const actionColor = { edit: "blue", approve: "success", return: "error" } as const;
const fields: [string, string][] = [["state", "审核状态"], ["adjusted_material_fee", "审核后包材费"], ["adjusted_labor_fee", "审核后人工费"], ["note", "备注"]];

const show = (field: string, value: unknown) => {
  if (field === "state") return value === "returned" ? "已退回（功能已取消）" : feeStateLabel[value as FeeState] ?? String(value ?? "—");
  if (field === "adjusted_material_fee" || field === "adjusted_labor_fee") return value === null || value === undefined ? "沿用系统金额" : yuan(String(value));
  return value === null || value === undefined || value === "" ? "—" : String(value);
};

/** One table row per changed field; approve also lists the frozen total. */
function feeChanges(events: FeeEvent[]): Change[] {
  return events.flatMap((e) => {
    const before = e.before ?? {};
    const rows = fields.filter(([k]) => k in e.after && show(k, before[k]) !== show(k, e.after[k]))
      .map(([k, label]) => ({ field: label, before: show(k, before[k]), after: show(k, e.after[k]) }));
    if (e.action === "approve") {
      const frozen = e.after.reviewed as FeeAmounts | undefined;
      rows.push({ field: "冻结金额", before: "—", after: frozen?.total ? `${yuan(frozen.total)}（包材 ${yuan(frozen.material_fee)} · 人工 ${yuan(frozen.labor_fee)}）` : "—" });
    }
    if (!rows.length) rows.push({ field: "—", before: "—", after: "—" });
    return rows.map((r, i) => ({ ...r, key: `${e.id}:${i}`, at: e.created_at, actor: e.actor_name, action: e.action, reason: e.reason, first: i === 0, span: rows.length }));
  });
}

const span = (r: Change) => ({ rowSpan: r.first ? r.span : 0 });
const columns: ColumnsType<Change> = [
  { title: "时间", dataIndex: "at", width: 140, onCell: span, render: (v: string) => dayjs(v).format("YYYY-MM-DD HH:mm") },
  { title: "操作人", dataIndex: "actor", width: 100, onCell: span },
  { title: "操作", dataIndex: "action", width: 90, onCell: span, render: (a: FeeEvent["action"]) => <Tag color={actionColor[a]}>{actionLabel[a]}</Tag> },
  { title: "字段", dataIndex: "field", width: 110 },
  { title: "原值", dataIndex: "before", width: 130 },
  { title: "新值", dataIndex: "after", width: 180 },
  { title: "原因", dataIndex: "reason", onCell: span, render: (v: string | null) => v || "—" },
];

export default function PackingFeeHistory({ row, onClose }: { row: FeeRow; onClose: () => void }) {
  const events = useQuery({ queryKey: ["domestic-packing-fee-events", row.order_id], queryFn: ({ signal }) => getFeeEvents(row.order_id, signal) });
  return <Drawer open title={`修改记录：${row.pk}`} width={960} onClose={onClose}>
    {events.error && <Alert type="error" showIcon message="修改记录加载失败，请稍后重试" />}
    <Table<Change> size="small" bordered rowKey="key" loading={events.isFetching} pagination={false} columns={columns} dataSource={feeChanges(events.data?.data.items ?? [])}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有操作记录" /> }} />
  </Drawer>;
}
