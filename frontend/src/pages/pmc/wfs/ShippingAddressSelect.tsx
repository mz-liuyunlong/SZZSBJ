import { Button, Col, Form, Input, Modal, Row, Select, Typography } from "antd";
import type { Page } from "./shippingAddressApi";
import { useState } from "react";
import { backendRequest } from "@/api/backendApi";
import { pendingPrefix } from "./pendingCreationApi";
import type { ReturnAddress } from "./storeSettingsApi";

export type Address = ReturnAddress & { address_line2?: string };
export type Candidate = { address_id: string; address: Address; use_count: number; last_used_at: string | null };
const url = pendingPrefix + "/shipping-addresses";
const date = (v: string) => new Date(v).toLocaleDateString("sv-SE", { timeZone: "Asia/Taipei" });
const label = (a: Address) => [a.address_line1, a.address_line2, a.city, a.state_code, a.postal_code].filter(Boolean).join(", ");
type Props = { account: string; store: string; allowAdd: boolean; data?: Page; loading: boolean; failed: boolean;
  selected?: Candidate; onSelect: (c: Candidate) => void; reload: () => void };

export default function ShippingAddressSelect({ account, store, allowAdd, selected, onSelect, data, loading, failed, reload }: Props) {
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [form] = Form.useForm<Address>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);
  const options = [...(data?.items ?? [])];
  if (selected && !options.some((x) => x.address_id === selected.address_id)) options.unshift(selected);
  async function save(values: Address) {
    if (saving) return;
    setSaving(true);
    setError(false);
    try {
      const result = await backendRequest<Candidate>(url, { method: "POST", body: JSON.stringify({
        ...values, address_line2: values.address_line2?.trim() || undefined, country_code: "US", store_id: store, source_account_ref: account,
      }) });
      onSelect(result.data);
      setAdding(false);
      form.resetFields();
      reload();
    } catch { setError(true); } finally { setSaving(false); }
  }
  return <>
    <Select style={{ width: "100%" }} aria-label="发货地址" showSearch optionFilterProp="label" placeholder="搜索街道、城市、州或邮编"
      open={open} onOpenChange={setOpen} loading={loading} virtual={false} value={selected?.address_id}
      notFoundContent={loading ? "正在读取本店地址" : failed ? "地址加载失败" : "暂无匹配地址"}
      options={options.map((c) => ({ value: c.address_id, label: label(c.address), candidate: c }))}
      onChange={(_, option) => { if (option && !Array.isArray(option)) onSelect(option.candidate); }}
      optionRender={({ data: { candidate: c } }) => <div><strong>{c.address.city} {c.address.state_code}</strong> · {label(c.address)}
        <div><Typography.Text type="secondary">本店使用 {c.use_count} 次{c.last_used_at && " · 最近使用 " + date(c.last_used_at)}</Typography.Text></div></div>}
      popupRender={(menu) => <>{menu}<div style={{ borderTop: "1px solid #eee" }} onMouseDown={(e) => e.preventDefault()}>
        {allowAdd && <Button type="link" onClick={() => { setOpen(false); setAdding(true); setError(false); }}>＋ 新增发货地址</Button>}
        <Typography.Text type="secondary">所选发货地址同时用作退货地址</Typography.Text>
        {failed && <Button type="link" onClick={reload}>重试</Button>}
        {data?.first_used_at && data.last_used_at && <div>已同步货件日期 {date(data.first_used_at)} 至 {date(data.last_used_at)}</div>}
      </div></>} />
    <Modal open={adding} title="新增发货地址" okText="保存并选用" cancelText="取消" onCancel={() => !saving && setAdding(false)}
      onOk={() => form.submit()} confirmLoading={saving} destroyOnHidden>
      <Form layout="vertical" form={form} disabled={saving} onFinish={save} preserve={false}>
        <Typography.Paragraph>仅保存至本店地址簿，发货地址同时用作退货地址。</Typography.Paragraph>
        <Form.Item name="address_line1" label="街道地址" rules={[{ required: true, whitespace: true }]}><Input maxLength={200} /></Form.Item>
        <Form.Item name="address_line2" label="地址第二行（选填）"><Input maxLength={200} placeholder="楼栋、房间号等" /></Form.Item>
        <Row gutter={12}>
          <Col span={11}><Form.Item name="city" label="城市" rules={[{ required: true, whitespace: true }]}><Input maxLength={100} /></Form.Item></Col>
          <Col span={5}><Form.Item name="state_code" label="州代码" normalize={(v: string) => v.toUpperCase()} rules={[{ required: true, pattern: /^[A-Z]{2}$/ }]}><Input maxLength={2} /></Form.Item></Col>
          <Col span={8}><Form.Item name="postal_code" label="邮编" rules={[{ required: true, pattern: /^[0-9]{5}(-[0-9]{4})?$/ }]}><Input maxLength={10} /></Form.Item></Col>
        </Row>
        {error && <Typography.Text type="danger">保存失败，请核对美国地址、州代码及权限后重试。</Typography.Text>}
      </Form>
    </Modal>
  </>;
}
