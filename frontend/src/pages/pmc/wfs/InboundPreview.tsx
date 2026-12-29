import { Alert, Button, Card, Col, Modal, Row, Select, Space, Spin, Table, Tag, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import { allocationPreview, type AllocationInput } from "./creationApi";
import { pendingPrefix } from "./pendingCreationApi";
import type { Candidate } from "./ShippingAddressSelect";

type Charge = { currency_code: string; amount: string };
type Item = { sku: string; gtin: string; units: number; fee: Charge | null };
type Destination = { node: string; fc: string; address: string; items: Item[]; fee: Charge | null };
type Plan = { status: "available" | "unavailable"; destinations: Destination[]; total_fee: Charge | null };
type Result = { ticket_number: number; units: number; ordinary: Plan; its: Plan };
type Props = { allocation: AllocationInput; disabled: boolean; account: string; selected?: Candidate;
  deliveryDate?: string; storeName: string };

function money(fee: Charge | null) {
  return fee ? fee.currency_code + " " + Number(fee.amount).toFixed(2) : "未提供";
}

function PlanView({ plan, its = false }: { plan: Plan; its?: boolean }) {
  const rows = plan.destinations;
  return <Card size="small" title={its ? "ITS 中转货件" : "普通货件"}
    extra={rows.length ? <Tag color={its ? "cyan" : "blue"}>{new Set(rows.map((d) => d.node)).size} 个目的仓</Tag> : null}>
    {!rows.length && <Typography.Text type="secondary">Walmart 未提供该方案</Typography.Text>}
    {!!rows.length && its && <Typography.Paragraph>预计转运费 <strong>{money(plan.total_fee)}</strong></Typography.Paragraph>}
    {rows.map((d, index) => <div key={d.node + ":" + index} style={{ marginBottom: 14 }}>
      <Space wrap><Typography.Text strong>{d.fc}</Typography.Text>
        <span>{d.items.reduce((n, item) => n + item.units, 0)} 件</span>
        {its && rows.length > 1 && <span>{money(d.fee)}</span>}</Space>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 6 }}>{d.address || "未提供仓库地址"}</Typography.Paragraph>
      <Table size="small" pagination={false} dataSource={d.items} rowKey={(item) => item.sku + ":" + item.gtin}
        columns={[
          { title: "SKU / GTIN", render: (_, item) => <div style={{ overflowWrap: "anywhere" }}>
            <strong>{item.sku}</strong><div>{item.gtin}</div></div> },
          { title: "分配件数", dataIndex: "units", align: "right", width: 90 },
          ...(its ? [{ title: "预计转运费", dataIndex: "fee", width: 120, render: money }] : []),
        ]} />
    </div>)}
  </Card>;
}

function failure(error: unknown) {
  if (error instanceof BackendRequestError) {
    if (error.status === 403) return "没有当前店铺的分仓预览权限。";
    if (error.status === 409) return "箱位、地址或店铺状态已变化，请刷新后重新核对。";
    if (error.code === "WFS_PREVIEW_ITEM_LIMIT") return "单票最多预览 20 个商品，请先分票。";
    if (error.status === 422) return "请核对商品、每箱件数、地址及预计到仓日期。";
    if (error.status === 429) return "预览请求过于频繁，请稍后重试。";
    if (error.code === "WFS_PREVIEW_RECEIPT_ONLY") return "网关只返回了回执，未收到分仓方案。请联系管理员核对店铺的 Walmart 云函数版本。本次预览未建单。";
    if (error.status === 502) return "Walmart 预览结果不完整或与本票不符，请稍后重试。";
  }
  return "暂时无法获取 Walmart 分仓预览，请稍后再试。";
}

export default function InboundPreview({ allocation, account, disabled, selected, deliveryDate, storeName }: Props) {
  const [open, setOpen] = useState(false);
  const [ticket, setTicket] = useState(1);
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => { active.current?.abort(); }, []);
  const many = allocation.shipment_count > 1;

  async function request() {
    if (disabled || !deliveryDate || !selected || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setLoading(true);
    setError("");
    setResult(undefined);
    try {
      const local = (await allocationPreview(allocation)).data;
      if (controller.signal.aborted) return;
      const body = { ...allocation, preview_hash: local.preview_hash, ticket_number: ticket,
        source_account_ref: account, address_id: selected.address_id, return_address: selected.address,
        expected_delivery_at: new Date(deliveryDate + "T00:00:00+08:00").toISOString(),
        idempotency_key: crypto.randomUUID() };
      const { data } = await backendRequest<Result>(pendingPrefix + "/inbound-preview", {
        method: "POST", body: JSON.stringify(body), signal: controller.signal,
      });
      if (data.ticket_number !== ticket || data.units !== local.tickets[ticket - 1]?.units) throw new Error("票号或件数不符");
      if (!controller.signal.aborted) setResult(data);
    } catch (e) {
      if (!controller.signal.aborted) setError(failure(e));
    } finally {
      if (active.current === controller) { setLoading(false); active.current = null; }
    }
  }

  function close() {
    active.current?.abort();
    active.current = null;
    setOpen(false);
    setLoading(false);
    setResult(undefined);
    setError("");
  }

  return <>
    <Button disabled={disabled || loading} onClick={() => { setOpen(true); if (!many) void request(); }}>预览分仓</Button>
    <Modal open={open} width={1100} title="Walmart 分仓预览" onCancel={close} footer={<Button onClick={close}>关闭</Button>}
      styles={{ body: { maxHeight: "70vh", overflowY: "auto" } }}>
      <Space wrap style={{ marginBlock: 12 }}>
        <strong>{storeName}</strong>
        {many && <Select aria-label="选择计划票" disabled={loading} value={ticket} style={{ width: 144 }}
          options={allocation.shipment_boxes.map((boxes, i) => ({ value: i + 1, label: "第 " + (i + 1) + " 票 · " + boxes + " 箱" }))}
          onChange={(n) => { setTicket(n); setError(""); setResult(undefined); }} />}
        {!many && <span>{allocation.shipping_boxes} 箱</span>}
        {result && <strong>{result.units} 件</strong>}
        {(many || error) && <Button disabled={disabled} type="primary" loading={loading} onClick={() => void request()}>
          {error ? "重新预览" : "预览本票"}</Button>}
      </Space>
      <Alert type="info" showIcon message="仅预览，不创建货件、不占箱。实际分仓和费用以正式建单为准。" />
      {loading && <div style={{ textAlign: "center", padding: 32 }}><Spin /> 正在获取 Walmart 分仓方案</div>}
      {error && <Alert type="error" showIcon message={error} />}
      {result && <Row gutter={[16, 12]} style={{ marginTop: 16 }}>
        <Col xs={24} md={12}><PlanView plan={result.ordinary} /></Col>
        <Col xs={24} md={12}><PlanView plan={result.its} its /></Col>
      </Row>}
    </Modal>
  </>;
}
