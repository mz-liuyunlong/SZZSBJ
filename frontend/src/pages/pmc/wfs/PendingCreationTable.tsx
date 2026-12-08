/**
 * 待创建货件单列表：一行 = 一个打包单 × 一个货件（Rocky 2026-11-04 第 12–16 条）。
 * 还有箱子没建的打包单每单一行（待创建）；已确认创建的每票一行，建成后每个货件一行。
 * 第一期 C2a 只读：勾选和「创建 WFS 货件」在 C2b 打开。
 */
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { Tag, Typography } from "antd";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import { REPORT_TABLE_PAGE_SIZE_OPTIONS } from "@/components/report-table/pagination";
import { WalmartItemLink } from "@/components/report-table/cells";
import EmptyState from "@/shared/states/EmptyState";
import type { BoardRow, RowStatus } from "./pendingCreationApi";

const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—";
const statusColor: Record<RowStatus, string> = { pending: "default", submitting: "processing", failed: "error", created: "success" };

export default function PendingCreationTable({ rows, total, loading, page, size, error, onPageChange }: {
  rows: BoardRow[]; total: number; loading: boolean; page: number; size: number; error?: string;
  onPageChange: (page: number, size: number) => void;
}) {
  const columns: ProColumns<BoardRow>[] = [
    { title: "状态", width: 170, fixed: "left", render: (_, r) => <span><Tag color={statusColor[r.status]} bordered={false}>{r.status_label}</Tag>{r.detail && <span className={r.status === "failed" || r.pending?.blocked_reasons.length ? "wfs-create__reason" : "wfs-create__sub"}>{r.detail}</span>}</span> },
    { title: "系统打包单", width: 210, fixed: "left", render: (_, r) => <span className="wfs-create__strong">{r.pk}{r.business_test && <Tag color="orange">测试</Tag>}{r.pending?.overdue && <Tag color="red">打包完成 {r.pending.packed_days} 天未建货件</Tag>}{r.ticket && <span className="wfs-create__sub">计划货件 {r.ticket.number}</span>}</span> },
    { title: "单号", width: 190, render: (_, r) => r.ticket?.inbound_order_id ?? <Typography.Text type="secondary">{r.ticket ? "提交后生成" : "—"}</Typography.Text> },
    { title: "货件号 · 目的 FC", width: 190, render: (_, r) => r.shipment_id ? <span><span className="wfs-create__strong">{r.shipment_id}</span><Tag bordered={false}>{r.fc ?? "FC 待返回"}</Tag></span> : "—" },
    { title: "店铺", width: 150, render: (_, r) => r.store_name ?? r.store_id ?? "—" },
    { title: "SKU · 品名", width: 190, render: (_, r) => <span>{r.sku ?? "—"}<span className="wfs-create__sub">{r.product_name ?? "—"}</span></span> },
    { title: "Item ID / GTIN", width: 160, render: (_, r) => <span><WalmartItemLink itemId={r.item_id} /><span className="wfs-create__sub">{r.gtin ?? "缺 GTIN"}</span></span> },
    { title: "箱 / 件", width: 100, align: "right", render: (_, r) => r.pending ? `${r.pending.available_boxes} / ${r.pending.available_units}` : r.ticket ? `${r.ticket.boxes} / ${r.ticket.units}` : "—" },
    { title: "打包完成 / 确认创建", width: 190, render: (_, r) => {
      if (r.pending) return <span>{r.pending.order.box_set?.completed_by ?? "—"}<span className="wfs-create__sub">打包完成 {time(r.pending.order.box_set?.completed_at)}</span></span>;
      return r.ticket ? <span>{r.ticket.created_by}<span className="wfs-create__sub">确认创建 {time(r.ticket.created_at)}</span></span> : "—";
    } },
  ];
  return <ReportTableShell label="待创建货件表格" className="wfs-create__table-shell">
    <ProTable<BoardRow>
      rowKey="key" search={false} options={false} toolBarRender={false} tableAlertRender={false}
      size="small" bordered columns={columns} dataSource={rows} loading={loading}
      scroll={{ x: columns.reduce((n, c) => n + Number(c.width ?? 120), 0), y: "100%" }}
      locale={{ emptyText: <EmptyState title={error ? "数据未加载" : "暂无数据"} description={error ?? "当前条件下没有待创建的打包单或货件"} compact /> }}
      pagination={{
        current: page, pageSize: size, total, showSizeChanger: true, pageSizeOptions: REPORT_TABLE_PAGE_SIZE_OPTIONS,
        showTotal: (n) => `共 ${n} 行`,
        onChange: (next, nextSize) => onPageChange(nextSize !== size ? 1 : next, nextSize),
      }}
    />
  </ReportTableShell>;
}
