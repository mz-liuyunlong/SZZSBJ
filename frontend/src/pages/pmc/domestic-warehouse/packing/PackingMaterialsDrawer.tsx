/** 耗材清单：纸箱 / 快递袋 / 打包单价。改价、填月价都是新增一条记录，旧记录保留；停用不删除。 */
import { Alert, Button, DatePicker, Drawer, Form, Input, InputNumber, Modal, Segmented, Space, Table, Tabs, Tag, message } from "antd";
import dayjs, { type Dayjs } from "dayjs";
import { useState } from "react";
import { BackendRequestError } from "@/api/backendApi";
import { materialReason, materialSource, usePackingMaterials, yuan, type MaterialKind, type PackingMaterial } from "./packingMaterialsApi";
import { warehouseError } from "./packingWarehouseApi";

interface Props { open: boolean; scope: string; onClose: () => void; /** 从「未设单价」提醒打开时，直接筛出未设单价的 */ unpricedOnly?: boolean }
type Dialog = { kind: "create"; material: MaterialKind } | { kind: "price"; material: PackingMaterial } | { kind: "labor" };
interface Values { length_cm?: number; width_cm?: number; height_cm?: number; color?: string; unit_price?: number; effective_from?: Dayjs; month?: Dayjs; reason?: string }

const errorText = (error: unknown) => {
  if (error instanceof BackendRequestError && error.status === 403) return "没有「维护耗材清单」权限";
  if (error instanceof BackendRequestError && error.status === 409) return materialReason("MATERIAL_SPEC_EXISTS");
  if (error instanceof BackendRequestError && error.status === 422) return "请检查尺寸、单价和日期";
  return warehouseError(error);
};

export default function PackingMaterialsDrawer({ open, scope, onClose, unpricedOnly = false }: Props) {
  const { query, write } = usePackingMaterials(scope, open);
  const [dialog, setDialog] = useState<Dialog>();
  // 「未设单价」筛选（Rocky 2026-11-05：现场新增的规格要能找出来补价；「仓库新增」筛选已去掉，来源列保留）
  const [show, setShow] = useState<"all" | "unpriced">(unpricedOnly ? "unpriced" : "all");
  const [form] = Form.useForm<Values>();
  const [messages, context] = message.useMessage();
  const data = query.data?.data;
  const manage = !!data?.can_manage;
  const close = () => { setDialog(undefined); form.resetFields(); };

  const submit = async () => {
    const v = await form.validateFields();
    const reason = v.reason?.trim() || null;
    try {
      if (dialog?.kind === "create") await write.mutateAsync({ kind: "create", body: { kind: dialog.material, length_cm: v.length_cm!, width_cm: v.width_cm!, height_cm: dialog.material === "carton" ? v.height_cm! : null, color: v.color?.trim() || null, unit_price: v.unit_price!, effective_from: v.effective_from!.format("YYYY-MM-DD"), reason } });
      else if (dialog?.kind === "price") {
        const result = await write.mutateAsync({ kind: "price", id: dialog.material.id, body: { unit_price: v.unit_price!, effective_from: v.effective_from!.format("YYYY-MM-DD"), reason } });
        const affected = result.data.affected_orders ?? 0; const newly = result.data.newly_priced_orders ?? 0;
        void messages.success(`已保存。影响 ${affected} 张打包单${newly ? `，其中 ${newly} 张从「待定价」变成有金额` : ""}；已审核冻结的单不变`, 6);
        close(); return;
      }
      else if (dialog?.kind === "labor") await write.mutateAsync({ kind: "labor", body: { month: v.month!.format("YYYY-MM"), unit_price: v.unit_price!, reason } });
      void messages.success("已保存，打包费按新单价重新计算");
      close();
    } catch (error) { void messages.error(errorText(error)); }
  };
  const toggle = async (m: PackingMaterial) => {
    try { await write.mutateAsync({ kind: "active", id: m.id, active: !m.is_active }); void messages.success(m.is_active ? "已停用，录入时不能再选" : "已启用"); }
    catch (error) { void messages.error(errorText(error)); }
  };

  const materialTable = (kind: MaterialKind) => <>
    {manage && <Button type="primary" onClick={() => { form.setFieldsValue({ effective_from: dayjs() }); setDialog({ kind: "create", material: kind }); }}>新增{kind === "carton" ? "纸箱" : "快递袋"}</Button>}
    {/* Rocky 2026-11-04：只留主表，不展示价格历史子表和生效日期（接口仍返回，数据不动）。 */}
    <Segmented size="small" style={{ marginLeft: manage ? 8 : 0 }} value={show} onChange={(v) => setShow(v as typeof show)} options={[
      { value: "all", label: "全部" },
      { value: "unpriced", label: `未设单价（${(data?.materials ?? []).filter((m) => m.kind === kind && m.price_missing).length}）` },
    ]} />
    <Table<PackingMaterial> size="small" rowKey="id" pagination={false} loading={query.isFetching}
      dataSource={(data?.materials ?? []).filter((m) => m.kind === kind && (show === "all" || m.price_missing))}
      columns={[
        { title: "规格（cm）", dataIndex: "spec" },
        ...(kind === "bag" ? [{ title: "颜色", dataIndex: "color", render: (v: string | null) => v ?? "—" }] : []),
        { title: "当前单价（元/个）", dataIndex: "current_price", render: (v: string | null, m: PackingMaterial) => m.price_missing ? <Tag color="gold">未设单价</Tag> : v === null ? <Tag color="warning">今天无生效单价</Tag> : yuan(v, 4) },
        { title: "来源", key: "source", render: (_: unknown, m: PackingMaterial) => <span>{m.source === "warehouse_custom" ? <Tag color="orange">仓库新增</Tag> : <Tag>正式录入</Tag>}<small>{materialSource(m).split(" · ").slice(1).join(" · ")}</small></span> },
        { title: "状态", dataIndex: "is_active", render: (v: boolean) => v ? <Tag color="success">启用</Tag> : <Tag>已停用</Tag> },
        ...(manage ? [{ title: "操作", key: "actions", render: (_: unknown, m: PackingMaterial) => <Space>
          <Button size="small" type={m.price_missing ? "primary" : "default"} onClick={() => { form.setFieldsValue({ effective_from: m.price_missing && m.created_at ? dayjs(m.created_at) : dayjs() }); setDialog({ kind: "price", material: m }); }}>{m.price_missing ? "设单价" : "改价"}</Button>
          <Button size="small" danger={m.is_active} loading={write.isPending} onClick={() => void toggle(m)}>{m.is_active ? "停用" : "启用"}</Button></Space> }] : []),
      ]} />
  </>;

  const labor = data?.labor_current;
  return <Drawer title="耗材清单" open={open} width={760} onClose={onClose} destroyOnHidden>{context}
    {query.error && <Alert type="error" showIcon message={errorText(query.error)} action={<Button onClick={() => void query.refetch()}>重试</Button>} />}
    {data && !manage && <Alert type="info" showIcon message="只读：维护耗材清单需要「维护耗材清单」权限" />}
    <Tabs items={[
      { key: "carton", label: "纸箱", children: materialTable("carton") },
      { key: "bag", label: "快递袋", children: materialTable("bag") },
      { key: "labor", label: "打包单价", children: <>
        {labor && <Alert type={labor.estimated ? "warning" : "success"} showIcon message={labor.unit_price === null ? `${labor.month} 还没有打包单价` : `${labor.month} 打包单价 ${yuan(labor.unit_price, 4)} 元/件${labor.estimated ? `（预估，沿用 ${labor.rate_month}）` : "（实际）"}`}
          description="人工打包费 = 打包单价 × 装箱件数，按打包完成所在月份取价。月底后填入本月实际单价，本月的打包费会跟着重算。" />}
        {manage && <Button type="primary" onClick={() => { form.setFieldsValue({ month: dayjs() }); setDialog({ kind: "labor" }); }}>填写月度单价</Button>}
        <Table size="small" rowKey={(r) => `${r.month}:${r.created_at}`} pagination={false} loading={query.isFetching} dataSource={data?.labor_rates ?? []}
          columns={[{ title: "月份", dataIndex: "month" }, { title: "单价（元/件）", dataIndex: "unit_price", render: (v) => yuan(v, 4) }, { title: "说明", dataIndex: "reason", render: (v) => v ?? "—" }, { title: "操作人", dataIndex: "created_by" }, { title: "填写时间", dataIndex: "created_at", render: (v: string) => dayjs(v).format("YYYY-MM-DD HH:mm") }]} />
      </> },
    ]} />
    <Modal open={!!dialog} title={dialog?.kind === "create" ? `新增${dialog.material === "carton" ? "纸箱" : "快递袋"}` : dialog?.kind === "price" ? `${dialog.material.price_missing ? "设单价" : "改价"}：${dialog.material.spec}` : "填写月度打包单价"}
      okText="保存" cancelText="取消" confirmLoading={write.isPending} onCancel={close} onOk={() => { void submit().catch(() => undefined); }} destroyOnHidden>
      <Form form={form} layout="vertical">
        {dialog?.kind === "create" && <Space wrap>
          <Form.Item name="length_cm" label="长（cm）" rules={[{ required: true }]}><InputNumber min={1} max={300} precision={2} /></Form.Item>
          <Form.Item name="width_cm" label="宽（cm）" rules={[{ required: true }]}><InputNumber min={1} max={300} precision={2} /></Form.Item>
          {dialog.material === "carton" && <Form.Item name="height_cm" label="高（cm）" rules={[{ required: true }]}><InputNumber min={1} max={300} precision={2} /></Form.Item>}
          {dialog.material === "bag" && <Form.Item name="color" label="颜色"><Input maxLength={32} placeholder="灰黑色" /></Form.Item>}
        </Space>}
        {dialog?.kind === "labor"
          ? <Form.Item name="month" label="月份" rules={[{ required: true }]}><DatePicker picker="month" /></Form.Item>
          : <Form.Item name="effective_from" label="生效日（北京时间）" rules={[{ required: true }]} extra={dialog?.kind === "price" && dialog.material.price_missing ? "这个规格还没有单价，生效日默认填它被新增的那天；不要晚于第一次使用的日子，否则那之前完成的单还是「待定价」" : "打包完成日在生效日当天及之后的单按新价算"}><DatePicker /></Form.Item>}
        <Form.Item name="unit_price" label={dialog?.kind === "labor" ? "单价（元/件）" : "单价（元/个）"} rules={[{ required: true }]}><InputNumber min={0} max={dialog?.kind === "labor" ? 1000 : 10000} precision={4} /></Form.Item>
        <Form.Item name="reason" label="说明"><Input.TextArea rows={2} maxLength={500} placeholder={dialog?.kind === "labor" ? "如：财务 11 月实际单价" : "如：供应商调价"} /></Form.Item>
      </Form>
    </Modal>
  </Drawer>;
}
