/** 延迟备注就地编辑（Rocky 2026-11-05：在列里直接编辑，操作列不再放按钮）。
 * 点单元格弹出原因分类 + 说明，保存走原来的延迟备注接口和权限（packing-note）。 */
import { EditOutlined } from "@ant-design/icons";
import { Button, Form, Input, Popover, Select, Space, Tag } from "antd";
import { useState } from "react";
import { noteCategories, type NoteCategory, type PackingWarehouseRow } from "./packingWarehouseTypes";

interface Props {
  row: PackingWarehouseRow; editable: boolean; busy: boolean;
  onSave: (row: PackingWarehouseRow, fields: { category: NoteCategory; text: string }) => Promise<boolean>;
}

export default function PackingNoteCell({ row, editable, busy, onSave }: Props) {
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<{ category: NoteCategory; text?: string }>();
  const note = row.current_note;
  const shown = note ? <Space direction="vertical" size={0}><Tag color={note.resolved ? "success" : "warning"}>{note.category_label}</Tag><span>{note.text}</span></Space> : <span>—</span>;
  if (!editable) return shown;
  const save = async () => {
    const values = await form.validateFields();
    if (await onSave(row, { category: values.category, text: values.text?.trim() ?? "" })) setOpen(false);
  };
  const content = <Form form={form} layout="vertical" style={{ width: 280 }} initialValues={{ category: note && !note.resolved ? note.category : undefined, text: note && !note.resolved ? note.text : undefined }}>
    <Form.Item name="category" label="原因分类" rules={[{ required: true, message: "请选择原因分类" }]}>
      <Select options={noteCategories.map((item) => ({ ...item, disabled: item.value === "resolved" && (!note || note.resolved) }))} />
    </Form.Item>
    <Form.Item noStyle shouldUpdate={(a, b) => a.category !== b.category}>{({ getFieldValue }) =>
      <Form.Item name="text" label="说明" rules={[{ required: getFieldValue("category") === "other", whitespace: true, min: getFieldValue("category") === "other" ? 2 : undefined, max: 500 }]}>
        <Input.TextArea rows={3} maxLength={500} />
      </Form.Item>}
    </Form.Item>
    <Space style={{ justifyContent: "flex-end", width: "100%" }}>
      <Button size="small" onClick={() => setOpen(false)}>取消</Button>
      <Button size="small" type="primary" loading={busy} onClick={() => void save().catch(() => undefined)}>保存</Button>
    </Space>
  </Form>;
  return <Popover trigger="click" open={open} onOpenChange={setOpen} title="延迟备注" content={content} destroyOnHidden>
    <div className="domestic-packing__note-cell" role="button" tabIndex={0} aria-label={`编辑 ${row.pk} 延迟备注`} title="点击编辑延迟备注">
      {shown}<EditOutlined className="domestic-packing__note-edit" />
    </div>
  </Popover>;
}
