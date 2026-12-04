/** Draft carton rows are editable until completion; totals and prices are rechecked by the backend.
 * 原箱：手填尺寸，不收纸箱费；换箱：从耗材清单选纸箱，尺寸带出不可改。快递袋可不选。 */
import { Alert, Button, Checkbox, Col, Form, Input, InputNumber, Radio, Row, Select, Space, Typography, type FormInstance } from "antd";
import PackingPackageFields from "./PackingPackageFields";
import { bagsPerBox, estimateMaterialFee, materialLabel, usePackingMaterials, yuan, type PackingMaterial } from "./packingMaterialsApi";
import type { BoxInput, PackingWarehouseRow } from "./packingWarehouseTypes";
interface Props { row: PackingWarehouseRow; form: FormInstance; scope: string; hideReason?: boolean }

export default function PackingWarehouseBoxForm({ row, form, scope, hideReason }: Props) {
  const lines = Form.useWatch("lines", form) as BoxInput[] | undefined;
  const measure = Form.useWatch("measure_package", form) as boolean | undefined;
  const { query } = usePackingMaterials(scope);
  const materials = query.data?.data.materials ?? [];
  const byId = new Map(materials.map((m) => [m.id, m]));
  // A disabled material stays selectable only where this box already uses it.
  const kept = new Set((row.box_set?.lines ?? []).flatMap((l) => [l.carton_material_id, l.bag_material_id]).filter(Boolean) as string[]);
  const options = (kind: PackingMaterial["kind"]) => materials.filter((m) => m.kind === kind && (m.is_active || kept.has(m.id)))
    .map((m) => ({ value: m.id, label: `${materialLabel(m)} · ${yuan(m.current_price, 4)}` }));
  const total = (lines ?? []).reduce((n, line) => n + Number(line.boxes ?? 0) * Number(line.units_per_box ?? 0), 0);
  const estimate = estimateMaterialFee(lines, byId);
  return <>
    <Alert type={total > row.approved_quantity ? "error" : "info"} showIcon message={`审批 ${row.approved_quantity} 件 · 当前装箱 ${total} 件`} description="支持暂存实际装箱；少装在完成时选择原因，超量在完成时校验同 SKU 库存。原箱不收纸箱费，换箱按所选纸箱收费；快递袋一件一个，每箱袋数等于每箱件数。" />
    {query.error && <Alert type="warning" showIcon message="耗材清单加载失败，暂时不能选纸箱和快递袋" action={<Button size="small" onClick={() => void query.refetch()}>重试</Button>} />}
    <Form.List name="lines" rules={[{ validator: async (_, values) => { if (!values?.length || values.length > 20) throw new Error("需填写1至20行装箱"); } }]}>{(fields, { add, remove }, { errors }) => <>
      {fields.map(({ key, name, ...rest }) => {
        const current = lines?.[name];
        const carton = current?.carton_material_id ? byId.get(current.carton_material_id) : undefined;
        return <div className="domestic-packing__box-line" key={key}>
          <Row gutter={10}>
            <Col span={8}><Form.Item {...rest} name={[name, "packaging_mode"]} label={`第${name + 1}行包装`} rules={[{ required: true, message: "请选择原箱或换箱" }]}>
              <Radio.Group optionType="button" options={[{ value: "original", label: "原箱" }, { value: "replaced", label: "换箱" }]} /></Form.Item></Col>
            {current?.packaging_mode === "replaced" && <Col span={16}><Form.Item {...rest} name={[name, "carton_material_id"]} label="纸箱" rules={[{ required: true, message: "请选择纸箱" }]}>
              <Select showSearch optionFilterProp="label" loading={query.isFetching} options={options("carton")} placeholder="从耗材清单选纸箱" /></Form.Item></Col>}
          </Row>
          {current?.packaging_mode === "original" && <Row gutter={10}>{[{ key: "length_cm", label: "箱长（cm）" }, { key: "width_cm", label: "箱宽（cm）" }, { key: "height_cm", label: "箱高（cm）" }].map((field) => <Col span={8} key={field.key}><Form.Item name={[name, field.key]} label={field.label} rules={[{ required: true }]}><InputNumber min={1} max={300} precision={4} className="domestic-packing__input" /></Form.Item></Col>)}</Row>}
          {current?.packaging_mode === "replaced" && carton && <Typography.Text type="secondary">纸箱尺寸 {carton.spec} cm（取自耗材清单）</Typography.Text>}
          <Row gutter={10}>
            <Col span={5}><Form.Item {...rest} name={[name, "boxes"]} label="箱数" rules={[{ required: true }, { type: "integer", min: 1, max: 9999 }]}><InputNumber min={1} max={9999} precision={0} className="domestic-packing__input" /></Form.Item></Col>
            <Col span={6}><Form.Item {...rest} name={[name, "units_per_box"]} label="每箱件数" rules={[{ required: true }, { type: "integer", min: 1, max: 100000 }]}><InputNumber min={1} max={100000} precision={0} className="domestic-packing__input" /></Form.Item></Col>
            <Col span={6}><Form.Item {...rest} name={[name, "gross_weight_kg"]} label="单箱毛重（kg）" rules={[{ required: true }]}><InputNumber min={0.01} max={200} precision={4} className="domestic-packing__input" /></Form.Item></Col>
          </Row>
          <Row gutter={10}>
            <Col span={16}><Form.Item {...rest} name={[name, "bag_material_id"]} label="快递袋（不用可不选）">
              <Select allowClear showSearch optionFilterProp="label" loading={query.isFetching} options={options("bag")} placeholder="不用快递袋" /></Form.Item></Col>
            {/* Rocky 2026-11-04：一件一个袋，每箱袋数 = 每箱件数，只读联动；提交时按同一规则取值，后端也校验。 */}
            <Col span={8}><Form.Item label="每箱袋数（= 每箱件数）">
              <InputNumber aria-label={`第${name + 1}行每箱袋数`} value={bagsPerBox(current)} readOnly disabled className="domestic-packing__input" /></Form.Item></Col>
          </Row>
          <Button size="small" danger disabled={fields.length === 1} onClick={() => remove(name)}>删除第{name + 1}行</Button></div>;
      })}
      <Space><Button disabled={fields.length >= 20} onClick={() => add({ boxes: 1, bags_per_box: 0 })}>添加箱行</Button><Typography.Text type="secondary">最多20行；尾箱单独填写</Typography.Text></Space><Form.ErrorList errors={errors} />
    </>}</Form.List>
    <Typography.Paragraph type="secondary">本单包材费预估：{estimate === null ? "所选耗材没有当前单价" : yuan(estimate)}（按今天的单价；人工打包费按完成月份的打包单价另算）</Typography.Paragraph>
    {!hideReason && <Form.Item name="reason" label="数量差异原因" rules={[{ required: false, whitespace: true, max: 500 }]}><Input.TextArea rows={2} maxLength={500} placeholder="暂存备注（选填）；正式少装原因在打包完成时选择" /></Form.Item>}
    <Form.Item name="measure_package" valuePropName="checked"><Checkbox>补填本单单品包装尺寸和毛重（不修改产品资料）</Checkbox></Form.Item>
    {measure && <PackingPackageFields />}
  </>;
}
