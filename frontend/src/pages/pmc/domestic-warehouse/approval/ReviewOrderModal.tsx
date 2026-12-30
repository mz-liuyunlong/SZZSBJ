import { Alert, App, Form, Input, InputNumber, Modal, Select } from "antd";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { approvalErrorText, reviewTargets, submitReview } from "./packingApprovalApi";

export type ReviewRow = { id: string; version: number; pk: string | null; qty: number | null; gtin?: string | null };
type Props = { row: ReviewRow; action: "return" | "reapprove" | "switch"; close: () => void; saved: () => void };

export function ReviewOrderModal({ row, action, close, saved }: Props) {
  const { message } = App.useApp();
  const [form] = Form.useForm();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const targets = useQuery({ queryKey: ["packing-review", row.id, row.version], queryFn: ({ signal }) => reviewTargets(row.id, signal), enabled: action !== "return", gcTime: 0, retry: false });
  const value = Form.useWatch("target", form);
  const target = targets.data?.data.find(t => t.listing_version === value);
  const title = { return: "驳回修改", reapprove: "修改并重新审批", switch: "修改店铺" }[action];
  async function save() {
    const fields = await form.validateFields().catch(() => undefined);
    if (!fields || busy || (action !== "return" && !target)) return;
    setBusy(true);
    try {
      await submitReview(row.id, action, { version: row.version, idempotency_key: crypto.randomUUID(), reason: fields.reason.trim(),
        ...(target && { store_id: target.store_id, item_id: target.item_id, listing_version: target.listing_version, qty: fields.qty ?? row.qty }) });
      void message.success(action === "return" ? "已退回，请在审批记录中重新审批" : row.gtin !== target?.gtin ? "修改成功，请重新打印商品标签" : "修改成功");
      saved();
    } catch (e) { setError(approvalErrorText(e)); } finally { setBusy(false); }
  }
  return <Modal open title={title + " · " + row.pk} okText={title} confirmLoading={busy} onOk={save} onCancel={() => !busy && close()}>
    <Form form={form} layout="vertical" initialValues={{ qty: row.qty }}>
      {action === "return" ? <Alert type="info" message="保留原打包单号、库存预留和装箱记录，重新审批前暂停打包与建货件。" /> :
        <Form.Item label="目标店铺 / ItemID / MSKU / GTIN" name="target" rules={[{ required: true }]}>
          <Select showSearch optionFilterProp="label" loading={targets.isFetching} notFoundContent="没有同 SKU 且 GTIN 有效的商品"
            options={targets.data?.data.map(t => ({ value: t.listing_version, label: [t.store_name ?? t.store_id, t.item_id, t.msku, t.gtin].join(" / ") }))} />
        </Form.Item>}
      {target && target.gtin !== row.gtin && <Alert showIcon type="warning" message="GTIN 已变化，修改后请重新打印商品标签。" />}
      {action === "reapprove" && <Form.Item name="qty" label="审批数量" extra="修改数量后需重新核对装箱并完成打包。" rules={[{ required: true }]}><InputNumber min={1} precision={0} /></Form.Item>}
      <Form.Item name="reason" label="操作原因" rules={[{ required: true, whitespace: true }]}><Input.TextArea maxLength={500} /></Form.Item>
      {(error || targets.error) && <Alert type="error" message={error || approvalErrorText(targets.error)} />}
    </Form>
  </Modal>;
}
