/** Condition editor shared by legacy FIELDS rules and catalog metrics; metric options come only from the catalog. */
import { DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import { Button, Input, InputNumber, Select, Space, Typography } from "antd";
import type { Condition, Expression, MetricField } from "@/api/notificationRulesApi";
import { freshCondition, metricCondition, OP_OPTIONS } from "./notificationMetricModel";

function nextValue(field: MetricField | undefined, kind: string, op: string): Condition["value"] {
  if (op === "between") return [0, 0];
  if (op === "in" || op === "not_in") return [];
  if (field && op === field.default_op && field.default_value != null) return field.default_value;
  if (kind === "number") return 0;
  if (kind === "bool") return false;
  if (kind === "enum") return field?.enum_values?.[0] ?? "";
  return "";
}

export default function NotificationConditionEditor({ value, onChange, fieldTypes, catalogFields, fieldLabels = {} }: {
  value: Expression; onChange: (x: Expression) => void;
  fieldTypes: Record<string, string>;
  catalogFields?: MetricField[];
  fieldLabels?: Record<string, string>;
}) {
  const catalog = catalogFields ? Object.fromEntries(catalogFields.map(f => [f.key, f])) : null;
  const fieldKeys = catalogFields ? catalogFields.map(f => f.key) : Object.keys(fieldTypes);
  const labelOf = (key: string) => catalog?.[key]?.label ?? fieldLabels[key] ?? key;
  const kindOf = (key: string) => catalog?.[key]?.kind ?? fieldTypes[key] ?? "text";
  const addCondition = (): Condition => catalogFields?.[0]
    ? metricCondition(catalogFields[0])
    : freshCondition(fieldKeys[0] ?? "available_stock", fieldTypes[fieldKeys[0]] ?? "number");
  const setGroup = (i: number, patch: Partial<Expression["groups"][number]>) =>
    onChange({ ...value, groups: value.groups.map((x, j) => i === j ? { ...x, ...patch } : x) });
  const setCondition = (i: number, j: number, patch: Partial<Condition>) => setGroup(i, {
    conditions: value.groups[i].conditions.map((x, k) => k === j ? { ...x, ...patch } : x),
  });
  return <div className="nr-conditions">
    <Space><Typography.Text>条件组之间满足</Typography.Text>
      <Select style={{ width: 130 }} value={value.logic} onChange={logic => onChange({ ...value, logic })}
        options={[{ label: "全部（且）", value: "and" }, { label: "任意（或）", value: "or" }]}/></Space>
    {value.groups.map((g, i) => <div key={i} className="nr-group">
      <div className="nr-group-head">
        <Typography.Text strong>条件组 {i + 1}</Typography.Text>
        <Space><Select size="small" value={g.logic} style={{ width: 90 }}
          onChange={logic => setGroup(i, { logic })}
          options={[{ label: "且 AND", value: "and" }, { label: "或 OR", value: "or" }]}/>
          <Button size="small" type="text" danger icon={<DeleteOutlined />} disabled={value.groups.length === 1}
            aria-label="删除条件组"
            onClick={() => onChange({ ...value, groups: value.groups.filter((_, k) => k !== i) })}/></Space>
      </div>
      {g.conditions.map((c, j) => {
        const field = catalog?.[c.field];
        const kind = kindOf(c.field);
        const allowed = field
          ? field.operators
          : kind === "number" ? ["eq", "ne", "gt", "gte", "lt", "lte", "between"] :
            kind === "bool" ? ["eq", "ne"] : ["eq", "ne", "contains", "in", "not_in"];
        const enumValues = field?.enum_values ?? [];
        const unit = field?.unit ?? null;
        const setValue = (value: Condition["value"]) => setCondition(i, j, { value });
        const valueControl = kind === "bool"
          ? <Select style={{ width: "100%" }} value={c.value} aria-label="条件值" onChange={setValue}
            options={[{ value: true, label: "是" }, { value: false, label: "否" }]}/>
          : c.op === "between"
            ? <Space.Compact block>
              {[0, 1].map(k => <InputNumber key={k} style={{ width: "50%" }} placeholder={k ? "最大" : "最小"}
                aria-label={k ? "条件最大值" : "条件最小值"}
                value={Array.isArray(c.value) ? Number(c.value[k]) : 0}
                onChange={v => { const a = Array.isArray(c.value) ? [...c.value] as number[] : [0, 0]; a[k] = v ?? 0; setCondition(i, j, { value: a }); }}/>)}
              {unit && <Typography.Text type="secondary">{unit}</Typography.Text>}
            </Space.Compact>
            : c.op === "in" || c.op === "not_in"
              ? (kind === "enum" && enumValues.length > 0)
                ? <Select mode="multiple" style={{ width: "100%" }} aria-label="条件值"
                  value={Array.isArray(c.value) ? c.value.map(String) : []}
                  options={enumValues.map(v => ({ value: v, label: v }))}
                  onChange={value => setCondition(i, j, { value })}/>
                : <Select mode="tags" tokenSeparators={[","]} style={{ width: "100%" }} aria-label="条件值"
                  placeholder="输入值并回车" value={Array.isArray(c.value) ? c.value.map(String) : []}
                  onChange={value => setCondition(i, j, { value })}/>
              : kind === "enum" && enumValues.length > 0
                ? <Select style={{ width: "100%" }} aria-label="条件值" value={c.value}
                  onChange={setValue}
                  options={enumValues.map(v => ({ value: v, label: v }))}/>
                : kind === "enum" && c.field === "risk_level"
                  ? <Select style={{ width: "100%" }} aria-label="条件值" value={c.value}
                    onChange={setValue}
                    options={["low", "medium", "high", "critical"].map(v => ({ value: v, label: v }))}/>
                  : kind === "number"
                    ? <InputNumber style={{ width: "100%" }} aria-label="条件值" value={Number(c.value)}
                      addonAfter={unit ?? undefined}
                      onChange={v => setValue(v ?? 0)}/>
                    : <Input aria-label="条件值" value={String(c.value)}
                      onChange={e => setValue(e.target.value)} placeholder="比较值"/>;
        return <div className="nr-condition" key={`${i}-${j}`}>
          <Select showSearch optionFilterProp="label" aria-label="条件字段" value={c.field}
            style={{ flex: "2 1 150px", minWidth: 140 }}
            options={fieldKeys.map(f => ({ value: f, label: labelOf(f) }))}
            onChange={next => {
              const nextField = catalog?.[next];
              setCondition(i, j, nextField ? metricCondition(nextField) : {
                field: next, op: fieldTypes[next] === "number" ? "lte" : "eq",
                value: fieldTypes[next] === "number" ? 0 : "",
              });
            }}/>
          <Select value={c.op} style={{ flex: "1 1 110px", minWidth: 100 }} aria-label="条件运算符"
            options={OP_OPTIONS.filter(op => allowed.includes(op.value))}
            onChange={op => setCondition(i, j, { op, value: nextValue(field, kind, op) })}/>
          <div className="nr-condition-value">{valueControl}</div>
          <Button type="text" danger icon={<DeleteOutlined />} disabled={g.conditions.length === 1}
            aria-label="删除条件"
            onClick={() => setGroup(i, { conditions: g.conditions.filter((_, k) => k !== j) })}/>
        </div>;
      })}
      <Button type="dashed" size="small" icon={<PlusOutlined />}
        onClick={() => setGroup(i, { conditions: [...g.conditions, addCondition()] })}>添加条件</Button>
    </div>)}
    <Button size="small" icon={<PlusOutlined />} onClick={() => onChange({ ...value, groups: [...value.groups,
      { logic: "and", conditions: [addCondition()] }] })}>添加条件组</Button>
  </div>;
}
