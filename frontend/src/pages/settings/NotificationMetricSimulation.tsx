/** Synthetic-only simulation panel for catalog metrics. Sends samples to /simulate; never calls targets or sends messages. */
import { Alert, Button, Card, Input, InputNumber, Select, Space, Tag, Typography } from "antd";
import { useMemo, useState } from "react";
import {
  simulateNotificationRule, type MetricField, type NotificationMetric, type NotificationRule, type Simulation,
} from "@/api/notificationRulesApi";
import { notificationError } from "./notificationMetricModel";

const RESULT_LABELS: Record<string, string> = { match: "命中", no_match: "未命中", unknown: "无法判断" };
const RESULT_COLORS: Record<string, string> = { match: "success", no_match: "default", unknown: "warning" };
// Hard admission facts are always supplied to simulation; they are not editable catalog conditions.
const HARD_FACTS: MetricField[] = [
  { key: "stage_code", label: "采购单阶段", kind: "enum", operators: ["eq", "in", "not_in"], unit: null,
    enum_values: ["S2", "S3", "S4", "S9", "S0", "UNKNOWN"] },
  { key: "overdue_days", label: "逾期天数", kind: "number", operators: ["gt", "gte", "lt", "lte", "eq", "ne", "between"], unit: "天" },
  { key: "store_attributed", label: "已归属店铺", kind: "bool", operators: ["eq", "ne"], unit: null },
];
const SCOPE_LABELS: Record<string, string> = { store_id: "店铺", sku: "SKU", owner_uid: "负责人", item_id: "ItemID" };
type FactDef = MetricField & { hard?: boolean };
type SampleValue = string | number | boolean;
type TraceCheck = { field: string; op: string; expected: unknown; actual: unknown; result: string };
type TraceGroup = { logic: string; result: string; conditions: TraceCheck[] };

function referencedFields(rule: NotificationRule): Set<string> {
  const keys = new Set<string>();
  const collect = (expr: NotificationRule["condition"] | null) => expr?.groups.forEach(g => g.conditions.forEach(c => keys.add(c.field)));
  collect(rule.condition);
  collect(rule.recovery_condition);
  rule.branches.forEach(b => collect(b.when));
  Object.keys(rule.scope).forEach(k => keys.add(k));
  return keys;
}

function factDefs(rule: NotificationRule, metric: NotificationMetric | undefined): FactDef[] {
  const catalog = new Map((metric?.condition_fields ?? []).map(f => [f.key, f]));
  const hard = new Map(HARD_FACTS.map(f => [f.key, f]));
  const referenced = referencedFields(rule);
  const defs: FactDef[] = [];
  const add = (key: string, hardFact = false) => {
    if (defs.some(d => d.key === key)) return;
    const fromHard = hard.get(key);
    const fromCatalog = catalog.get(key);
    if (hardFact && fromHard) {
      defs.push({ ...fromHard, ...(fromCatalog ? { label: fromCatalog.label, enum_values: fromCatalog.enum_values ?? fromHard.enum_values, unit: fromCatalog.unit } : {}), hard: true });
    } else if (fromCatalog) defs.push(fromCatalog);
    else if (fromHard) defs.push({ ...fromHard, hard: key !== "wfs_not_ready" });
    else defs.push({ key, label: SCOPE_LABELS[key] ?? key, kind: "text", operators: ["eq"], unit: null });
  };
  HARD_FACTS.forEach(f => add(f.key, true));
  referenced.forEach(key => add(key, false));
  return defs;
}

function TraceView({ trace }: { trace: unknown }) {
  if (!Array.isArray(trace) || trace.length === 0) return null;
  return <div className="nr-sim-trace">
    {(trace as TraceGroup[]).map((group, i) => <div key={i} className="nr-sim-group">
      <Typography.Text strong>条件组 {i + 1}（{group.logic === "and" ? "且" : "或"}）→ {RESULT_LABELS[group.result] ?? group.result}</Typography.Text>
      {(group.conditions ?? []).map((check, j) => <div key={j} className="nr-sim-check">
        {check.field} {check.op} {JSON.stringify(check.expected)}；实际 {check.actual === undefined || check.actual === null ? "未提供" : JSON.stringify(check.actual)} → {RESULT_LABELS[check.result] ?? check.result}
      </div>)}
    </div>)}
  </div>;
}

export default function NotificationMetricSimulation({ rule, metric }: { rule: NotificationRule; metric: NotificationMetric | undefined }) {
  const [sample, setSample] = useState<Record<string, SampleValue>>({});
  const [simulation, setSimulation] = useState<Simulation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const defs = useMemo(() => factDefs(rule, metric), [rule, metric]);
  const setValue = (key: string, value: SampleValue | null | undefined) => setSample(prev => {
    const next = { ...prev };
    if (value === null || value === undefined) delete next[key];
    else next[key] = value;
    return next;
  });
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setSimulation(await simulateNotificationRule(rule, [{ object_key: "UI_SYNTHETIC_SAMPLE_1", facts: sample }]));
    } catch (reason) {
      setError(notificationError(reason));
    } finally {
      setBusy(false);
    }
  };
  return <div className="nr-section nr-metric-simulation">
    <Alert type="info" showIcon message="合成模拟：仅使用下方测试样本，不连接业务库、不读取收件人目录、不发送消息。"
      description="留空表示该事实未提供：必需事实缺失或类型不合法时返回“无法判断”，不会当作命中。阶段 S0/S9/UNKNOWN、未归属店铺或逾期天数 ≤ 0 不会命中。" />
    <div className="nr-sim-fields">
      {defs.map(def => <div className="nr-sample" key={def.key}>
        <Typography.Text>{def.label}{def.hard ? "（硬准入）" : ""}{def.unit ? `（${def.unit}）` : ""}</Typography.Text>
        {def.kind === "enum"
          ? <Select allowClear style={{ width: "100%" }} aria-label={`样本 ${def.label}`} placeholder="未提供"
            value={sample[def.key] as string | undefined}
            options={(def.enum_values ?? []).map(v => ({ value: v, label: v }))}
            onChange={v => setValue(def.key, v)}/>
          : def.kind === "bool"
            ? <Select allowClear style={{ width: "100%" }} aria-label={`样本 ${def.label}`} placeholder="未提供"
              value={typeof sample[def.key] === "boolean" ? sample[def.key] as boolean : undefined}
              options={[{ value: true, label: "是" }, { value: false, label: "否" }]}
              onChange={v => setValue(def.key, v)}/>
            : def.kind === "number"
              ? <InputNumber style={{ width: "100%" }} aria-label={`样本 ${def.label}`} placeholder="未提供"
                value={typeof sample[def.key] === "number" ? sample[def.key] as number : undefined}
                onChange={v => setValue(def.key, v ?? undefined)}/>
              : <Input allowClear aria-label={`样本 ${def.label}`} placeholder="未提供"
                value={typeof sample[def.key] === "string" ? sample[def.key] as string : ""}
                onChange={e => setValue(def.key, e.target.value === "" ? undefined : e.target.value)}/>}
      </div>)}
    </div>
    <Space>
      <Button type="primary" loading={busy} onClick={() => void run()}>运行合成模拟</Button>
      <Typography.Text type="secondary">样本对象键：UI_SYNTHETIC_SAMPLE_1</Typography.Text>
    </Space>
    {error && <Alert type="error" showIcon style={{ marginTop: 12 }} message="模拟验证失败" description={error}
      action={<Button size="small" onClick={() => void run()}>重试模拟</Button>} />}
    {simulation && <div className="nr-sim-result">
      <Alert type={simulation.matches ? "success" : simulation.unknowns ? "warning" : "info"} showIcon
        message={`合成模拟结果：命中 ${simulation.matches}，无法判断 ${simulation.unknowns}，未命中 ${simulation.no_matches}（共 ${simulation.total} 条样本）`}
        description={`投递数量 ${simulation.delivery_count ?? 0}：仅合成模拟，不产生投递记录，不发送群消息或私聊。`} />
      {simulation.results.map((row, i) => <Card size="small" key={`${row.object_key}-${i}`} className="nr-sim-row"
        title={`样本 ${row.object_key || "—"}`} extra={<Tag color={RESULT_COLORS[row.result] ?? "default"}>{RESULT_LABELS[row.result] ?? row.result}</Tag>}>
        {row.reason && <Typography.Paragraph type="secondary">说明：{row.reason}</Typography.Paragraph>}
        {row.branches.length > 0 && <Typography.Paragraph>命中分支：{row.branches.join("、")}</Typography.Paragraph>}
        <TraceView trace={row.trace} />
        {row.rendered && <div className="nr-sim-rendered">
          <Typography.Text strong>群消息预览（不发送）</Typography.Text>
          <pre>{row.rendered.group}</pre>
          <Typography.Text strong>个人消息预览（不发送）</Typography.Text>
          <pre>{row.rendered.personal}</pre>
        </div>}
      </Card>)}
    </div>}
  </div>;
}
