import { Alert, Button, InputNumber, Modal, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import { warehouseError, writeWarehouseOrder } from "../domestic-warehouse/packing/packingWarehouseApi";
import type { PendingRow } from "./pendingCreationApi";

type Props = { row: PendingRow; action: "edit" | "split"; close: () => void; save: (n: number) => void; updated: () => void };
const fields = { length_cm: "长 (cm)", width_cm: "宽 (cm)", height_cm: "高 (cm)", gross_weight_kg: "单箱毛重 (kg)" };
type Field = keyof typeof fields;
const keys = Object.keys(fields) as Field[];

export default function BoxDialog({ row, action, close, save, updated }: Props) {
  const { order, available_boxes: total } = row;
  const [n, setN] = useState<number | null>(row.selected_boxes ?? null);
  const [lines, setLines] = useState(() => [...(order.box_set?.lines ?? [])].sort((a, b) => a.line_no - b.line_no));
  const retry = useRef<{ key: string; signature: string } | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const valid = n !== null && Number.isInteger(n) && n > 0 && n < total;
  const units = (count: number) => {
    let left = count;
    return lines.reduce((sum, l) => {
      const take = Math.min(left, row.available_by_line?.[l.id] ?? 0);
      left -= take;
      return sum + take * l.units_per_box;
    }, 0);
  };
  if (action === "split") return <Modal open title="拆箱" okText="确认拆箱" cancelText="取消" onCancel={close}
    okButtonProps={{ disabled: !valid }} onOk={() => valid && save(n)}>
    <p>{order.pk} · {order.sku} · 可建 {total} 箱 / {units(total)} 件</p>
    <Space>本次发货箱数<InputNumber aria-label="本次发货箱数" value={n} onChange={setN} status={n != null && !valid ? "error" : undefined} />
      {row.selected_boxes && <Button type="link" onClick={() => save(0)}>恢复全部</Button>}</Space>
    <p>请输入 1 至 {total - 1} 的整数，整单发货无需拆箱。</p>
    {valid && <Alert type="info" message={`本次 ${n} 箱 / ${units(n)} 件 · 剩余 ${total - n} 箱 / ${units(total) - units(n)} 件`} />}
  </Modal>;

  const legacy = lines.some((l) => !l.packaging_mode);
  const invalid = lines.some((l) => keys.some((k) => {
    const value = Number(l[k]);
    const weight = k === "gross_weight_kg";
    return !Number.isFinite(value) || value < (weight ? 0.01 : 1) || value > (weight ? 200 : 300)
      || Math.abs(value * 10000 - Math.round(value * 10000)) > 1e-7;
  }));
  const disabled = legacy || !lines.length || invalid;
  async function submit() {
    if (disabled || busy || !order.box_set) return;
    setBusy(true);
    try {
      const signature = JSON.stringify(lines);
      if (retry.current?.signature !== signature) retry.current = { key: crypto.randomUUID(), signature };
      await writeWarehouseOrder(order.id, "rebox", {
        expected_version: order.version, expected_box_version: order.box_set.version,
        source_account_ref: order.source_account_ref, idempotency_key: retry.current.key,
        reason: "PMC 修正箱规和毛重", lines: lines.map((l) => ({
          packaging_mode: l.packaging_mode, boxes: l.boxes, units_per_box: l.units_per_box,
          gross_weight_kg: Number(l.gross_weight_kg), bag_material_id: l.bag_material_id, bags_per_box: l.bags_per_box ?? 0,
          ...(l.packaging_mode === "replaced" ? { carton_material_id: l.carton_material_id } :
            { length_cm: Number(l.length_cm), width_cm: Number(l.width_cm), height_cm: Number(l.height_cm) }),
        })),
      });
      updated();
    } catch (e) { setError(warehouseError(e)); setBusy(false); }
  }
  return <Modal open width={720} title={`修改装箱数据 · ${order.pk}`} okText="保存并同步" cancelText="取消" confirmLoading={busy}
    onCancel={() => !busy && close()} okButtonProps={{ disabled }} onOk={submit}>
    <Alert type="warning" showIcon message={legacy ? "旧单请在仓库重新选择包装方式。" : "保存将同步修正仓库打包单。换箱尺寸由纸箱耗材决定。"} />
    <Table pagination={false} size="small" rowKey="id" dataSource={lines} columns={[
      { title: "箱数", dataIndex: "boxes" }, { title: "每箱件数", dataIndex: "units_per_box" },
      ...keys.map((k) => ({ title: fields[k], render: (_: unknown, line: typeof lines[number], i: number) =>
        <InputNumber aria-label={fields[k]} disabled={busy || (line.packaging_mode === "replaced" && k !== "gross_weight_kg")}
          value={line[k]} onChange={(v) => setLines(lines.map((l, j) => j === i ? { ...l, [k]: v } : l))} /> })),
    ]} />
    {invalid && <Typography.Text type="danger">长宽高为 1 至 300 cm，单箱毛重为 0.01 至 200 kg，最多四位小数。</Typography.Text>}
    {error && <Typography.Text type="danger">{error}</Typography.Text>}
  </Modal>;
}
