/**
 * 待创建货件单列表：一行 = 一个打包单 × 一个货件（Rocky 2026-11-04 第 12–16 条）。
 * 还有箱子没建的打包单每单一行（待创建）；已确认创建的每票一行，建成后每个货件一行。
 * 勾选：有「创建 WFS 货件」权限、还有可建箱子的待创建行才能勾；同一次只能勾同一家店铺（Rocky 11-04）。
 * C2b：已创建的行可打印箱唛（记打印次数）；失败的行可重试；每行可看创建记录。
 */
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { Button, Checkbox, Space, Tag, Tooltip, Typography } from "antd";
import { useState } from "react";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import { REPORT_TABLE_PAGE_SIZE_OPTIONS } from "@/components/report-table/pagination";
import { WalmartItemLink } from "@/components/report-table/cells";
import EmptyState from "@/shared/states/EmptyState";
import { creationError, printCreationLabel, recoverCreation } from "./creationApi";
import type { BoardRow, RowStatus } from "./pendingCreationApi";

const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—";
const statusColor: Record<RowStatus, string> = { pending: "default", submitting: "processing", failed: "error", created: "warning", shipped: "success" };

const printBlocked = (r: BoardRow) => {
  if (r.status !== "created" && r.status !== "shipped") return "创建成功、取到箱唛后才能打印";
  if (r.label_state === "FAILED") return "箱唛获取失败，请在「创建记录」里点「补取箱唛」";
  if (r.label_state !== "READY") return "箱唛还在获取中";
  return undefined;
};

export default function PendingCreationTable({ rows, total, loading, page, size, error, canSelect, canRetry, canPrint, selected, onSelect, onPageChange, onOpenRecords, onChanged, onMessage }: {
  rows: BoardRow[]; total: number; loading: boolean; page: number; size: number; error?: string;
  canSelect: boolean; canRetry?: boolean; canPrint?: boolean; selected: string[]; onSelect: (ids: string[]) => void;
  onPageChange: (page: number, size: number) => void;
  onOpenRecords: (orderId: string) => void;
  onChanged: () => Promise<unknown>;
  onMessage: (kind: "success" | "error", text: string) => void;
}) {
  const [busy, setBusy] = useState<string>();
  const perform = async (key: string, action: () => Promise<unknown>, done?: string) => {
    setBusy(key);
    try { await action(); if (done) onMessage("success", done); await onChanged(); }
    catch (e) { onMessage("error", creationError(e)); }
    finally { setBusy(undefined); }
  };
  const chosenStore = rows.find((r) => r.pending && selected.includes(r.order_id))?.store_id;
  const blockedReason = (r: BoardRow) => {
    if (!r.pending?.available_boxes) return r.pending?.blocked_reasons.length ? "这单被挡住了，原因见状态列" : "没有可建的箱子";
    if (chosenStore !== undefined && r.store_id !== chosenStore && !selected.includes(r.order_id)) return "一次只能选同一家店铺的打包单";
    return undefined;
  };
  const toggle = (id: string, on: boolean) => onSelect(on ? [...selected, id] : selected.filter((x) => x !== id));
  const columns: ProColumns<BoardRow>[] = [
    ...(canSelect ? [{ title: "选择", width: 64, align: "center" as const, render: (_: unknown, r: BoardRow) => {
      if (!r.pending) return null;
      const reason = blockedReason(r);
      return <Tooltip title={reason}><Checkbox aria-label={`选择${r.pk}`} disabled={!!reason} checked={selected.includes(r.order_id)} onChange={(e) => toggle(r.order_id, e.target.checked)} /></Tooltip>;
    } }] : []),
    { title: "领星发货", width: 240, render: (_, r) => r.shipping ? <div>
      {r.shipping.message}
      {r.shipping.last_seen_at && <span className="wfs-create__sub">货件同步 {time(r.shipping.last_seen_at)}</span>}
      {r.shipping.dispatches.map((d) => <div key={d.code}>
        <strong>{d.code}</strong> · {d.status ?? "状态未知"}
        {d.shipped_at && <span className="wfs-create__sub">发货 {time(d.shipped_at)}</span>}
        {d.provider_id && <span className="wfs-create__sub">物流商编号 {d.provider_id}</span>}
        {d.numbers.length > 0 && <span className="wfs-create__sub">运单 {d.numbers.join(" / ")}</span>}
        <span className="wfs-create__sub">发货单同步 {time(d.last_seen_at)}</span>
      </div>)}
    </div> : "—" },
    { title: "状态", width: 170, render: (_, r) => <span><Tag color={statusColor[r.status]} bordered={false}>{r.status_label}</Tag>{r.detail && <span className={r.status === "failed" || r.pending?.blocked_reasons.length ? "wfs-create__reason" : "wfs-create__sub"}>{r.detail}</span>}</span> },
    { title: "系统打包单", width: 210, render: (_, r) => <span className="wfs-create__strong">{r.pk}{r.business_test && <Tag color="orange">测试</Tag>}{r.pending?.overdue && <Tag color="red">打包完成 {r.pending.packed_days} 天未建货件</Tag>}{r.ticket && <span className="wfs-create__sub">计划货件 {r.ticket.number}</span>}</span> },
    { title: "单号 / 货件号 · FC", width: 210, render: (_, r) => {
      if (!r.ticket) return "—";
      return <span>
        {r.ticket.inbound_order_id ?? <Typography.Text type="secondary">提交后生成单号</Typography.Text>}
        {r.shipment_id && <span className="wfs-create__sub"><span className="wfs-create__strong">{r.shipment_id}</span> · {r.fc ?? "FC 待返回"}</span>}
      </span>;
    } },
    { title: "店铺", width: 150, render: (_, r) => r.store_name ?? r.store_id ?? "—" },
    { title: "SKU · 品名", width: 190, render: (_, r) => <span>{r.sku ?? "—"}<span className="wfs-create__sub">{r.product_name ?? "—"}</span></span> },
    { title: "Item ID / GTIN", width: 160, render: (_, r) => <span><WalmartItemLink itemId={r.item_id} /><span className="wfs-create__sub">{r.gtin ?? "缺 GTIN"}</span></span> },
    { title: "箱 / 件", width: 100, align: "right", render: (_, r) => r.pending ? `${r.pending.available_boxes} / ${r.pending.available_units}` : r.ticket ? `${r.ticket.boxes} / ${r.ticket.units}` : "—" },
    { title: "打包完成 / 确认创建", width: 200, render: (_, r) => {
      if (r.pending) return <span>{r.pending.completed_by_name ?? r.pending.order.box_set?.completed_by ?? "—"}<span className="wfs-create__sub">打包完成 {time(r.pending.order.box_set?.completed_at)}</span></span>;
      return r.ticket ? <span>{r.ticket.created_by_name ?? r.ticket.created_by}<span className="wfs-create__sub">确认创建 {time(r.ticket.created_at)}</span></span> : "—";
    } },
    { title: "操作", width: 200, render: (_, r) => {
      const ticket = r.ticket;
      const blocked = ticket ? printBlocked(r) : undefined;
      return <span>
        <Space size={0} wrap>
          {ticket && canPrint && <Tooltip title={blocked}><span><Button type="link" size="small" disabled={!!blocked || !!busy} loading={busy === `print:${r.key}`} onClick={() => void perform(`print:${r.key}`, () => printCreationLabel(ticket.operation_id, r.shipment_id!))}>打印箱唛</Button></span></Tooltip>}
          {r.status === "failed" && canRetry && ticket && <Button type="link" size="small" disabled={!!busy} loading={busy === `retry:${r.key}`} onClick={() => void perform(`retry:${r.key}`, () => recoverCreation(ticket.operation_id, "retry"), "已重新提交")}>重试</Button>}
          <Button type="link" size="small" onClick={() => onOpenRecords(r.order_id)}>创建记录</Button>
        </Space>
        {r.print_count > 0 && <span className="wfs-create__sub">箱唛已打印 {r.print_count} 次</span>}
      </span>;
    } },
  ];
  return <ReportTableShell label="待创建货件表格" className="wfs-create__table-shell">
    <ProTable<BoardRow>
      rowKey="key" search={false} options={false} toolBarRender={false} tableAlertRender={false}
      size="small" bordered columns={columns} dataSource={rows} loading={loading}
      scroll={{ x: "max-content", y: "100%" }}
      locale={{ emptyText: <EmptyState title={error ? "数据未加载" : "暂无数据"} description={error ?? "当前条件下没有待创建的打包单或货件"} compact /> }}
      pagination={{
        current: page, pageSize: size, total, showSizeChanger: true, pageSizeOptions: REPORT_TABLE_PAGE_SIZE_OPTIONS,
        showTotal: (n) => `共 ${n} 行`,
        onChange: (next, nextSize) => onPageChange(nextSize !== size ? 1 : next, nextSize),
      }}
    />
  </ReportTableShell>;
}
