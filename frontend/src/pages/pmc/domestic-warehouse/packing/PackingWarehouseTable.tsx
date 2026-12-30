/** Approved PKs only; reference stock and warehouse-owned packing remain separate. */
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { Button, Empty, Pagination, Select, Space, Tag, Tooltip, Typography } from "antd";
import { formatMeasurement } from "./packingMeasurement";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import ResizableColumnTitle from "@/components/report-table/ResizableColumnTitle";
import { CopyableTextCell, WalmartProductIdCell } from "@/components/report-table/cells";
import { materialReason, yuan } from "./packingMaterialsApi";
import { packingWarehouseFields, type BoxLine, type NoteCategory, type PackingFee, type PackingWarehouseRow, type PackingWarehouseSort } from "./packingWarehouseTypes";
import { labelHelp, labelReason, warehouseSyncLabel } from "./packingWarehouseApi";
import PackingNoteCell from "./PackingNoteCell";
export type WarehouseDialogKind = "boxes" | "done" | "notes" | "unpacked" | "rebox" | "supplemental-inbound" | "supplemental-sync" | "detail";
interface Props {
  pagination: { page: number; pageSize: number }; widths: Record<string, number>; sort: PackingWarehouseSort;
  rows: PackingWarehouseRow[]; total: number; loading: boolean; busy: boolean; customsDraft?: Record<string, boolean | null>;
  columnKeys: string[];
  /** material id → spec text from 耗材清单, used to name the bag on a box line */
  materialSpecs?: Record<string, string>;
  onSwitch?: (row: PackingWarehouseRow) => void;
  can: (kind: WarehouseDialogKind | "customs") => boolean; onAction: (row: PackingWarehouseRow, kind: WarehouseDialogKind) => void;
  onCustomsChange: (row: PackingWarehouseRow, value: boolean | null) => void;
  onPagination: (page: number, size: number) => void; onResize: (key: string, width: number) => void; onSort: (sort: PackingWarehouseSort) => void;
  /** 打印打包单（所有状态都能打）；勾选的行用于多张一起打印 */
  onPrint?: (row: PackingWarehouseRow) => void;
  /** 产品标签（一张打包单 1 张）；能不能出看 row.label_ready */
  onLabel?: (row: PackingWarehouseRow) => void;
  /** 延迟备注在列里直接编辑；返回 true 表示保存成功 */
  onNoteSave?: (row: PackingWarehouseRow, fields: { category: NoteCategory; text: string }) => Promise<boolean>;
  selectedIds?: string[]; onSelect?: (rows: PackingWarehouseRow[], selected: boolean) => void;
}
const copy = (value: string | null, label: string) => value ? <CopyableTextCell text={value} label={label} /> : "—";
function boxText(line: BoxLine, specs: Record<string, string> = {}) {
  const size = `${formatMeasurement(line.length_cm)}×${formatMeasurement(line.width_cm)}×${formatMeasurement(line.height_cm)}`;
  const head = line.packaging_mode === "replaced" ? `换箱 ${size}` : line.packaging_mode === "original" ? `原箱 ${size}` : `${line.box_type}箱`;
  const bag = line.bag_material_id && line.bags_per_box ? ` · 袋 ${specs[line.bag_material_id] ?? ""}×${line.bags_per_box}/箱` : "";
  return `${head} ${line.boxes}×${line.units_per_box}件 · ${formatMeasurement(line.gross_weight_kg)}kg/箱${bag}`;
}
/** Completed boxes saved before 耗材清单 carry no packaging data; Rocky 2026-11-04: they can no
 * longer be changed. A legacy draft stays editable and is re-entered in the new format. */
const legacyBoxes = (row: PackingWarehouseRow) => row.status === "packed" && !!row.box_set?.lines.some((line) => !line.packaging_mode);
const legacyTip = "上线前已装箱完成的单不计打包费，也不能再改装箱";
function feeCell(fee: PackingFee | null | undefined) {
  if (!fee) return "—";
  if (fee.total === null) {
    const unpriced = fee.missing.includes("MATERIAL_PRICE_MISSING");
    const tip = [...fee.missing.map(materialReason), ...(fee.missing_materials?.length ? [`未设单价：${fee.missing_materials.join("、")}`] : [])].join("；");
    return <Tooltip title={tip}>{unpriced ? <Tag color="gold">待定价</Tag> : "—"}</Tooltip>;
  }
  if (fee.review_state === "approved") return <Tooltip title="打包费已在「打包费」页审核通过，金额已冻结，装箱不能再改"><Space size={4}>{yuan(fee.total)}<Tag color="success">已审核</Tag></Space></Tooltip>;
  const labor = `人工 ${yuan(fee.labor_fee)}（${fee.packed_units} 件 × ${yuan(fee.labor_unit_price, 4)}${fee.labor_estimated ? `，沿用 ${fee.labor_rate_month} 预估` : ""}）`;
  return <Tooltip title={<>包材 {yuan(fee.material_fee)}<br />{labor}<br />计价日 {fee.priced_on}{fee.final ? "（打包完成日）" : "（未完成，按今天）"}</>}>
    <Space size={4}>{yuan(fee.total)}{(fee.labor_estimated || !fee.final) && <Tag>预估</Tag>}</Space></Tooltip>;
}
export default function PackingWarehouseTable(p: Props) {
  const render = (key: string, row: PackingWarehouseRow) => {
    switch (key) {
      case "approved": return row.approved_date;
      case "draft": {
        const drafts = (row.draft_nos ?? []).map((value) => value.trim()).filter(Boolean);
        if (!drafts.length) return "—";
        return <Space direction="vertical" size={0}>{drafts.map((value) => <CopyableTextCell key={value} text={value} label="草稿号" />)}</Space>;
      }
      case "number": return <Space direction="vertical" size={0}>{copy(row.pk, "打包单号")}{row.is_test && <Tag>本地验证单</Tag>}</Space>;
      case "arrival": return <Tooltip title="与批次看板一致，采用入库业务日">{row.arrival_date ?? "日期未知"}</Tooltip>;
      case "received": return row.received_dates.length ? row.received_dates.join(" / ") : "待核实";
      case "inbound": return copy(row.inbound_order_sn, "入库单号");
      case "purchase": return <Space direction="vertical" size={0}>{row.purchase_order_sns.map((sn) => <CopyableTextCell key={sn} text={sn} label="采购单号" />)}</Space>;
      case "sku": return <Space direction="vertical" size={0}>{copy(row.sku, "SKU")}<Typography.Text type="secondary">{row.product_name ?? "—"}</Typography.Text></Space>;
      case "quantity": return <Tooltip title="审批数量（这张打包单要打包的件数）；已填装箱时下面是当前装箱件数"><Space direction="vertical" size={0}>
        <span>{row.approved_quantity} 件</span>{row.box_set && row.box_set.total_qty !== row.approved_quantity && <small>已装 {row.box_set.total_qty} 件</small>}</Space></Tooltip>;
      case "store": return <Space direction="vertical" size={0}>{row.store_name ?? row.store_id ?? "—"}
        {p.onSwitch && <Button type="link" size="small" disabled={p.busy} onClick={() => p.onSwitch?.(row)}>修改店铺</Button>}</Space>;
      case "item": return <Space direction="vertical" size={0}>{row.item_id ? <WalmartProductIdCell productId={row.item_id} /> : "—"}<small>{row.msku ?? "—"}</small></Space>;
      case "gtin": return copy(row.gtin, "GTIN");
      case "boxes": return row.box_set ? <Space direction="vertical" size={0}>{row.box_set.lines.map((line) => <span key={line.id}>{boxText(line, p.materialSpecs)}</span>)}{row.box_set.variance_qty !== 0 && <Tag color="warning">{row.box_set.variance_qty < 0 ? `未装 ${Math.abs(row.box_set.variance_qty)} 件${row.variance_case?.state === "pending" ? " · 待中台处理" : row.variance_case?.state === "released" ? " · 供应商补发" : row.variance_case?.state === "voided" ? " · 供应商赔付" : ""}` : `超出 ${row.box_set.variance_qty} 件`}</Tag>}</Space> : "未填装箱";
      case "status": return <Space direction="vertical" size={0}>
        {row.variance_case?.kind === "over" && row.variance_case.state === "blocked" && <><Tag color="orange">超发 {row.variance_case.quantity} 件 · 待补入库单</Tag><small>缺口 {row.variance_case.gap_qty ?? "待核实"} 件</small><small>{warehouseSyncLabel(row.variance_case.last_sync_code)}{row.variance_case.last_sync_gap ? `，仍差 ${row.variance_case.last_sync_gap} 件` : ""}</small><small>通知：本地待配置</small></>}
        {row.variance_case?.kind === "over" && row.variance_case.state === "ready" && <Tag color="green">已解除，请再次确认</Tag>}<Tag color={row.status === "packed" ? "purple" : "processing"}>{row.status === "packed" ? "已打包待发" : "待打包"}</Tag><small>领星箱规：未接入</small></Space>;
      case "fee": return feeCell(row.packing_fee);
      case "printed": return row.print_count ? <Tooltip title={`最后一次：${row.last_printed_by ?? "—"} · ${row.last_printed_at ? new Date(row.last_printed_at).toLocaleString("zh-CN", { hour12: false }) : "—"}`}>{row.print_count} 次</Tooltip> : "—";
      case "days": return `${row.packing_days} 天`;
      case "customs": {
        const shown = p.customsDraft && row.id in p.customsDraft ? p.customsDraft[row.id] : row.customs_value;
        const current = shown === true ? "declare" : shown === false ? "skip" : "unknown";
        return <Select className="domestic-packing__customs-select" size="small" aria-label={`是否报关 ${row.pk}`} disabled={p.busy || !p.can("customs")} value={current}
          options={[{ value: "declare", label: "报关" }, { value: "skip", label: "不报关" }, { value: "unknown", label: "未知" }]}
          onChange={(choice: "declare" | "skip" | "unknown") => { const next = choice === "declare" ? true : choice === "skip" ? false : null; if (next !== shown) p.onCustomsChange(row, next); }} />;
      }
      case "package": { const values = row.box_set?.package_snapshot?.values ?? row.product_requirement.package; return values ? <span>{formatMeasurement(values.length_cm)}×{formatMeasurement(values.width_cm)}×{formatMeasurement(values.height_cm)} cm<br />毛重 {formatMeasurement(values.gross_weight_g)} g</span> : <Tag color="warning">缺资料，仓库须补填</Tag>; }
      case "note": return <PackingNoteCell row={row} editable={p.can("notes") && !!p.onNoteSave} busy={p.busy} onSave={p.onNoteSave ?? (async () => false)} />;
      case "labels": return row.label_open_count ? <Tooltip title={`打开 ${row.label_open_count} 次，最后一次：${row.label_last_opened_by ?? "—"} · ${row.label_last_opened_at ? new Date(row.label_last_opened_at).toLocaleString("zh-CN", { hour12: false }) : "—"}`}>打开 {row.label_open_count} 次</Tooltip>
        : row.label_ready ? "未打开" : <Tooltip title={labelReason(row.label_block_reason)}><Tag color="warning">不能出标签</Tag></Tooltip>;
      default: return <Space wrap size={8}>
        {legacyBoxes(row) ? <Tooltip title={legacyTip}><Button size="small" disabled>改装箱</Button></Tooltip> : <>
        <Button size="small" disabled={p.busy || !p.can("boxes") || row.status === "packed"} onClick={() => p.onAction(row, "boxes")}>{row.box_set ? "改装箱" : "填装箱"}</Button>
        {row.status === "packed" && p.can("rebox") && <Tooltip title={row.packing_fee?.review_state === "approved" ? "打包费已审核通过，金额已冻结，不能再改装箱" : undefined}><Button size="small" disabled={p.busy || ["released", "voided"].includes(row.variance_case?.state ?? "") || row.packing_fee?.review_state === "approved"} onClick={() => p.onAction(row, "rebox")}>改装箱</Button></Tooltip>}</>}
        <Tooltip title={(row.box_set?.variance_qty ?? 0) > 0 ? "完成时校验额外库存；余量不足则记录待补入库" : !row.box_set ? "请先保存装箱" : row.product_requirement.state !== "complete" ? "完成前须补填单品尺寸及毛重" : "确认装箱和包装资料"}><Button size="small" type="primary" disabled={p.busy || !p.can("done") || row.status === "packed" || !row.box_set} onClick={() => p.onAction(row, "done")}>打包完成</Button></Tooltip>
        {p.can("unpacked") && row.variance_case?.kind === "under" && row.variance_case.state === "pending" && <Button size="small" disabled={p.busy} onClick={() => p.onAction(row, "unpacked")}>未装处置</Button>}
        {row.variance_case?.kind === "over" && row.variance_case.state === "blocked" && <>
          {p.can("supplemental-inbound") && <Button size="small" disabled={p.busy} onClick={() => p.onAction(row, "supplemental-inbound")}>已补入库单</Button>}
          {p.can("supplemental-sync") && <Button size="small" disabled={p.busy || !row.variance_case.supplemental_ib} onClick={() => p.onAction(row, "supplemental-sync")}>同步</Button>}
        </>}
        <Button size="small" onClick={() => p.onAction(row, "detail")}>详情</Button>
        {p.onPrint && <Button size="small" onClick={() => p.onPrint!(row)}>打包单</Button>}
        {p.onLabel && <Tooltip title={row.label_ready ? labelHelp : labelReason(row.label_block_reason)}><Button size="small" disabled={!row.label_ready} onClick={() => p.onLabel!(row)}>产品标签</Button></Tooltip>}
      </Space>;
    }
  };
  const fields = p.columnKeys.flatMap((key) => packingWarehouseFields.filter((field) => field.key === key));
  const columns: ProColumns<PackingWarehouseRow>[] = fields.map((field) => {
    const width = field.key === "actions" ? Math.max(340, p.widths[field.key] ?? field.width) : p.widths[field.key] ?? field.width;
    return { key: field.key, dataIndex: field.key, width,
      title: <ResizableColumnTitle label={field.title} minWidth={field.key === "actions" ? 340 : 100} width={width} onWidthChange={(w) => p.onResize(field.key, w)} />,
      fixed: field.key === "number" ? "left" : field.key === "actions" ? "right" : undefined,
      sorter: field.key === "approved", sortOrder: field.key === "approved" ? p.sort === "approved_asc" ? "ascend" : "descend" : null,
      render: (_, row) => render(field.key, row) };
  });
  const rowSelection = p.onSelect ? { selectedRowKeys: p.selectedIds ?? [], preserveSelectedRowKeys: true,
    onSelect: (row: PackingWarehouseRow, selected: boolean) => p.onSelect!([row], selected),
    onSelectAll: (selected: boolean, _rows: PackingWarehouseRow[], changed: PackingWarehouseRow[]) => p.onSelect!(changed.filter(Boolean), selected) } : undefined;
  return <ReportTableShell label="仓库打包单表格"><ProTable<PackingWarehouseRow> rowKey="id" rowSelection={rowSelection} search={false} options={false} toolBarRender={false} tableAlertRender={false} size="small" bordered columns={columns} dataSource={p.rows} loading={p.loading}
    scroll={{ x: fields.reduce((sum, field) => sum + (p.widths[field.key] ?? field.width), 0), y: "100%" }}
    locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前条件下暂无已审批打包单" /> }}
    onChange={(_, __, sorter, extra) => { if (extra.action === "sort" && !Array.isArray(sorter)) p.onSort(sorter.order === "ascend" ? "approved_asc" : "approved_desc"); }} pagination={false} />
    <Pagination className="ant-table-pagination" size="small" current={p.pagination.page} pageSize={p.pagination.pageSize} total={p.total} showSizeChanger showQuickJumper pageSizeOptions={[20, 50, 100, 200]} showTotal={(n) => `共 ${n} 条`} onChange={(page, size) => p.onPagination(size !== p.pagination.pageSize ? 1 : page, size)} />
  </ReportTableShell>;
}
