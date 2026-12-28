import { Table, Typography } from "antd";
import type { PendingRow } from "./pendingCreationApi";

function selectedProducts(rows: PendingRow[], boxes: number) {
  let left = boxes;
  return [...rows].sort((a, b) => a.order.pk < b.order.pk ? -1 : a.order.pk > b.order.pk ? 1 : 0).flatMap((row) => {
    const { order } = row;
    let count = Math.min(left, row.selected_boxes ?? row.available_boxes);
    return [...(order.box_set?.lines ?? [])].sort((a, b) => a.line_no - b.line_no).flatMap((line) => {
      const available = row.available_by_line?.[line.id] ?? (row.occupied_boxes ? 0 : line.boxes);
      const n = Math.min(count, available, row.selected_by_line ? row.selected_by_line[line.id] ?? 0 : available);
      if (!n) return [];
      left -= n;
      count -= n;
      const dims = [line.length_cm, line.width_cm, line.height_cm].map(Number);
      const kg = Number(line.gross_weight_kg);
      return [{ order, line, n, dims, kg, units: line.units_per_box * n }];
    });
  });
}

export default function SelectedProducts({ rows, boxes }: { rows: PendingRow[]; boxes: number }) {
  const items = selectedProducts(rows, boxes);
  if (!items.length || items.reduce((sum, i) => sum + i.n, 0) !== boxes) return <Typography.Text type="secondary">请核对分箱以查看实际箱规。</Typography.Text>;
  const weight = items.reduce((sum, i) => sum + i.kg * i.n, 0);
  const volume = items.reduce((sum, i) => sum + i.dims.reduce((v, d) => v * d, i.n), 0) / 1e6;
  const ok = (v: number) => Number.isFinite(v) && v > 0;
  return <Table size="small" pagination={false} rowKey={(i) => i.line.id} dataSource={items} scroll={{ x: 900 }}
    title={() => <strong>已选打包单 · {new Set(items.map((i) => i.order.id)).size} 单</strong>}
    columns={[
      { title: "SKU / 品名", render: (_, i) => <><strong>{i.order.sku}</strong><div>{i.order.product_name}</div></> },
      { title: "GTIN", render: (_, i) => i.order.gtin ?? "—" },
      { title: "Walmart 标题 itemDesc", render: (_, i) => (i.order.product_name || i.order.sku || "—").slice(0, 500) },
      { title: "系统打包单", render: (_, i) => i.order.pk },
      { title: "箱数", dataIndex: "n" }, { title: "每箱件数", render: (_, i) => i.line.units_per_box },
      { title: "件数", dataIndex: "units" },
      { title: "箱规 / 单箱毛重", render: (_, i) => <>{i.dims.every(ok) ? i.dims.map((x) => x.toFixed(2)).join(" × ") + " cm" : "—"}
        <div>{ok(i.kg) ? i.kg.toFixed(2) + " kg / 箱" : "—"}</div></> },
    ]} footer={() => <div style={{ display: "flex", gap: 20, flexWrap: "wrap", fontWeight: 600 }}>
      <span style={{ marginRight: "auto" }}>合计</span><span>SKU {new Set(items.map((i) => i.order.sku)).size}</span>
      <span>箱数 {boxes}</span><span>件数 {items.reduce((sum, i) => sum + i.units, 0)}</span>
      <span>毛重 {items.every((i) => ok(i.kg)) ? weight.toFixed(2) + " kg" : "—"}</span>
      <span>体积 {items.every((i) => i.dims.every(ok)) ? volume.toFixed(2) + " m³" : "—"}</span>
    </div>} />;
}
