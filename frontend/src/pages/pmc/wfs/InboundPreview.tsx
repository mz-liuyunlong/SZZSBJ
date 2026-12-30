import { Alert, Button, Select, Space, Spin, Table, Tag, Typography } from "antd";
import { useQuery } from "@tanstack/react-query";
import { DestinationTags } from "./DestinationTags";
import type { DestinationInfo } from "./destinationTypes";
import { useId, useState } from "react";
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import type { AllocationPreview, AllocationInput } from "./creationApi";
import { pendingPrefix } from "./pendingCreationApi";
import type { Candidate } from "./ShippingAddressSelect";

type Charge = { currency_code: string; amount: string };
type Item = { sku: string; gtin: string; units: number; fee: Charge | null };
type Destination = { destination_info?: DestinationInfo; node: string; fc: string; address: string; items: Item[]; fee: Charge | null };
type Plan = { status: "available" | "unavailable"; destinations: Destination[]; total_fee: Charge | null };
type Result = { ticket_number: number; units: number; ordinary: Plan; its: Plan };
type Props = { its: boolean; allocation: AllocationInput; preview?: AllocationPreview; busy: boolean; account: string; selected: Candidate;
  deliveryDate: string };

function money(fee: Charge | null) {
  return fee ? fee.currency_code + " " + Number(fee.amount).toFixed(2) : "未提供";
}

function PlanView({ plan, its, ticket }: { plan: Plan; its: boolean; ticket: number }) {
  const rows = plan.destinations;
  if (!rows.length) return <Alert showIcon type="info" message={`第 ${ticket} 票 · Walmart 未提供当前方案，目的仓待确认`} />;
  const unusual = rows.filter(d => d.destination_info?.status === "exception");
  const bulky = rows.some(d => d.destination_info?.kind === "bulky");
  const count = new Set(rows.map(d => d.node)).size;
  return <>
    <Space wrap style={{ marginBlock: 6 }}>
      <strong>第 {ticket} 票 · {its ? "ITS" : "普通货件"}</strong>
      <Tag color={count > 1 ? "orange" : "blue"}>{count} 个目的仓</Tag>
      {its && <span>预计转运费 <strong>{money(plan.total_fee)}</strong></span>}
    </Space>
    {(unusual.length > 0 || bulky) && <Alert showIcon type="warning" message={<>
      {unusual.length > 0 && <b>分仓异常，非默认仓 LAX2T：{unusual.map(d => d.fc).join("、")}。</b>}
      {bulky && "请核对大件商品尺寸及运费。"}可继续创建，实际目的仓以 Walmart 建单结果为准。
    </>} />}
    <Table<Destination> size="small" pagination={false} dataSource={rows} rowKey="node" scroll={{ x: 660 }}
      columns={[
        { title: "目的仓", width: "42%", render: (_, d) => <>
          <Space wrap><strong>{d.fc}</strong><DestinationTags info={d.destination_info} /></Space>
          <div><Typography.Text type="secondary">{d.address || "未提供仓库地址"}</Typography.Text></div>
        </> },
        { title: "SKU / GTIN", render: (_, d) => d.items.map(item =>
          <div key={item.sku + ":" + item.gtin} style={{ overflowWrap: "anywhere" }}>
            <strong>{item.sku}</strong> · {item.gtin} · {item.units} 件
            {its && d.items.length > 1 && " · " + money(item.fee)}
          </div>) },
        { title: "分配件数", width: 96, align: "right", render: (_, d) => d.items.reduce((n, item) => n + item.units, 0) },
        ...(its && rows.length > 1 ? [{ title: "预计转运费", dataIndex: "fee", width: 120, render: money }] : []),
      ]} />
  </>;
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

export default function InboundPreview({ its, allocation, preview, account, busy, selected, deliveryDate }: Props) {
  const [ticket, setTicket] = useState(1);
  // One Walmart response contains both plans. Reuse it only within this form and allocation.
  const session = useId();
  const units = preview?.tickets[ticket - 1]?.units;
  const query = useQuery({
    queryKey: ["wfs-inbound-preview", session, preview?.preview_hash, ticket, units],
    enabled: !!preview && units != null && !busy,
    retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false, staleTime: Infinity, gcTime: 60000,
    queryFn: async ({ signal }) => {
      const body = { ...allocation, preview_hash: preview!.preview_hash, ticket_number: ticket,
        source_account_ref: account, address_id: selected.address_id, return_address: selected.address,
        expected_delivery_at: new Date(deliveryDate + "T00:00:00+08:00").toISOString(),
        idempotency_key: crypto.randomUUID() };
      const { data } = await backendRequest<Result>(pendingPrefix + "/inbound-preview", {
        method: "POST", body: JSON.stringify(body), signal,
      });
      if (data.ticket_number !== ticket || data.units !== units) throw new Error("票号或件数不符");
      return data;
    },
  });
  if (!preview) return null;
  const result = query.isSuccess ? query.data : undefined;
  const plan = its ? result?.its : result?.ordinary;
  return <section aria-label="Walmart 分仓预览" style={{ marginBottom: 12 }}>
    <Space wrap>
      <Typography.Text strong>Walmart 分仓预览</Typography.Text>
      {allocation.shipment_count > 1 && <Select aria-label="选择计划票" disabled={busy} value={ticket} style={{ width: 160 }}
        options={allocation.shipment_boxes.map((boxes, i) => ({ value: i + 1, label: "第 " + (i + 1) + " 票 · " + boxes + " 箱" }))}
        onChange={setTicket} />}
      <Typography.Text type="secondary">不占箱、不建单，实际分仓和费用以正式建单为准。</Typography.Text>
    </Space>
    {query.isFetching && <div><Spin size="small" /> 正在获取 {its ? "ITS" : "普通货件"} 分仓方案</div>}
    {query.isError && <Alert type="warning" showIcon message={failure(query.error)}
      action={<Button disabled={busy} onClick={() => void query.refetch()}>重新预览</Button>} />}
    {plan && <PlanView plan={plan} its={its} ticket={ticket} />}
  </section>;
}
