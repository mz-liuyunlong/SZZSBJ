/**
 * 「创建 WFS 货件」弹窗（C2b，来自 5173 标准版本 b3dfc4f4，去掉探测）：选本次发货箱数和分票 →
 * 「核对分箱」看每票实际箱子 → 确认创建。退货地址、预计到仓日期、ITS 按「WFS 店铺设置」自动带出，
 * 这里改的只影响这一次。确认后直接提交 Walmart（Rocky 2026-12-08：按权限，不再逐张批准）。
 */
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Checkbox, Form, Input, InputNumber, Modal, Space, Table, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import {
  allocationPreview, createShipments, creationError, getCreationDefaults,
  type AllocationInput, type AllocationPreview, type BoxRange, type CreationInput, type CreationOperation,
} from "./creationApi";
import {
  CAPABILITY_MISSING_TEXT, capabilityReasonText, parseCapabilities, type PendingRow,
} from "./pendingCreationApi";
import type { ReturnAddress } from "./storeSettingsApi";

interface Values extends ReturnAddress { its: boolean; delivery_date: string }
const levelText = { store: "本店铺的设置", common: "全部店铺通用的设置", default: "系统默认值" } as const;
const CREATION_DEFAULTS_IDENTITY_TEXT = "创建默认值与当前店铺或来源账号不一致，暂不能确认创建";

/** 仅展示格式化：箱规/毛重固定两位小数；缺失或非法值返回 undefined，由调用方给安全占位。 */
const formatBoxDecimal = (value: unknown): string | undefined => {
  if (typeof value !== "string" && typeof value !== "number") return undefined;
  if (typeof value === "string" && value.trim() === "") return undefined;
  const numeric = typeof value === "number" ? value : Number(value.trim());
  if (!Number.isFinite(numeric) || numeric < 0) return undefined;
  return numeric.toFixed(2);
};
const formatBoxDimensions = (range: BoxRange): string => {
  const length = formatBoxDecimal(range.length_cm);
  const width = formatBoxDecimal(range.width_cm);
  const height = formatBoxDecimal(range.height_cm);
  return length !== undefined && width !== undefined && height !== undefined
    ? `${length}×${width}×${height} cm`
    : "—";
};
const formatBoxWeight = (range: BoxRange): string => {
  const weight = formatBoxDecimal(range.gross_weight_kg);
  return weight === undefined ? "—" : `${weight} kg`;
};

export default function CreationDialog({ canSubmit = true, canBatch = true, rows, scope, onCancel, onCreated }: {
  canSubmit?: boolean; canBatch?: boolean;
  rows: PendingRow[]; scope: string;
  onCancel: () => void; onCreated: (result: CreationOperation) => void;
}) {
  const row = rows[0];
  const availableBoxes = Math.min(rows.reduce((sum, r) => sum + r.available_boxes, 0), 9999);
  const rowsSignature = rows.map((r) => `${r.order.id}:${r.order.source_account_ref}:${r.order.store_id ?? ""}`).join("|");
  const [form] = Form.useForm<Values>();
  const [boxes, setBoxes] = useState(availableBoxes);
  const [counts, setCounts] = useState([availableBoxes]);
  const [preview, setPreview] = useState<AllocationPreview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const key = useRef<{ signature: string; key: string } | undefined>(undefined);
  const filled = useRef(false);
  const rowsIdentityRef = useRef(rowsSignature);
  const defaults = useQuery({
    queryKey: ["wfs-creation-defaults", scope, row.order.source_account_ref, row.order.store_id],
    queryFn: ({ signal }) => getCreationDefaults(row.order.source_account_ref, row.order.store_id, signal),
    refetchOnMount: "always",
    retry: false,
  });
  /** 写能力只认当前店铺 GET /creation-defaults 的新鲜响应；挂起/refetching/失败/身份不符/缺字段均 fail-closed。 */
  const defaultsFetching = defaults.isPending || defaults.isFetching;
  const defaultsFresh = defaults.isSuccess && !defaultsFetching && !defaults.error;
  const responseData = defaults.data?.data;
  const responseMatchesRow = !!responseData
    && responseData.source_account_ref === row.order.source_account_ref
    && (responseData.store_id ?? null) === (row.order.store_id ?? null);
  const defaultsReady = defaultsFresh && !!defaults.data && responseMatchesRow;
  const createCap = defaultsReady ? parseCapabilities(defaults.data?.meta)?.create : undefined;
  const loadingReason = "正在读取创建默认值与能力，暂不能确认创建";
  const failedReason = "创建默认值加载失败，暂不能确认创建";
  const previewOnlyText = "仅可预览，提交货件需要创建权限";
  const capabilityReason = defaultsFetching
    ? loadingReason
    : defaults.error
      ? failedReason
      : !defaults.isSuccess || !defaults.data
        ? failedReason
        : !responseMatchesRow
          ? CREATION_DEFAULTS_IDENTITY_TEXT
          : !createCap
            ? CAPABILITY_MISSING_TEXT
            : !createCap.enabled
              ? capabilityReasonText("create", createCap.reason_code)
              : undefined;
  const capabilityAlert = capabilityReason && !(!canSubmit && capabilityReason === previewOnlyText)
    ? capabilityReason
    : undefined;
  const createEnabled = defaultsReady && createCap?.enabled === true;
  useEffect(() => {
    if (rowsIdentityRef.current === rowsSignature) return;
    rowsIdentityRef.current = rowsSignature;
    filled.current = false;
    key.current = undefined;
    setBoxes(availableBoxes);
    setCounts([availableBoxes]);
    setPreview(undefined);
    setError(undefined);
    setBusy(false);
    form.resetFields();
  }, [rowsSignature, availableBoxes, form]);
  useEffect(() => {
    if (!defaultsReady) return;
    const d = defaults.data?.data;
    if (!d || filled.current || !responseMatchesRow) return;
    filled.current = true;
    const untouched = (name: keyof Values) => !form.isFieldTouched(name);
    const next: Partial<Values> = {};
    if (untouched("delivery_date")) next.delivery_date = d.expected_delivery_date;
    if (untouched("its")) next.its = d.its;
    if (d.return_address) for (const [k, v] of Object.entries(d.return_address)) if (untouched(k as keyof Values)) Object.assign(next, { [k]: v });
    form.setFieldsValue(next);
  }, [defaultsReady, defaults.data, responseMatchesRow, form]);
  const total = counts.reduce((a, b) => a + b, 0);
  const valid = Number.isInteger(boxes) && boxes > 0 && boxes <= availableBoxes && counts.every((n) => Number.isInteger(n) && n > 0) && total === boxes;
  const input = (): AllocationInput => ({
    order_id: row.order.id, expected_version: row.order.version, expected_box_version: row.order.box_set!.version,
    additional_selections: rows.slice(1).map((r) => ({ order_id: r.order.id, expected_version: r.order.version, expected_box_version: r.order.box_set!.version })),
    shipping_boxes: boxes, shipment_count: counts.length, shipment_boxes: counts,
  });
  const perform = async (kind: "preview" | "create", action: () => Promise<void>) => {
    setBusy(true); setError(undefined);
    try { await action(); } catch (e) { if (!(e && typeof e === "object" && "errorFields" in e)) setError(creationError(e, kind)); }
    finally { setBusy(false); }
  };
  const body = async (): Promise<CreationInput> => {
    const { its, delivery_date, ...address } = await form.validateFields();
    const data = {
      ...input(), source_account_ref: row.order.source_account_ref, preview_hash: preview!.preview_hash,
      return_address: { ...address, country_code: "US" as const }, its,
      expected_delivery_at: new Date(`${delivery_date}T00:00:00+08:00`).toISOString(),
    };
    const signature = JSON.stringify(data);
    if (key.current?.signature !== signature) key.current = { signature, key: crypto.randomUUID() };
    return { ...data, idempotency_key: key.current.key };
  };
  return <Modal open width={920} style={{ top: 24, maxWidth: "calc(100vw - 32px)" }} styles={{ body: { maxHeight: "calc(100dvh - 220px)", overflowY: "auto" } }}
    title={`创建 WFS 货件 · ${rows.map((r) => r.order.pk).join("、")}`} onCancel={onCancel} closable={!busy} maskClosable={!busy} footer={<Space>
    <Button disabled={busy} onClick={onCancel}>取消</Button>
    <Button aria-label="确认创建" type="primary" disabled={busy || !valid || !preview || !createEnabled || !canSubmit || (!canBatch && preview.tickets.length > 1)} loading={busy}
      onClick={() => void perform("create", async () => onCreated((await createShipments(await body())).data))}>确认创建</Button>
  </Space>}>
    <Typography.Paragraph>选好本次发货箱数和分几票，点「核对分箱」看每票是哪几箱，再确认创建。确认后先占住这些箱子，然后直接提交 Walmart（先按单号查一次，再创建），这一行变成「提交中」，拿到货件号后等待领星同步确认发货。</Typography.Paragraph>
    {capabilityAlert && <Alert type={defaultsFetching ? "info" : "warning"} showIcon message={capabilityAlert} />}
    {!canSubmit && <Alert type="info" showIcon message={previewOnlyText} />}
    {createEnabled && canSubmit && !canBatch && <Alert type="info" showIcon message="创建多票货件需要批量权限" />}
    {defaultsReady && defaults.data?.data && <Alert type="success" showIcon message={`已按${levelText[defaults.data.data.level]}带出退货地址、预计到仓日期（今天 + ${defaults.data.data.ship_date_offset} 天）和 ITS；这里改只影响这一次，不改 WFS 店铺设置。`} />}
    {(error || defaults.error) && <Alert type="error" showIcon message={error ?? creationError(defaults.error, "defaults")} />}
    <Space wrap style={{ marginBlock: 16 }}>
      <label>本次发货箱数 <InputNumber aria-label="本次发货箱数" min={1} max={availableBoxes} precision={0} value={boxes} disabled={busy} onChange={(v) => { setBoxes(v ?? 0); setPreview(undefined); }} /></label>
      <label>计划货件数量 <InputNumber aria-label="计划货件数量" min={1} max={Math.max(boxes, 1)} precision={0} value={counts.length} disabled={busy} onChange={(v) => { if (v && Number.isInteger(v) && v <= boxes) { setCounts(Array.from({ length: v }, (_, i) => Math.floor(boxes / v) + (i < boxes % v ? 1 : 0))); setPreview(undefined); } }} /></label>
      <Button disabled={!valid || busy} onClick={() => void perform("preview", async () => { setPreview((await allocationPreview(input())).data); })}>核对分箱</Button>
    </Space>
    <Table size="small" pagination={false} rowKey="number" scroll={{ x: "max-content" }} dataSource={counts.map((n, i) => ({ number: i + 1, boxes: n }))} columns={[
      { title: "计划货件", dataIndex: "number" },
      { title: "箱数", render: (_, r) => <InputNumber aria-label={`货件${r.number}箱数`} min={1} precision={0} value={r.boxes} disabled={busy} onChange={(v) => { setCounts((old) => old.map((n, i) => i === r.number - 1 ? v ?? 0 : n)); setPreview(undefined); }} /> },
      { title: "商品件数", render: (_, r) => preview?.tickets[r.number - 1]?.units ?? "待核对" },
      { title: "实际箱子及箱规", render: (_, r) => preview?.tickets[r.number - 1]?.ranges.map((x) => <div key={`${x.line_id}-${x.start}`}>{x.pk} · {x.sku} · 第{x.line_no}行第{x.start}–{x.end}箱：{x.boxes}箱 × {x.units_per_box}件；{formatBoxDimensions(x)} / {formatBoxWeight(x)}</div>) ?? "待核对" },
    ]} />
    <Typography.Paragraph type={valid ? undefined : "danger"}>已分配 {total} / 本次 {boxes} 箱；当前可发 {availableBoxes} 箱{preview ? `，本次安排后剩余 ${preview.remaining_boxes} 箱` : ""}</Typography.Paragraph>
    <Form form={form} layout="vertical" initialValues={{ its: false }} disabled={busy}>
      <Form.Item name="address_line1" label="退货街道地址" rules={[{ required: true, whitespace: true, max: 200 }]}><Input maxLength={200} /></Form.Item>
      <Space align="start" wrap>
        <Form.Item name="city" label="城市" rules={[{ required: true, whitespace: true, max: 100 }]}><Input /></Form.Item>
        <Form.Item name="state_code" label="州代码" normalize={(v: string) => v.toUpperCase()} rules={[{ required: true, pattern: /^[A-Z]{2}$/ }]}><Input maxLength={2} /></Form.Item>
        <Form.Item name="postal_code" label="邮编" rules={[{ required: true, pattern: /^\d{5}(-\d{4})?$/ }]}><Input /></Form.Item>
      </Space>
      <Form.Item name="delivery_date" label="预计到仓日期（北京时间）" rules={[{ required: true }]}><Input type="date" /></Form.Item>
      <Form.Item name="its" valuePropName="checked"><Checkbox>选择 ITS</Checkbox></Form.Item>
    </Form>
    <Alert type="info" message="计划分几票和 Walmart 最终拆成几个货件可能不同。提交后结果暂时不明的，系统每 3 分钟回查一次，请不要重复创建。" />
  </Modal>;
}
