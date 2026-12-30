/** Draft carton rows are editable until completion; totals and prices are rechecked by the backend.
 * 原箱：尺寸可改，不收纸箱费；选原箱时把领星产品管理的外箱规格带入空着的格子（中台 2026-12-12）。
 * 换箱：从耗材清单选纸箱，尺寸带出不可改。快递袋可不选。 */
import { Alert, Button, Checkbox, Col, Divider, Form, Input, InputNumber, Modal, Radio, Row, Select, Space, Typography, message, type FormInstance } from "antd";
import { useState, type ReactNode } from "react";
import { adjustCartons } from "./adjustCartons";
import { formatMeasurement } from "./packingMeasurement";
import { BackendRequestError } from "@/api/backendApi";
import PackingPackageFields from "./PackingPackageFields";
import { bagsPerBox, estimateMaterialFee, materialLabel, materialReason, usePackingMaterials, yuan, type MaterialKind, type PackingMaterial } from "./packingMaterialsApi";
import type { BoxInput, PackingWarehouseRow } from "./packingWarehouseTypes";
interface Props { row: PackingWarehouseRow; form: FormInstance; scope: string; hideReason?: boolean }

export default function PackingWarehouseBoxForm({ row, form, scope, hideReason }: Props) {
  const lines = Form.useWatch("lines", form) as BoxInput[] | undefined;
  const measure = Form.useWatch("measure_package", form) as boolean | undefined;
  const { query, custom } = usePackingMaterials(scope);
  const materials = query.data?.data.materials ?? [];
  const canCustom = !!query.data?.data.can_create_custom;
  const byId = new Map(materials.map((m) => [m.id, m]));
  // 自定义规格（Rocky 2026-11-05）：有「新增自定义耗材规格」权限的人在下拉末尾可以新增，不带价格。
  const [customFor, setCustomFor] = useState<{ line: number; kind: MaterialKind }>();
  const [customForm] = Form.useForm<{ length_cm?: number; width_cm?: number; height_cm?: number; color?: string; unit_price?: number | null }>();
  const [messages, context] = message.useMessage();
  const saveCustom = async () => {
    if (!customFor) return;
    const v = await customForm.validateFields();
    try {
      const result = (await custom.mutateAsync({ kind: customFor.kind, length_cm: v.length_cm!, width_cm: v.width_cm!, height_cm: customFor.kind === "carton" ? v.height_cm! : null, color: v.color?.trim() || null, order_id: row.id, unit_price: v.unit_price ?? null })).data;
      form.setFieldValue(["lines", customFor.line, customFor.kind === "carton" ? "carton_material_id" : "bag_material_id"], result.material_id);
      void messages[result.created && v.unit_price == null ? "warning" : "success"](!result.created ? "清单里已有这个规格，已直接选上（单价按耗材清单）" : v.unit_price == null ? "已新增到耗材清单，还没有单价，打包费暂时算不出；维护人每天会收到「未设单价」提醒" : "已新增到耗材清单，单价从今天起生效");
      setCustomFor(undefined); customForm.resetFields();
    } catch (error) {
      void messages.error(error instanceof BackendRequestError && error.status === 403 ? "没有「新增自定义耗材规格」权限" : error instanceof BackendRequestError && error.status === 409 ? materialReason("MATERIAL_DISABLED") : "新增失败，请检查尺寸后重试");
    }
  };
  const customMenu = (line: number, kind: MaterialKind) => (menu: ReactNode) => <>{menu}{canCustom && <><Divider style={{ margin: "4px 0" }} />
    <Button type="link" block onClick={() => { customForm.resetFields(); setCustomFor({ line, kind }); }}>+ 自定义规格</Button></>}</>;
  // A disabled material stays selectable only where this box already uses it.
  const kept = new Set((row.box_set?.lines ?? []).flatMap((l) => [l.carton_material_id, l.bag_material_id]).filter(Boolean) as string[]);
  const options = (kind: PackingMaterial["kind"]) => materials.filter((m) => m.kind === kind && (m.is_active || kept.has(m.id)))
    .map((m) => ({ value: m.id, label: `${materialLabel(m)} · ${m.current_price === null ? "未设单价" : yuan(m.current_price, 4)}` }));
  const unpriced = new Set((lines ?? []).flatMap((l) => [l.packaging_mode === "replaced" ? l.carton_material_id : null, l.bag_material_id])
    .filter((id): id is string => !!id && byId.get(id)?.current_price === null));
  const total = (lines ?? []).reduce((n, line) => n + Number(line.boxes ?? 0) * Number(line.units_per_box ?? 0), 0);
  const [adjusting, setAdjusting] = useState(false);
  const [target, setTarget] = useState<number | null>(null);
  const estimate = estimateMaterialFee(lines, byId);
  const spec = row.lingxing_carton;
  // 只带入表单允许范围内的值（与下面各格子的校验一致）；0、超范围都不带（#434 审核 P2-1）。
  const inRange = (value: number | string | null | undefined, min: number, max: number) => {
    const n = value == null || value === "" ? NaN : Number(value);
    return Number.isFinite(n) && n >= min && n <= max ? n : null;
  };
  const lxCarton = spec ? {
    length_cm: inRange(spec.length_cm, 1, 300), width_cm: inRange(spec.width_cm, 1, 300), height_cm: inRange(spec.height_cm, 1, 300),
    gross_weight_kg: inRange(spec.gross_weight_kg, 0.01, 200),
    units_per_box: spec.units_per_box != null && Number.isInteger(spec.units_per_box) ? inRange(spec.units_per_box, 1, 100000) : null,
  } : null;
  const hasCarton = !!lxCarton && Object.values(lxCarton).some((value) => value != null);
  const specText = lxCarton && hasCarton
    ? `${formatMeasurement(lxCarton.length_cm)}×${formatMeasurement(lxCarton.width_cm)}×${formatMeasurement(lxCarton.height_cm)} cm，每箱 ${lxCarton.units_per_box ?? "—"} 件，毛重 ${formatMeasurement(lxCarton.gross_weight_kg)} kg` : "";
  /** 选「原箱」：领星外箱规格只填进空着的格子，已经填了的不动；「—」的不带。 */
  const fillCarton = (line: number) => {
    if (!lxCarton) return;
    const current = (form.getFieldValue(["lines", line]) ?? {}) as BoxInput;
    const empty = (value: unknown) => value === undefined || value === null || value === "";
    const next: Partial<BoxInput> = {};
    for (const key of ["length_cm", "width_cm", "height_cm", "gross_weight_kg", "units_per_box"] as const) {
      const value = lxCarton[key];
      if (empty(current[key]) && value != null) (next as Record<string, number>)[key] = value;
    }
    if (Object.keys(next).length) form.setFieldValue(["lines", line], { ...current, ...next });
  };
  return <>{context}
    {unpriced.size > 0 && <Alert type="warning" showIcon message={`本单用到 ${unpriced.size} 种未设单价的耗材，打包费暂时算不出，请维护耗材清单的人去设置单价`} description={[...unpriced].map((id) => byId.get(id)?.spec).join("、")} style={{ marginBottom: 8 }} />}
    <Button onClick={() => { setTarget(total); setAdjusting(true); }}>修改总数量</Button>
    <Modal title="修改实装总数量" open={adjusting} onCancel={() => setAdjusting(false)} okText="应用到装箱" onOk={() => {
      const next = adjustCartons(form.getFieldValue("lines") ?? [], target ?? 0);
      if (!next) { void message.warning("请核对总数量，前面箱规保持不变，最后一行至少保留一件"); return; }
      form.setFieldValue("lines", next);
      setAdjusting(false);
    }}>
      <p>审批 {row.approved_quantity} 件，实际差异 {(target ?? 0) - row.approved_quantity} 件。只调整最后一行。单箱调整件数，多箱保持每箱件数，余数另列尾箱，请核实毛重后保存。</p>
      <InputNumber aria-label="实际装箱总件数" min={1} max={1000000} precision={0} value={target} onChange={setTarget} />
    </Modal>
    <Alert type={total > row.approved_quantity ? "error" : "info"} showIcon message={`审批 ${row.approved_quantity} 件 · 当前装箱 ${total} 件`} description="支持暂存实际装箱；少装在完成时选择原因，超量在完成时校验同 SKU 库存。原箱不收纸箱费，换箱按所选纸箱收费；快递袋一件一个，每箱袋数等于每箱件数。" />
    {query.error && <Alert type="warning" showIcon message="耗材清单加载失败，暂时不能选纸箱和快递袋" action={<Button size="small" onClick={() => void query.refetch()}>重试</Button>} />}
    <Form.List name="lines" rules={[{ validator: async (_, values) => { if (!values?.length || values.length > 20) throw new Error("需填写1至20行装箱"); } }]}>{(fields, { add, remove }, { errors }) => <>
      {fields.map(({ key, name, ...rest }) => {
        const current = lines?.[name];
        const carton = current?.carton_material_id ? byId.get(current.carton_material_id) : undefined;
        return <div className="domestic-packing__box-line" key={key}>
          <Row gutter={10}>
            <Col span={8}><Form.Item {...rest} name={[name, "packaging_mode"]} label={`第${name + 1}行包装`} rules={[{ required: true, message: "请选择原箱或换箱" }]}>
              <Radio.Group optionType="button" options={[{ value: "original", label: "原箱" }, { value: "replaced", label: "换箱" }]} onChange={(e) => { if (e.target.value === "original") fillCarton(name); }} /></Form.Item></Col>
            {current?.packaging_mode === "replaced" && <Col span={16}><Form.Item {...rest} name={[name, "carton_material_id"]} label="纸箱" rules={[{ required: true, message: "请选择纸箱" }]}>
              <Select showSearch optionFilterProp="label" loading={query.isFetching} options={options("carton")} placeholder="从耗材清单选纸箱" popupRender={customMenu(name, "carton")} /></Form.Item></Col>}
          </Row>
          {current?.packaging_mode === "original" && <Row gutter={10}>{[{ key: "length_cm", label: "箱长（cm）" }, { key: "width_cm", label: "箱宽（cm）" }, { key: "height_cm", label: "箱高（cm）" }].map((field) => <Col span={8} key={field.key}><Form.Item name={[name, field.key]} label={field.label} rules={[{ required: true }, { type: "number", min: 1, max: 300, message: "请填 1～300 cm" }]}><InputNumber min={1} max={300} precision={4} className="domestic-packing__input" /></Form.Item></Col>)}</Row>}
          {current?.packaging_mode === "original" && <Typography.Text type="secondary">{specText ? `领星外箱规格：${specText}（选原箱时已填进空着的格子，可修改；「—」表示领星没有或不在范围内，请手填）` : "领星产品管理里没有这个 SKU 的外箱规格，请手填"}</Typography.Text>}
          {current?.packaging_mode === "replaced" && carton && <Typography.Text type="secondary">纸箱尺寸 {carton.spec} cm（取自耗材清单）</Typography.Text>}
          <Row gutter={10}>
            <Col span={5}><Form.Item {...rest} name={[name, "boxes"]} label="箱数" rules={[{ required: true }, { type: "integer", min: 1, max: 9999 }]}><InputNumber min={1} max={9999} precision={0} className="domestic-packing__input" /></Form.Item></Col>
            <Col span={6}><Form.Item {...rest} name={[name, "units_per_box"]} label="每箱件数" rules={[{ required: true }, { type: "integer", min: 1, max: 100000 }]}><InputNumber min={1} max={100000} precision={0} className="domestic-packing__input" /></Form.Item></Col>
            <Col span={6}><Form.Item {...rest} name={[name, "gross_weight_kg"]} label="单箱毛重（kg）" rules={[{ required: true }, { type: "number", min: 0.01, max: 200, message: "请填 0.01～200 kg" }]}><InputNumber min={0.01} max={200} precision={4} className="domestic-packing__input" /></Form.Item></Col>
          </Row>
          <Row gutter={10}>
            <Col span={16}><Form.Item {...rest} name={[name, "bag_material_id"]} label="快递袋（不用可不选）">
              <Select allowClear showSearch optionFilterProp="label" loading={query.isFetching} options={options("bag")} placeholder="不用快递袋" popupRender={customMenu(name, "bag")} /></Form.Item></Col>
            {/* Rocky 2026-11-04：一件一个袋，每箱袋数 = 每箱件数，只读联动；提交时按同一规则取值，后端也校验。 */}
            <Col span={8}><Form.Item label="每箱袋数（= 每箱件数）">
              <InputNumber aria-label={`第${name + 1}行每箱袋数`} value={bagsPerBox(current)} readOnly disabled className="domestic-packing__input" /></Form.Item></Col>
          </Row>
          <Button size="small" danger disabled={fields.length === 1} onClick={() => remove(name)}>删除第{name + 1}行</Button></div>;
      })}
      <Space><Button disabled={fields.length >= 20} onClick={() => add({ boxes: 1, bags_per_box: 0 })}>添加箱行</Button><Typography.Text type="secondary">最多20行；尾箱单独填写</Typography.Text></Space><Form.ErrorList errors={errors} />
    </>}</Form.List>
    <Typography.Paragraph type="secondary">本单包材费预估：{estimate === null ? "含未设单价的耗材，暂不能预估" : yuan(estimate)}（按今天的单价；人工打包费按完成月份的打包单价另算）</Typography.Paragraph>
    {!hideReason && <Form.Item name="reason" label="数量差异原因" rules={[{ required: false, whitespace: true, max: 500 }]}><Input.TextArea rows={2} maxLength={500} placeholder="暂存备注（选填）；正式少装原因在打包完成时选择" /></Form.Item>}
    <Form.Item name="measure_package" valuePropName="checked"><Checkbox>补填本单单品包装尺寸和毛重（不修改产品资料）</Checkbox></Form.Item>
    {measure && <PackingPackageFields />}
    <Modal open={!!customFor} title={`自定义${customFor?.kind === "carton" ? "纸箱" : "快递袋"}规格`} okText="新增并选上" cancelText="取消" confirmLoading={custom.isPending}
      onCancel={() => setCustomFor(undefined)} onOk={() => { void saveCustom().catch(() => undefined); }} destroyOnHidden>
      <Alert type="info" showIcon message="新规格会进耗材清单，标「仓库新增」并记下你的名字。单价可以不填：不填时打包费显示「待定价」，不影响装箱和完成，维护人每天会收到提醒去补。" style={{ marginBottom: 8 }} />
      <Form form={customForm} layout="vertical"><Space wrap>
        <Form.Item name="length_cm" label="长（cm）" rules={[{ required: true }]}><InputNumber min={1} max={300} precision={2} /></Form.Item>
        <Form.Item name="width_cm" label="宽（cm）" rules={[{ required: true }]}><InputNumber min={1} max={300} precision={2} /></Form.Item>
        {customFor?.kind === "carton" && <Form.Item name="height_cm" label="高（cm）" rules={[{ required: true }]}><InputNumber min={1} max={300} precision={2} /></Form.Item>}
        {customFor?.kind === "bag" && <Form.Item name="color" label="颜色"><Input maxLength={32} placeholder="灰黑色" /></Form.Item>}
        <Form.Item name="unit_price" label="单价（元/个，选填）" tooltip="填了从今天起生效；不填显示「未设单价」"><InputNumber min={0} max={10000} precision={4} placeholder="不填" /></Form.Item>
      </Space></Form>
    </Modal>
  </>;
}
