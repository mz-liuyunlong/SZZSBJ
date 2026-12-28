/**
 * 待创建货件单列表：待创建按装箱行展示（Rocky 2026-11-04 第 12–16 条）。
 * 同一打包单的各箱规可独立勾选；已确认创建的每票一行，建成后每个货件一行。
 * 勾选：有「创建 WFS 货件」权限、还有可建箱子的待创建行才能勾；同一次只能勾同一家店铺（Rocky 11-04）。
 * C2b / WM-SSH-02：已创建的行按 download / print 权限下载或打印已就绪箱唛（打印记次数）；
 * 重试不在主表提供（操作级入口在创建记录里）；投递状态与引导只按后端权威字段展示。
 */
import type { BoxRow } from "./pendingBoxRows";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { Button, Checkbox, Pagination, Space, Tag, Tooltip, Typography } from "antd";
import { useState } from "react";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import { REPORT_TABLE_PAGE_SIZE_OPTIONS } from "@/components/report-table/pagination";
import { WalmartItemLink } from "@/components/report-table/cells";
import EmptyState from "@/shared/states/EmptyState";
import { creationError, downloadCreationLabel, printCreationLabel } from "./creationApi";
import {
  deliveryStateText, isDeliveryState, retryBlockText,
  type BoardRow, type DeliveryState, type RowStatus,
} from "./pendingCreationApi";

const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—";
const statusColor: Record<RowStatus, string> = { pending: "default", submitting: "processing", failed: "error", created: "warning", shipped: "success" };
const deliveryColor: Record<DeliveryState, string> = {
  NOT_SENT_PROVEN: "orange", UNRESOLVED: "processing", ACCEPTED: "success", REJECTED: "error",
};

const labelBlocked = (r: BoardRow, verb: string) => {
  if (r.status !== "created" && r.status !== "shipped") return `创建成功、取到箱唛后才能${verb}`;
  if (r.label_state === "FAILED") return "箱唛获取失败，请在「创建记录」里点「补取箱唛」";
  if (r.label_state !== "READY") return "箱唛还在获取中";
  return undefined;
};

/** 主表只展示投递状态与引导，不提供基于旧状态推断的重试入口；重试在创建记录里按操作级校验。 */
const deliveryGuidance = (r: BoardRow): string | undefined => {
  const ticket = r.ticket;
  if (!ticket) return undefined;
  if (!isDeliveryState(ticket.delivery_state)) {
    return r.status === "failed" || r.status === "submitting"
      ? "投递状态未提供，请查看创建记录或人工核实"
      : undefined;
  }
  const state = ticket.delivery_state;
  if (state === "UNRESOLVED") return "结果未决，保持占箱；请等待回查或人工核实";
  if (state === "ACCEPTED") return "Walmart 已接收，禁止重建";
  if (typeof ticket.retry_allowed !== "boolean") return "投递或重试许可未提供，请查看创建记录或人工核实";
  if (state === "NOT_SENT_PROVEN") {
    if (ticket.retry_allowed) return "未发送已证实；可在创建记录按权限重试";
    return ticket.retry_block_code ? `暂不可重试：${retryBlockText(ticket.retry_block_code)}` : "暂不可重试，请查看创建记录或人工核实";
  }
  // REJECTED 一律禁止重试，即使 retry_allowed=true 也不得显示重试引导（批准 PRP §7.2）。
  return ticket.retry_block_code
    ? `Walmart 已明确拒绝，禁止重试；${retryBlockText(ticket.retry_block_code)}`
    : "Walmart 已明确拒绝，禁止重试；请查看创建记录或人工处理";
};

const groupedCell = ({ portion }: BoxRow) => ({
  rowSpan: portion ? (portion.index === 0 ? portion.count : 0) : 1,
});

export default function PendingCreationTable({ onBox, canEdit, rows, total, loading, page, size, error, canSelect, canDownload, canPrint, selected, onSelect, onPageChange, onOpenRecords, onChanged, onMessage }: {
  rows: BoxRow[]; total: number; loading: boolean; page: number; size: number; error?: string;
  onBox: (row: BoxRow, action: "edit" | "split") => void;
  canEdit: boolean;
  canSelect: boolean; canDownload?: boolean; canPrint?: boolean; selected: string[]; onSelect: (ids: string[]) => void;
  onPageChange: (page: number, size: number) => void;
  onOpenRecords: (orderId: string) => void;
  onChanged: () => Promise<unknown>;
  onMessage: (kind: "success" | "error", text: string) => void;
}) {
  const [busy, setBusy] = useState<string>();
  const perform = async (key: string, kind: "download" | "print", action: () => Promise<unknown>, done?: string) => {
    setBusy(key);
    try { await action(); if (done) onMessage("success", done); await onChanged(); }
    catch (e) { onMessage("error", creationError(e, kind)); }
    finally { setBusy(undefined); }
  };
  const first = rows.find((r) => r.pending && selected.includes(r.key));
  const chosenStore = first?.store_id;
  const blockedReason = (r: BoxRow) => {
    if (r.portion && !r.portion.boxes) return "该箱规没有可建箱数";
    if (!r.pending?.available_boxes) return r.pending?.blocked_reasons.length ? "这单被挡住了，原因见状态列" : "没有可建的箱子";
    if (chosenStore !== undefined && r.store_id !== chosenStore && !selected.includes(r.key)) return "一次只能选同一家店铺的打包单";
    if (first && !selected.includes(r.key)) {
      if (first.pending?.order.source_account_ref !== r.pending.order.source_account_ref) return "一次只能选同一来源账号";
      if (first.pending?.business_test !== r.pending.business_test) return "测试单和正式单不能混选";
    }
    return undefined;
  };
  const toggle = (id: string, on: boolean) => onSelect(on ? [...selected, id] : selected.filter((x) => x !== id));
  const columns: ProColumns<BoxRow>[] = [
    ...(canSelect ? [{ title: "选择", width: 64, align: "center" as const, render: (_: unknown, r: BoxRow) => {
      if (!r.pending) return null;
      const reason = blockedReason(r);
      return <Tooltip title={reason}><Checkbox aria-label={`选择${r.pk}${r.portion?.label ?? ""}`} disabled={!!reason} checked={selected.includes(r.key)} onChange={(e) => toggle(r.key, e.target.checked)} /></Tooltip>;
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
    { title: "状态", width: 210, render: (_, r) => {
      const deliveryState = r.ticket && isDeliveryState(r.ticket.delivery_state) ? r.ticket.delivery_state : undefined;
      const guidance = deliveryGuidance(r);
      return <span>
        <Tag color={statusColor[r.status]} bordered={false}>{r.status_label}</Tag>
        {deliveryState && <Tag color={deliveryColor[deliveryState]} bordered={false}>{deliveryStateText[deliveryState]}</Tag>}
        {r.detail && <span className={r.status === "failed" || r.pending?.blocked_reasons.length ? "wfs-create__reason" : "wfs-create__sub"}>{r.detail}</span>}
        {guidance && <span className="wfs-create__sub">{guidance}</span>}
      </span>;
    } },
    { title: "系统打包单", onCell: groupedCell, width: 210, render: (_, r) => <span className="wfs-create__strong">{r.pk}{r.business_test && <Tag color="orange">测试</Tag>}{r.pending?.overdue && <Tag color="red">打包完成 {r.pending.packed_days} 天未建货件</Tag>}{r.ticket && <span className="wfs-create__sub">计划货件 {r.ticket.number}</span>}</span> },
    { title: "单号 / 货件号 · FC", width: 210, render: (_, r) => {
      if (!r.ticket) return "—";
      const platformStatus = r.ticket.shipments?.find((s) => s.shipment_id === r.shipment_id)?.platform_status;
      return <span>
        {r.ticket.inbound_order_id ?? <Typography.Text type="secondary">提交后生成单号</Typography.Text>}
        {r.shipment_id && <span className="wfs-create__sub"><span className="wfs-create__strong">{r.shipment_id}</span> · {r.fc ?? "FC 待返回"} · 平台状态：{platformStatus ?? "—"}</span>}
      </span>;
    } },
    { title: "店铺", onCell: groupedCell, width: 150, render: (_, r) => r.store_name ?? r.store_id ?? "—" },
    { title: "SKU · 品名", onCell: groupedCell, width: 190, render: (_, r) => <span>{r.sku ?? "—"} {r.portion && <Tag bordered={false} color="blue">{r.portion.count} 种箱规</Tag>}<span className="wfs-create__sub">{r.product_name ?? "—"}</span></span> },
    { title: "Item ID / GTIN", onCell: groupedCell, width: 160, render: (_, r) => <span><WalmartItemLink itemId={r.item_id} /><span className="wfs-create__sub">{r.gtin ?? "缺 GTIN"}</span></span> },
    { title: "箱 / 件", width: 100, align: "right", render: (_, r) => r.portion ? `${r.portion.boxes} / ${r.portion.units}` : r.pending ? `${r.pending.available_boxes} / ${r.pending.available_units}` : r.ticket ? `${r.ticket.boxes} / ${r.ticket.units}` : "—" },
    { title: "装箱数据", width: 285, render: (_, r) => {
      const pending = r.pending;
      const lines = pending?.order.box_set?.lines?.filter(line => !r.portion || line.id === r.portion.lineId);
      if (!pending || !lines?.length) return "—";
      const fmt = (n?: string | number | null) => n != null && Number(n) > 0 ? Number(n).toFixed(2) : "—";
      return <div>{lines.map(l => <div key={l.id}>
        <strong>{l.boxes} 箱</strong> · {[l.length_cm, l.width_cm, l.height_cm].map(fmt).join(" × ")} cm
        {pending.selected_by_line?.[l.id] != null && <Tag color="blue">本次 {pending.selected_by_line[l.id] ?? 0} 箱</Tag>}
        {pending.available_by_line?.[l.id] != null && pending.available_by_line[l.id] < l.boxes &&
          <span className="wfs-create__sub">可用 {pending.available_by_line[l.id]} 箱</span>}
        <div className="wfs-create__sub">{l.units_per_box} 件/箱 · {fmt(l.gross_weight_kg)} kg/箱</div>
      </div>)}
      {canEdit && !pending.occupied_boxes && <Button size="small" type="link" onClick={() => onBox(r, "edit")}>修改</Button>}
      {!r.portion && pending.selected_boxes != null && <Tag color="blue">本次 {pending.selected_boxes} 箱 · 余 {pending.available_boxes - pending.selected_boxes} 箱</Tag>}
      </div>;
    } },
    { title: "打包完成 / 确认创建", width: 200, render: (_, r) => {
      if (r.pending) return <span>{r.pending.completed_by_name ?? r.pending.order.box_set?.completed_by ?? "—"}<span className="wfs-create__sub">打包完成 {time(r.pending.order.box_set?.completed_at)}</span></span>;
      return r.ticket ? <span>{r.ticket.created_by_name ?? r.ticket.created_by}<span className="wfs-create__sub">确认创建 {time(r.ticket.created_at)}</span></span> : "—";
    } },
    { title: "操作", width: 240, render: (_, r) => {
      const ticket = r.ticket;
      const downloadBlocked = ticket ? labelBlocked(r, "下载") : undefined;
      const printBlocked = ticket ? labelBlocked(r, "打印") : undefined;
      return <span>
        <Space size={0} wrap>
          {canSelect && r.pending?.available_by_line && (r.portion?.boxes ?? r.pending.available_boxes) > 1 &&
            <Button size="small" type="link" onClick={() => onBox(r, "split")}>拆箱</Button>}
          {ticket && canDownload && <Tooltip title={downloadBlocked}><span><Button type="link" size="small" disabled={!!downloadBlocked || !!busy} loading={busy === `download:${r.key}`} onClick={() => void perform(`download:${r.key}`, "download", () => downloadCreationLabel(ticket.operation_id, r.shipment_id!))}>下载箱唛</Button></span></Tooltip>}
          {ticket && canPrint && <Tooltip title={printBlocked}><span><Button type="link" size="small" disabled={!!printBlocked || !!busy} loading={busy === `print:${r.key}`} onClick={() => void perform(`print:${r.key}`, "print", () => printCreationLabel(ticket.operation_id, r.shipment_id!))}>打印箱唛</Button></span></Tooltip>}
          <Button type="link" size="small" onClick={() => onOpenRecords(r.order_id)}>创建记录</Button>
        </Space>
        {r.print_count > 0 && <span className="wfs-create__sub">箱唛已打印 {r.print_count} 次</span>}
      </span>;
    } },
  ];
  return <ReportTableShell label="待创建货件表格" className="wfs-create__table-shell">
    <ProTable<BoxRow>
      rowKey="key" search={false} options={false} toolBarRender={false} tableAlertRender={false}
      size="small" bordered columns={columns} dataSource={rows} loading={loading}
      scroll={{ x: "max-content", y: "100%" }}
      locale={{ emptyText: <EmptyState title={error ? "数据未加载" : "暂无数据"} description={error ?? "当前条件下没有待创建的打包单或货件"} compact /> }}
      pagination={false}
    />
    <Pagination size="small" align="end" current={page} pageSize={size} total={total}
      showSizeChanger pageSizeOptions={REPORT_TABLE_PAGE_SIZE_OPTIONS}
      showTotal={(n) => `共 ${n} 条记录`}
      onChange={(next, nextSize) => onPageChange(nextSize !== size ? 1 : next, nextSize)} />
  </ReportTableShell>;
}
