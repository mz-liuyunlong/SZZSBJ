import { Alert, Button, InputNumber, Modal, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import { warehouseError, writeWarehouseOrder } from "../domestic-warehouse/packing/packingWarehouseApi";
import type { PendingRow } from "./pendingCreationApi";

type Props = { row: PendingRow; action: "edit" | "split"; close: () => void; save: (byLine: Record<string, number>) => void; updated: () => void };
const fields = { length_cm: "长 (cm)", width_cm: "宽 (cm)", height_cm: "高 (cm)", gross_weight_kg: "单箱毛重 (kg)" };
type Field = keyof typeof fields;
const keys = Object.keys(fields) as Field[];

export default function BoxDialog({ row, action, close, save, updated }: Props) {
  const { order, available_boxes: total } = row;
  const [chosen, setChosen] = useState<Record<string, number | null>>(row.selected_by_line ?? {});
  const [lines, setLines] = useState(() => [...(order.box_set?.lines ?? [])].sort((a, b) => a.line_no - b.line_no));
  const retry = useRef<{ key: string; signature: string } | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (action === "split") {
    const fmt = (v: unknown) => Number(v) > 0 ? Number(v).toFixed(2) : "—";
    const rows = lines.map((line) => {
      const available = row.available_by_line?.[line.id] ?? 0;
      const count = chosen[line.id] ?? 0;
      return { ...line, available, count, invalid: !Number.isInteger(count) || count < 0 || count > available };
    });
    const n = rows.reduce((sum, l) => sum + l.count, 0);
    const units = rows.reduce((sum, l) => sum + l.count * l.units_per_box, 0);
    const allUnits = rows.reduce((sum, l) => sum + l.available * l.units_per_box, 0);
    const valid = n > 0 && n < total && n <= 9999 && !rows.some((l) => l.invalid);
    const selected = Object.fromEntries(rows.filter((l) => l.count > 0).map((l) => [l.id, l.count]));
    return <Modal open width={800} title="拆箱" okText="确认拆箱" cancelText="取消" onCancel={close}
      okButtonProps={{ disabled: !valid }} onOk={() => valid && save(selected)}>
      <Space wrap><strong>{order.pk} · {order.sku}</strong>可建 {total} 箱 / {allUnits} 件
        {row.selected_boxes && <Button type="link" onClick={() => save({})}>恢复全部</Button>}</Space>
      <p>按箱规填写本次发货箱数，留空或填 0 表示不选。整单发货无需拆箱。</p>
      <Table size="small" pagination={false} scroll={{ x: 680 }} rowKey="id" dataSource={rows} columns={[
        { title: "箱规（长 × 宽 × 高）", render: (_, l) => <>{[l.length_cm, l.width_cm, l.height_cm].map(fmt).join(" × ")} cm
          <div><Typography.Text type="secondary">第 {l.line_no} 行 · {fmt(l.gross_weight_kg)} kg/箱</Typography.Text></div></> },
        { title: "每箱件数", dataIndex: "units_per_box", align: "right" },
        { title: "总箱数", dataIndex: "boxes", align: "right" },
        { title: "可用箱数", dataIndex: "available", align: "right" },
        { title: "本次发货箱数", align: "center", render: (_, l) =>
          <InputNumber aria-label={rows.length === 1 ? "本次发货箱数" : `第${l.line_no}行本次发货箱数`}
            placeholder="0" disabled={!l.available} value={chosen[l.id] ?? null}
            onChange={(v) => setChosen({ ...chosen, [l.id]: v })} status={l.invalid ? "error" : undefined} /> },
        { title: "剩余箱数", align: "right", render: (_, l) => l.invalid ? "—" : l.available - l.count },
      ]} />
      <div style={{ marginTop: 12 }}>
        {valid ? <Alert type="info" message={`本次 ${n} 箱 / ${units} 件 · 剩余 ${total - n} 箱 / ${allUnits - units} 件`} /> :
          <Typography.Text type={rows.some(l => l.invalid) || n >= total || n > 9999 ? "danger" : "secondary"}>
            {rows.some(l => l.invalid) ? "每行须填非负整数，不能超过该箱规可用箱数。" : `本次合计可选 1 至 ${Math.min(total - 1, 9999)} 箱。`}
          </Typography.Text>}
      </div>
    </Modal>;
  }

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
