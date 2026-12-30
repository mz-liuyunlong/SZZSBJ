import { arrivalSourceText, typeText } from "./shipmentBoardApi";
import { DestinationTags } from "./DestinationTags";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { Button, Pagination, Space, Tag, Tooltip } from "antd";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import { REPORT_TABLE_PAGE_SIZE_OPTIONS } from "@/components/report-table/pagination";
import EmptyState from "@/shared/states/EmptyState";
import { cancelled, cancelling, ready, platformStatus, dispatchGroup, dispatchText, labelName, time, typeName } from "./createdShipmentsApi";
import type { BoardRow } from "./pendingCreationApi";

type Props = {
  rows: BoardRow[]; total: number; loading: boolean; error?: string; busy: boolean;
  page: number; size: number; onPage: (page: number, size: number) => void;
  selected: string[]; select: (ids: string[]) => void;
  onTrack?: (record: { store: string; shipment: string }) => void;
  cancel?: (row: BoardRow) => void;
  refreshStatus?: (row: BoardRow) => void;
  may: (action: string) => boolean; open: (row: BoardRow) => void;
  file: (rows: BoardRow[], action: "download" | "print") => void;
};

function groupRows(rows: BoardRow[]) {
  const groups = new Map<string, BoardRow[]>();
  for (const row of rows) {
    const group = groups.get(row.order_id) ?? [];
    group.push(row);
    groups.set(row.order_id, group);
  }
  return Array.from(groups.values()).flatMap(group => {
    const sum = (key: "shipment_boxes" | "shipment_units") => group.every(r => r[key] != null)
      ? group.reduce((n, r) => n + (r[key] ?? 0), 0) : "—";
    const warehouses = new Set(group.map(r => r.fc).filter(Boolean)).size;
    const summary = group.length < (group[0].group_count ?? 1) ? `当前 ${group.length} / ${group[0].group_count} 条`
      : warehouses > 1 ? `分至 ${warehouses} 个仓` : `${group.length} 个货件`;
    const uniform = group.every(r => r.shipment_type === group[0].shipment_type);
    return group.map((r, index) => ({ ...r, span: index ? 0 : group.length, summary,
      uniform, groupTotal: `合计 ${sum("shipment_boxes")} 箱 / ${sum("shipment_units")} 件` }));
  });
}
type Row = ReturnType<typeof groupRows>[number];
const merge = (r: Row) => ({ rowSpan: r.span });
const sub = (text: string) => <span className="wfs-create__sub">{text}</span>;

export default function CreatedShipmentsTable(p: Props) {
  const canSelect = p.may("download") || p.may("print");
  const trackingColumns: ProColumns<Row>[] = p.onTrack ? [
    { title: "到仓日 / 预计可售", width: 165, render: (_, r) => {
      const t = r.tracking;
      if (cancelled(r)) return "已取消";
      if (!t) return "进度待同步";
      return <><Tooltip title={arrivalSourceText[t.arrival_source] ?? t.arrival_source}>{t.arrival_date ?? "—"}</Tooltip>
        {t.in_transit && <Tag color="blue">在途</Tag>}{sub(t.listing_unknown ? "上架未知" : t.earliest_saleable_date ?? "—")}</>;
    } },
    { title: "实发 / 已收 / 上架", width: 158, render: (_, r) => {
      const t = r.tracking;
      return t ? <>{t.shipped_qty_missing ? "—" : t.shipped_qty} / {t.received_qty_missing ? "—" : t.received_qty} / {t.listing_unknown ? "—" : t.listed_qty}
        {sub(typeText[t.shipment_type] + (t.damaged_qty ? " · 破损 " + t.damaged_qty : ""))}</> : "—";
    } },
  ] : [];
  const columns: ProColumns<Row>[] = [
    { title: "来源 / 系统打包单", width: 172, onCell: merge, render: (_, r) => <>
      {r.source === "lingxing" ? <><Tag color="cyan">领星历史</Tag>{r.pk && sub(r.pk)}</> : <strong>{r.pk}</strong>}{r.business_test && <Tag color="orange">测试</Tag>}
      {r.uniform && sub(typeName(r))}
      {(r.group_count ?? 1) > 1 && <Tag color="blue" bordered={false}>{r.summary}</Tag>}
      {r.span > 1 && sub(r.groupTotal)}
    </> },
    { title: "店铺", width: 146, onCell: merge, render: (_, r) => r.store_name ?? r.store_id ?? "—" },
    { title: "SKU · 品名", width: 174, onCell: merge, render: (_, r) => <>{r.source === "lingxing" ? <>
        {r.history_items?.[0]?.sku || r.history_items?.[0]?.msku || "—"}
        {(r.history_items?.length ?? 0) > 1 && <Tag>共 {r.history_items?.length} 项</Tag>}
        {sub(r.history_items?.[0]?.product_name ?? "—")}
      </> : <>{r.sku}{sub(r.product_name ?? "—")}</>}</> },
    { title: "Walmart 货件号", width: 162, render: (_, r) => <>
      <Button type="link" size="small" onClick={() => p.open(r)}>{r.shipment_id ?? "待返回"}</Button>
      {r.tracking?.inbound_order_id && sub(r.tracking.inbound_order_id)}
      {!r.uniform && sub(typeName(r))}{sub(time(r.sort_at))}
    </> },
    { title: "平台状态", width: 130, render: (_, r) => <Space direction="vertical" size={0}>
      <Tag color={cancelled(r) ? "red" : "default"}>{platformStatus(r) || "待返回"}</Tag>
      {r.ticket?.cancellation === "requested" && <Tag>取消待处理</Tag>}
      {r.ticket?.cancellation === "verifying" && <Tag>取消待核验</Tag>}
      {r.ticket?.cancellation === "blocked" && <Tag>不符合取消条件</Tag>}
      {r.ticket?.inbound_order_id && !!r.ticket.shipments?.length && !r.ticket.cancellation && !cancelled(r)
        && r.source !== "lingxing" && p.may("cancel") && p.cancel &&
        <Button size="small" danger type="link" disabled={p.busy} onClick={() => p.cancel?.(r)}>取消整单</Button>}
      {r.ticket && r.source !== "lingxing" && p.may("reconcile") && p.refreshStatus &&
        <Button size="small" type="link" disabled={p.busy} onClick={() => p.refreshStatus?.(r)}>刷新状态</Button>}
    </Space> },
    { title: "目的仓 FC", width: 232, render: (_, r) => <>{r.fc ?? "—"}<div><DestinationTags info={r.destination_info} /></div></> },
    ...trackingColumns,
    { title: "箱数 / 件数", width: 133, render: (_, r) => <>
      <strong>{r.shipment_boxes ?? "—"}</strong> 箱 / {r.shipment_units ?? "—"} 件
      {r.source === "lingxing" ? sub("申报件数") : (r.shipment_boxes == null || r.shipment_units == null) && sub("待核实")}
    </> },
    { title: "箱唛状态", width: 120, render: (_, r) => <>
      <Tag color={r.source === "lingxing" ? "default" : r.label_state === "FAILED" ? "red" : r.print_count ? "green" : "gold"}>{labelName(r)}</Tag>
      {r.print_count > 0 && sub(`打印 ${r.print_count} 次`)}
    </> },
    { title: "领星发货单 / 运单号", width: 200, render: (_, r) => r.shipping?.dispatches.length
      ? r.shipping.dispatches.map(d => <Tooltip key={d.code} title={<>
          <div>{d.status ?? "状态未知"}</div>
          <div>物流商编号 {d.provider_id ?? "—"}</div>
          <div>货件同步 {time(r.shipping?.last_seen_at)}</div>
          <div>发货单同步 {time(d.last_seen_at)}</div>
        </>}><div>{d.code}{sub(d.numbers.join("、") || "暂无运单号")}</div></Tooltip>)
      : sub(r.shipping?.message ?? "等待领星同步") },
    { title: "发货状态", width: 162, render: (_, r) => <>
      <Tag color={{ unlinked: "gold", linked: "blue", shipped: "green" }[dispatchGroup(r)]}>{dispatchText(r)}</Tag>
      {r.shipping?.dispatches.map(d => d.shipped_at && <div key={d.code}>{sub(time(d.shipped_at) + " 发货")}</div>)}
    </> },
    { title: "操作", fixed: "right", width: 193, render: (_, r) => <Space size={0} wrap>
      <Button type="link" size="small" disabled={p.busy} onClick={() => p.open(r)}>详情</Button>
      {p.onTrack && r.tracking && r.store_id && r.shipment_id && <Button type="link" size="small"
        onClick={() => p.onTrack?.({ store: r.store_id!, shipment: r.shipment_id! })}>入仓明细</Button>}
      {!cancelled(r) && !cancelling(r) && r.source !== "lingxing" && r.label_state === "FAILED" && p.may("labels") &&
        <Button type="link" size="small" disabled={p.busy} onClick={() => p.open(r)}>补取箱唛</Button>}
      {ready(r) && p.may("download") && <Button size="small" type="link" disabled={p.busy} onClick={() => p.file([r], "download")}>下载箱唛</Button>}
      {ready(r) && p.may("print") && <Button size="small" type="link" disabled={p.busy} onClick={() => p.file([r], "print")}>打印</Button>}
    </Space> },
  ];
  return <ReportTableShell label="已创建货件表格" className="wfs-create__table-shell">
    <ProTable<Row> rowKey="key" columns={columns} search={false} options={false} toolBarRender={false}
      tableAlertRender={false} pagination={false} size="small" bordered scroll={{ x: p.onTrack ? 2150 : 1750, y: "100%" }}
      loading={p.loading} dataSource={groupRows(p.rows)}
      rowSelection={canSelect ? { selectedRowKeys: p.selected, onChange: keys => p.select(keys.map(String)),
        getCheckboxProps: r => ({ disabled: p.busy || !ready(r), "aria-label": "选择货件" + r.shipment_id }) } : false}
      locale={{ emptyText: <EmptyState compact title={p.error ? "数据未加载" : "暂无货件"} description={p.error ?? "当前筛选条件下没有已创建货件"} /> }} />
    <Pagination size="small" align="end" current={p.page} pageSize={p.size} total={p.total} showSizeChanger
      pageSizeOptions={["20", ...REPORT_TABLE_PAGE_SIZE_OPTIONS.filter(n => Number(n) <= 200)]} showTotal={n => `共 ${n} 个货件`}
      onChange={(page, size) => p.onPage(size === p.size ? page : 1, size)} />
  </ReportTableShell>;
}
