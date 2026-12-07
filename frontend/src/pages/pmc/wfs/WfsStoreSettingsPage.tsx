/**
 * PMC 设置 · WFS 店铺设置（Rocky 2026-12-08：第一期只做这一页；待创建货件页右上角按钮跳到这里）。
 * 第一行「全部店铺通用」，下面各店铺；店铺没单独设置就沿用通用，通用也没设就用系统默认值。
 * 建货件时自动带出这里的值，建货件弹窗里改的只影响那一次。有「维护 WFS 店铺设置」权限才能编辑。
 */
import { Alert, Button, Card, Checkbox, Form, Input, InputNumber, Modal, Select, Space, Table, Tag, Typography, message } from "antd";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import EmptyState from "@/shared/states/EmptyState";
import {
  carrierOptions, isCommon, listStoreSettings, saveStoreSettings, sourceLabel, storeSettingsError, transportOptions,
  type DefaultValues, type StoreDefaultsRow,
} from "./storeSettingsApi";

const label = (options: { value: string; label: string }[], value: string) => options.find((o) => o.value === value)?.label ?? value;
const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—";
const address = (r: StoreDefaultsRow) => r.return_address
  ? `${r.return_address.address_line1}, ${r.return_address.city}, ${r.return_address.state_code} ${r.return_address.postal_code}`
  : undefined;

interface FormValues extends Omit<DefaultValues, "return_address"> {
  address_line1?: string; city?: string; state_code?: string; postal_code?: string; reason?: string;
}
const addressKeys = ["address_line1", "city", "state_code", "postal_code"] as const;

export default function WfsStoreSettingsPage({ page }: { page: NavigationPage }) {
  const client = useQueryClient();
  const [messages, holder] = message.useMessage();
  const [editing, setEditing] = useState<StoreDefaultsRow>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [form] = Form.useForm<FormValues>();
  const query = useQuery({ queryKey: ["wfs-store-settings"], queryFn: ({ signal }) => listStoreSettings(signal), retry: false });
  const common = query.data?.data.common ?? [];
  const rows = [...common, ...(query.data?.data.items ?? [])];
  const canManage = query.data?.data.can_manage ?? false;
  const many = common.length > 1;
  const edit = (row: StoreDefaultsRow) => {
    setError(undefined);
    setEditing(row);
    form.setFieldsValue({ ...row, ...(row.return_address ?? {}), reason: "" });
  };
  const save = async () => {
    const { address_line1, city, state_code, postal_code, reason, ...values } = await form.validateFields();
    const filled = [address_line1, city, state_code, postal_code].some(Boolean);
    const returnAddress = filled
      ? { address_line1: address_line1 ?? "", city: city ?? "", state_code: state_code ?? "", postal_code: postal_code ?? "", country_code: "US" as const }
      : null;
    const target = editing!;
    setBusy(true); setError(undefined);
    try {
      await saveStoreSettings(target.store_id, { ...values, return_address: returnAddress, reason, ...(isCommon(target) ? { source_account_ref: target.source_account_ref } : {}) });
      await client.invalidateQueries({ queryKey: ["wfs-store-settings"] });
      setEditing(undefined);
      void messages.success(isCommon(target) ? "已保存，没有单独设置的店铺都会沿用" : "已保存，之后建这家店的货件会自动带出");
    } catch (e) {
      setError(storeSettingsError(e));
    } finally {
      setBusy(false);
    }
  };
  // 退货地址：可不填；填了任何一项就四项都要填全（Walmart 要完整地址）。
  const addressRule = (what: string, pattern?: RegExp) =>
    ({ getFieldValue }: { getFieldValue: (k: string) => unknown }) => ({
      validator: (_: unknown, v?: string) => {
        const any = addressKeys.some((k) => getFieldValue(k));
        if (!any) return Promise.resolve();
        if (!v) return Promise.reject(new Error(`请填写${what}`));
        return !pattern || pattern.test(v) ? Promise.resolve() : Promise.reject(new Error(what));
      },
    });
  // 帮助只用顶栏那一个（导航里配了 helpUrl），页面上不再放帮助按钮（Rocky 2026-11-04）。
  return <PageShell page={page}>
    {holder}
    <Card size="small">
      <Typography.Paragraph type="secondary">
        第一行「全部店铺通用」对所有店铺生效；某个店铺不一样（比如退货地址不同、不能选 ITS）才单独编辑那一行。
        建 WFS 货件时自动带出，建货件弹窗里改了只影响那一次。通用也没设置时用系统默认（LTL 零担、发货日往后 15 天、每托盘 16 箱、自有承运人）。
        {!canManage && query.data && " 你没有「维护 WFS 店铺设置」权限，只能查看。"}
      </Typography.Paragraph>
      {query.error && <Alert type="error" showIcon message={storeSettingsError(query.error)} action={<Button size="small" onClick={() => void query.refetch()}>重试</Button>} />}
      <Table<StoreDefaultsRow> size="small" bordered rowKey={(r) => `${r.source_account_ref}:${r.store_id}`} loading={query.isFetching} dataSource={rows} pagination={false} scroll={{ x: 1180 }}
        locale={{ emptyText: <EmptyState title="暂无店铺" description={query.error ? "加载失败，请重试" : "当前账号下没有可设置的店铺"} compact /> }}
        columns={[
          { title: "店铺", width: 200, fixed: "left", render: (_, r) => isCommon(r)
            ? <Space direction="vertical" size={0}><Typography.Text strong>全部店铺通用</Typography.Text>{many && <Typography.Text type="secondary">{r.source_account_ref}</Typography.Text>}</Space>
            : <Space direction="vertical" size={0}><span>{r.store_name ?? r.store_id}</span><Typography.Text type="secondary">{r.store_id}</Typography.Text></Space> },
          { title: "来源", width: 150, render: (_, r) => <Tag color={sourceLabel(r).color} bordered={false}>{sourceLabel(r).text}</Tag> },
          { title: "运输方式", width: 100, render: (_, r) => label(transportOptions, r.transport) },
          { title: "发货日往后", width: 100, align: "right", render: (_, r) => `${r.ship_date_offset} 天` },
          { title: "每托盘箱数 / 混装箱数", width: 150, align: "right", render: (_, r) => `${r.pallet_boxes} / ${r.mixed_boxes}` },
          { title: "承运人", width: 150, render: (_, r) => label(carrierOptions, r.carrier_opt) },
          { title: "ITS", width: 64, render: (_, r) => r.its ? "是" : "否" },
          { title: "退货地址", width: 260, render: (_, r) => address(r) ?? <Typography.Text type="secondary">未设置，建货件时手填</Typography.Text> },
          { title: "最后修改", width: 150, render: (_, r) => r.updated_by ? <Space direction="vertical" size={0}><span>{r.updated_by_name ?? r.updated_by}</span><Typography.Text type="secondary">{time(r.updated_at)}</Typography.Text></Space> : "—" },
          { title: "操作", width: 80, fixed: "right", render: (_, r) => canManage ? <Button type="link" size="small" onClick={() => edit(r)}>编辑</Button> : <Typography.Text type="secondary">只读</Typography.Text> },
        ]} />
    </Card>
    <Modal open={!!editing} width={640} title={`编辑建货件默认值 · ${editing && isCommon(editing) ? "全部店铺通用" : editing?.store_name ?? editing?.store_id ?? ""}`} okText="保存" confirmLoading={busy} onOk={() => void save().catch(() => undefined)} onCancel={() => setEditing(undefined)} destroyOnClose>
      {error && <Alert type="error" showIcon message={error} />}
      <Form form={form} layout="vertical" disabled={busy}>
        <Space wrap align="start">
          <Form.Item name="transport" label="运输方式" rules={[{ required: true }]}><Select style={{ width: 160 }} options={transportOptions} /></Form.Item>
          <Form.Item name="carrier_opt" label="承运人" rules={[{ required: true }]}><Select style={{ width: 180 }} options={carrierOptions} /></Form.Item>
          <Form.Item name="ship_date_offset" label="发货日往后（天）" rules={[{ required: true }]}><InputNumber min={0} max={120} precision={0} /></Form.Item>
          <Form.Item name="pallet_boxes" label="每托盘箱数" rules={[{ required: true }]}><InputNumber min={1} max={100} precision={0} /></Form.Item>
          <Form.Item name="mixed_boxes" label="混装箱数" rules={[{ required: true }]}><InputNumber min={0} max={1000} precision={0} /></Form.Item>
        </Space>
        <Form.Item name="its" valuePropName="checked"><Checkbox>默认选择 ITS</Checkbox></Form.Item>
        <Typography.Text strong>退货地址（可不填；填就要填全）</Typography.Text>
        <Form.Item name="address_line1" label="街道地址" dependencies={["city", "state_code", "postal_code"]} rules={[addressRule("街道地址")]}><Input maxLength={200} /></Form.Item>
        <Space wrap align="start">
          <Form.Item name="city" label="城市" dependencies={["address_line1", "state_code", "postal_code"]} rules={[addressRule("城市")]}><Input maxLength={100} /></Form.Item>
          <Form.Item name="state_code" label="州代码" normalize={(v: string) => v?.toUpperCase()} dependencies={["address_line1", "city", "postal_code"]} rules={[addressRule("两位州代码", /^[A-Z]{2}$/)]}><Input maxLength={2} /></Form.Item>
          <Form.Item name="postal_code" label="邮编" dependencies={["address_line1", "city", "state_code"]} rules={[addressRule("5 位邮编", /^\d{5}(-\d{4})?$/)]}><Input maxLength={10} /></Form.Item>
        </Space>
        <Form.Item name="reason" label="修改原因（选填）"><Input maxLength={500} /></Form.Item>
      </Form>
    </Modal>
  </PageShell>;
}
