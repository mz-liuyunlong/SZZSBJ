import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Col, Radio, Row, Form, Input, InputNumber, Modal, Space, Table, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import {
  allocationPreview, createShipments, creationError, getCreationDefaults,
  type AllocationInput, type BoxRange, type CreationInput, type CreationOperation,
} from "./creationApi";
import InboundPreview from "./InboundPreview";
import SelectedProducts from "./SelectedProducts";
import {
  CAPABILITY_MISSING_TEXT, capabilityReasonText, parseCapabilities, type PendingRow,
} from "./pendingCreationApi";
import { readAddresses } from "./shippingAddressApi";
import ShippingAddressSelect, { type Candidate } from "./ShippingAddressSelect";

interface Values { remark?: string; its: boolean; delivery_date: string }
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
  const [modal, context] = Modal.useModal();
  const row = rows[0];
  const split = rows.some((r) => r.selected_boxes != null);
  const selectedTotal = rows.reduce((sum, r) => sum + (r.selected_boxes ?? r.available_boxes), 0);
  const availableBoxes = rows.reduce((sum, r) => sum + r.available_boxes, 0);
  const initialBoxes = split ? selectedTotal : Math.min(availableBoxes, 9999);
  const rowsSignature = rows.map((r) => `${r.order.id}:${r.order.source_account_ref}:${r.order.store_id ?? ""}`).join("|");
  const [form] = Form.useForm<Values>();
  const [boxes, setBoxes] = useState(initialBoxes);
  const [counts, setCounts] = useState([initialBoxes]);
  const its = Form.useWatch("its", form);
  const deliveryDate = Form.useWatch("delivery_date", form);
  const [choice, setChoice] = useState<Candidate>();
  const account = row.order.source_account_ref;
  const store = row.order.store_id ?? "";
  const addresses = useQuery({
    queryKey: ["wfs-shipping-addresses", scope, account, store],
    queryFn: ({ signal }) => readAddresses(account, store, signal), enabled: !!store, retry: false,
  });
  const selected = choice ?? (addresses.isSuccess ? addresses.data?.items[0] : undefined);
  const [noticeHost, setNoticeHost] = useState<HTMLDivElement | null>(null);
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
    setBoxes(initialBoxes);
    setCounts([initialBoxes]);
    setError(undefined);
    setBusy(false);
    setChoice(undefined);
    form.resetFields();
  }, [rowsSignature, initialBoxes, form]);
  useEffect(() => {
    if (!defaultsReady) return;
    const d = defaults.data?.data;
    if (!d || filled.current || !responseMatchesRow) return;
    filled.current = true;
    const untouched = (name: keyof Values) => !form.isFieldTouched(name);
    const next: Partial<Values> = {};
    if (untouched("delivery_date")) next.delivery_date = d.expected_delivery_date;
    if (untouched("its")) next.its = d.its;
    form.setFieldsValue(next);
  }, [defaultsReady, defaults.data, responseMatchesRow, form]);
  const total = counts.reduce((a, b) => a + b, 0);
  const valid = (!split || boxes === selectedTotal) && Number.isInteger(boxes) && boxes > 0 && boxes <= Math.min(availableBoxes, 9999) && counts.every((n) => Number.isInteger(n) && n > 0) && total === boxes;
  const selection = (r: PendingRow) => ({
    order_id: r.order.id, expected_version: r.order.version, expected_box_version: r.order.box_set!.version,
    selected_boxes: split ? (r.selected_boxes ?? r.available_boxes) : undefined,
    selected_lines: r.selected_by_line && Object.entries(r.selected_by_line).map(([line_id, boxes]) => ({ line_id, boxes })),
  });
  const input = (): AllocationInput => ({
    ...selection(row),
    additional_selections: rows.slice(1).map(selection),
    shipping_boxes: boxes, shipment_count: counts.length, shipment_boxes: counts,
  });
  const allocation = input();
  // Each selection/version owns its result. Switching keys cancels the timer or in-flight request.
  const check = useQuery({
    queryKey: ["wfs-allocation-check", scope, account, store, allocation, selected?.address_id, deliveryDate, its],
    enabled: valid, retry: false, gcTime: 0, refetchOnMount: "always", refetchOnWindowFocus: false,
    queryFn: async ({ signal }) => {
      await new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(resolve, 250);
        signal.addEventListener("abort", () => { window.clearTimeout(timer); reject(signal.reason); }, { once: true });
      });
      const { data } = await allocationPreview(allocation, signal);
      if (!data.preview_hash || data.tickets.length !== allocation.shipment_count) {
        throw new Error("分箱结果不完整");
      }
      return data;
    },
  });
  const preview = valid && check.isSuccess && !check.isFetching ? check.data : undefined;
  const perform = async (kind: "preview" | "create", action: () => Promise<void>) => {
    setBusy(true); setError(undefined);
    try { await action(); } catch (e) { if (!(e && typeof e === "object" && "errorFields" in e)) setError(creationError(e, kind)); }
    finally { setBusy(false); }
  };
  const body = async (): Promise<CreationInput> => {
    const { its, delivery_date, remark } = await form.validateFields();
    const data = {
      ...input(), source_account_ref: row.order.source_account_ref, preview_hash: preview!.preview_hash,
      address_id: selected!.address_id, return_address: selected!.address, remark: remark?.trim() || undefined, its,
      expected_delivery_at: new Date(`${delivery_date}T00:00:00+08:00`).toISOString(),
    };
    const signature = JSON.stringify(data);
    if (key.current?.signature !== signature) key.current = { signature, key: crypto.randomUUID() };
    return { ...data, idempotency_key: key.current.key };
  };
  return <Modal open width={1160} style={{ top: 24, maxWidth: "calc(100vw - 32px)", paddingBottom: 0 }}
    styles={{
      // 标题和操作区在窄屏会换行，正文只占剩余空间。
      content: { display: "flex", flexDirection: "column", maxHeight: "calc(100dvh - 64px)", overflowY: "auto" },
      header: { height: "auto", flexShrink: 0 },
      body: { minHeight: 0, overflowY: "auto" },
      footer: { flexShrink: 0 },
    }}
    title={<Space wrap style={{ display: "flex", lineHeight: 1.4, overflowWrap: "anywhere" }}><span>{rows.length === 1 ? "创建 WFS 货件 · " + row.order.pk : "创建 WFS 货件"}</span>
      <Typography.Text type="secondary">{row.order.store_name ?? row.order.store_id} · {rows.length} 张系统打包单</Typography.Text></Space>} onCancel={onCancel} closable={!busy} maskClosable={!busy} footer={<div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" }}><Space wrap><Typography.Text role="status" type={preview ? "success" : "secondary"}>
      {!valid ? "请检查分配箱数" : check.isError ? "分箱核对失败，请重新核对" : preview ? "分箱已核对" : "正在核对分箱…"}
    </Typography.Text><Typography.Text type="secondary">模拟分箱不建单，确认创建会提交 Walmart。</Typography.Text></Space><Space wrap>
    <Button disabled={busy} onClick={onCancel}>取消</Button>
    <Button disabled={busy || !preview || !selected} onClick={() => void perform("preview", async () => {
      await form.validateFields();
      const result = preview!;
      modal.info({ title: "模拟分箱结果", okText: "知道了", content: <><p>共 {result.tickets.length} 票，{boxes} 箱，{result.tickets.reduce((sum, t) => sum + t.units, 0)} 件。</p>
        <p>本次模拟未占箱、未提交 Walmart，不会出现在「已创建货件」。正式建单请点击「确认创建」。</p></> });
    })}>模拟分箱</Button>
    {valid && check.isError && <Button disabled={busy} onClick={() => void check.refetch()}>重新核对</Button>}
    <InboundPreview noticeHost={noticeHost} its={!!its} key={JSON.stringify([scope, account, store, input(), selected?.address_id, deliveryDate])}
      disabled={busy || !preview || !defaultsReady || !selected || !deliveryDate || rows.some((r) => r.business_test)}
      allocation={allocation} preview={preview} account={account} selected={selected} deliveryDate={deliveryDate}
      storeName={row.order.store_name ?? store} />
    <Button aria-label="确认创建" type="primary" disabled={busy || !deliveryDate || rows.some((r) => r.business_test) || !valid || !preview || !selected || !createEnabled || !canSubmit || (!canBatch && preview.tickets.length > 1)} loading={busy}
      onClick={() => void perform("create", async () => onCreated((await createShipments(await body())).data))}>确认创建</Button>
  </Space></div>}>
    {context}
    <Form form={form} layout="vertical" initialValues={{ its: false }} disabled={busy} onValuesChange={() => { key.current = undefined; }}>
      <Row gutter={20}>
        <Col xs={24} md={14}><Form.Item label="货件类型" name="its" required><Radio.Group>
          <Radio value={false}>普通货件（由 Walmart 分仓）</Radio><Radio value={true}>ITS（中转仓，含转运费）</Radio>
        </Radio.Group></Form.Item></Col>
        <Col xs={24} md={10}><Form.Item label="备注" name="remark"><Input placeholder="填写本次货件备注（选填）" maxLength={300} /></Form.Item></Col>
        <Col xs={24} md={14}><Form.Item label="发货地址" required>
          <ShippingAddressSelect account={account} store={store} allowAdd={!!store && canSubmit} data={addresses.data} failed={addresses.isError}
            loading={addresses.isFetching} selected={selected} reload={() => void addresses.refetch()}
            onSelect={(c) => { setChoice(c); key.current = undefined; }} />
        </Form.Item></Col>
        <Col xs={24} md={10}><Form.Item name="delivery_date" label="预计到仓日期" rules={[{ required: true }]}><Input type="date" /></Form.Item></Col>
      </Row>
    </Form>
    <div ref={setNoticeHost} />
    {rows.some((r) => r.business_test) && <Alert type="info" message="测试单仅可模拟，不推送到店铺。" />}
    {capabilityAlert && <Alert type={defaultsFetching ? "info" : "warning"} showIcon message={capabilityAlert} />}
    {!canSubmit && <Alert type="info" showIcon message={previewOnlyText} />}
    {createEnabled && canSubmit && !canBatch && <Alert type="info" showIcon message="创建多票货件需要批量权限" />}
    {defaultsReady && defaults.data?.data && <Alert type="success" showIcon message={`已按${levelText[defaults.data.data.level]}带出预计到仓日期（今天 + ${defaults.data.data.ship_date_offset} 天）和 ITS；这里改只影响这一次，不改 WFS 店铺设置。`} />}
    {valid && check.isError && <Alert type="error" showIcon message={creationError(check.error, "preview")} />}
    {(error || defaults.error) && <Alert type="error" showIcon message={error ?? creationError(defaults.error, "defaults")} />}
    {selectedTotal > 9999 && split && <Alert type="warning" message="本次超过 9999 箱，请返回列表减少所选箱数。" />}
    <SelectedProducts rows={rows} boxes={boxes} />
    <Space wrap style={{ marginBlock: 16 }}>
      <label>本次发货箱数 <InputNumber aria-label="本次发货箱数" min={1} max={Math.min(availableBoxes, 9999)} precision={0} value={boxes} disabled={busy || split} onChange={(v) => { setBoxes(v ?? 0); if (counts.length === 1) setCounts([v ?? 0]); }} /></label>
      <label>计划货件数量 <InputNumber aria-label="计划货件数量" min={1} max={Math.max(boxes, 1)} precision={0} value={counts.length} disabled={busy} onChange={(v) => { if (v && Number.isInteger(v) && v <= boxes) { setCounts(Array.from({ length: v }, (_, i) => Math.floor(boxes / v) + (i < boxes % v ? 1 : 0))); } }} /></label>
    </Space>
    {(counts.length > 1 || preview) && <Table size="small" pagination={false} rowKey="number" scroll={{ x: "max-content" }} dataSource={counts.map((n, i) => ({ number: i + 1, boxes: n }))} columns={[
      { title: "计划货件", dataIndex: "number" },
      { title: "箱数", render: (_, r) => counts.length === 1 ? r.boxes : <InputNumber aria-label={`货件${r.number}箱数`} min={1} precision={0} value={r.boxes} disabled={busy} onChange={(v) => { setCounts((old) => old.map((n, i) => i === r.number - 1 ? v ?? 0 : n)); }} /> },
      { title: "商品件数", render: (_, r) => preview?.tickets[r.number - 1]?.units ?? "待核对" },
      { title: "实际箱子及箱规", render: (_, r) => preview?.tickets[r.number - 1]?.ranges.map((x) => <div key={`${x.line_id}-${x.start}`}>{x.pk} · {x.sku} · 第{x.line_no}行第{x.start}–{x.end}箱：{x.boxes}箱 × {x.units_per_box}件；{formatBoxDimensions(x)} / {formatBoxWeight(x)}</div>) ?? "待核对" },
    ]} />}
    <Typography.Paragraph type={valid ? undefined : "danger"}>已分配 {total} / 本次 {boxes} 箱；当前可发 {availableBoxes} 箱{preview ? `，本次安排后剩余 ${preview.remaining_boxes} 箱` : ""}</Typography.Paragraph>
    {preview && <Alert type="info" message="计划分几票和 Walmart 最终拆成几个货件可能不同。提交后结果暂时不明的，系统每 3 分钟回查一次，请不要重复创建。" />}
  </Modal>;
}
