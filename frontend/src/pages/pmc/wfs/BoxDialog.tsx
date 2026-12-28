import { Alert, Button, InputNumber, Modal, Space, Table, Typography } from "antd";
import { useRef, useState } from "react";
import { warehouseError, writeWarehouseOrder } from "../domestic-warehouse/packing/packingWarehouseApi";
import type { PendingRow } from "./pendingCreationApi";

type Props = { lineId?: string; row: PendingRow; action: "edit" | "split"; close: () => void; save: (byLine: Record<string, number>) => void; updated: () => void };
const fields = { length_cm: "长 (cm)", width_cm: "宽 (cm)", height_cm: "高 (cm)", gross_weight_kg: "单箱毛重 (kg)" };
type Field = keyof typeof fields;
const keys = Object.keys(fields) as Field[];

export default function BoxDialog({ row, lineId, action, close, save, updated }: Props) {
  const { order } = row;
  const source = order.box_set?.lines;
  const target = source?.length === 1 ? source[0].id : lineId;
  const [chosen, setChosen] = useState<number | null>(target ? row.selected_by_line?.[target] ?? null : null);
  const [lines, setLines] = useState(() => [...(order.box_set?.lines ?? [])].sort((a, b) => a.line_no - b.line_no));
  const retry = useRef<{ key: string; signature: string } | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (action === "split") {
    const fmt = (v: unknown) => Number(v) > 0 ? Number(v).toFixed(2) : "—";
    const line = lines.find(l => l.id === target);
    if (!line) return null;
    const total = row.available_by_line?.[line.id] ?? 0;
    if (total <= 1) return null;
    const max = Math.min(total - 1, 9999);
    const n = chosen ?? 0;
    const units = n * line.units_per_box;
    const allUnits = total * line.units_per_box;
    const valid = Number.isInteger(n) && n >= 1 && n <= max;
    const others = { ...row.selected_by_line };
    delete others[line.id];
    return <Modal open width={800} title="拆箱" okText="确认拆箱" cancelText="取消" onCancel={close}
      okButtonProps={{ disabled: !valid }} onOk={() => valid && save({ ...others, [line.id]: n })}>
      <Space wrap><strong>{order.pk} · {order.sku}</strong>可建 {total} 箱 / {allUnits} 件
        {row.selected_by_line?.[line.id] && <Button type="link" onClick={() => save(others)}>恢复本箱规全部</Button>}</Space>
      <p>仅调整当前箱规。全部发货时，直接勾选该行即可。</p>
      <Table size="small" pagination={false} scroll={{ x: 680 }} rowKey="id" dataSource={[line]} columns={[
        { title: "箱规（长 × 宽 × 高）", render: (_, l) => <>{[l.length_cm, l.width_cm, l.height_cm].map(fmt).join(" × ")} cm
          <div><Typography.Text type="secondary">第 {l.line_no} 行 · {fmt(l.gross_weight_kg)} kg/箱</Typography.Text></div></> },
        { title: "每箱件数", dataIndex: "units_per_box", align: "right" },
        { title: "总箱数", dataIndex: "boxes", align: "right" },
        { title: "可用箱数", render: () => total, align: "right" },
        { title: "本次发货箱数", align: "center", render: () =>
          <InputNumber aria-label="本次发货箱数" placeholder={`1–${max}`} value={chosen}
            onChange={setChosen} status={chosen !== null && !valid ? "error" : undefined} /> },
        { title: "剩余箱数", align: "right", render: () => chosen === null || valid ? total - n : "—" },
      ]} />
      <div style={{ marginTop: 12 }}>
        {valid ? <Alert type="info" message={`本次 ${n} 箱 / ${units} 件 · 剩余 ${total - n} 箱 / ${allUnits - units} 件`} /> :
          <Typography.Text type={chosen !== null ? "danger" : "secondary"}>
            本箱规可拆 1 至 {max} 箱，请填写整数。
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
