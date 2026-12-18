import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Checkbox, Divider, Empty, Form, Input, InputNumber, message, Modal,
  Popconfirm, Select, Space, Table, Tabs, Tag, Typography } from "antd";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  emptyRecipients, getNotificationDeliveries, getNotificationFields,
  getNotificationMetrics, getNotificationPages, getNotificationRules, getNotificationTargets,
  getNotificationRevisions, putNotificationRule, saveNotificationPerson,
  restoreNotificationRevision, simulateNotificationRule, type NotificationRuleRevision, type NotificationDelivery,
  type NotificationMetric, type NotificationPage, type NotificationRule, type NotificationTarget, type RecipientSet, type Simulation,
  type StoredNotificationRule,
} from "@/api/notificationRulesApi";
import NotificationConditionEditor from "@/pages/settings/NotificationConditionEditor";
import NotificationMetricSimulation from "@/pages/settings/NotificationMetricSimulation";
import { blankCatalogDraft, freshCondition, matchMetricCatalog, metricCondition, metricDraft, notificationError } from "@/pages/settings/notificationMetricModel";
import "./NotificationRulesPanel.css";

const EVENT_LABELS: Record<string, string> = {
  inventory_alert: "库存预警", sync_failed: "接口同步失败", ads_alert: "广告异常",
  approval_pending: "审批待处理", ai_completed: "AI 任务完成", finance_completed: "财务任务完成",
  purchase_alert: "采购异常", shipping_alert: "物流履约异常", listing_alert: "Listing 异常",
  sales_alert: "销售异常", metric_alert: "采购逾期预警",
};
const FIELD_LABELS: Record<string, string> = {
  platform: "平台", store: "店铺", warehouse: "仓库", sku: "SKU", owner: "负责人",
  available_stock: "可售库存", inbound_stock: "在途库存", days_to_stockout: "预计断货天数",
  daily_sales_7d: "近7天日均销量", risk_level: "风险等级", job_type: "同步任务类型",
  failed_minutes: "失败时长（分钟）", retry_count: "重试次数", spend_7d: "近7天广告费",
  acos_7d: "近7天 ACOS", roas_7d: "近7天 ROAS", clicks_7d: "近7天点击",
  orders_7d: "近7天订单", zero_order_days: "连续无转化天数", approval_type: "审批类型",
  wait_hours: "等待小时", amount: "金额", task_type: "任务类型", duration_seconds: "运行秒数",
  profit: "净利润", margin_percent: "利润率（%）", refund_amount: "退款金额",
  supplier: "供应商", overdue_days: "逾期天数", purchase_qty: "采购数量",
  carrier: "物流商", unshipped_hours: "未发货小时", no_tracking_days: "无轨迹天数",
  rating: "评分", review_count: "评价数", has_buybox: "是否有购物车",
  sales_7d: "近7天销售额", sales_change_pct: "7天销量变化（%）",
  profit_7d: "近7天利润", margin_7d: "近7天利润率（%）",
};
const ROLE_LABELS: Record<string, string> = {
  sku_owner: "SKU 负责人", store_owner: "店铺负责人", buyer: "采购员",
  approver: "当前审批人", warehouse_owner: "仓库负责人", supervisor: "主管",
};
const FIELDS_FALLBACK = { inventory_alert: { available_stock: "number", risk_level: "enum" } };

function CopyJson<T>(x: T): T { return JSON.parse(JSON.stringify(x)) as T; }

/** Merge a server-returned record into the shown list so a failed re-read never hides a committed save. */
function mergeStoredRule(rows: StoredNotificationRule[], saved: StoredNotificationRule): StoredNotificationRule[] {
  return rows.some(r => r.id === saved.id) ? rows.map(r => (r.id === saved.id ? saved : r)) : [...rows, saved];
}

function ReceiverEditor({ value, onChange, targets, targetsError }: {
  value: RecipientSet; onChange: (x: RecipientSet) => void;
  targets: NotificationTarget; targetsError: string | null;
}) {
  const change = (p: Partial<RecipientSet>) => onChange({ ...value, ...p });
  const groupOptions = targets.groups.filter(g => g.enabled).map(g => ({ label: g.name, value: g.id }));
  const personOptions = targets.people.filter(p => p.enabled && p.mapped).map(p => ({ label: p.name, value: p.id }));
  // NOTIFICATION_TARGETS_REPAIR_V2: failures and empty configuration have distinct UI states.
  return <div className="nr-receivers">
    {targetsError && <Alert type="error" showIcon message="通知对象加载失败"
      description="无法读取候选数据。请检查 Network 中的 /api/business-rules/notification-rules/targets 接口状态码。"/>}
    <div><Typography.Text strong>飞书群（可搜索、多选）</Typography.Text>
      <Select mode="multiple" showSearch optionFilterProp="label" placeholder="选择已配置的飞书群" style={{ width: "100%" }}
        value={value.group_ids} onChange={(group_ids) => change({ group_ids })}
        options={groupOptions} notFoundContent={targetsError ? "接口加载失败" : "暂无可选飞书群"}/>
      {!targetsError && groupOptions.length === 0 && <Typography.Text type="secondary">
        暂无已启用的飞书群 Webhook。请先在「服务配置」完成配置；Webhook 无法自动列出所有飞书群。
      </Typography.Text>}
    </div>
    <div><Typography.Text strong>指定人员（可搜索、多选）</Typography.Text>
      <Select mode="multiple" showSearch optionFilterProp="label" placeholder="选择已登记飞书身份的员工" style={{ width: "100%" }}
        value={value.people_ids} onChange={(people_ids) => change({ people_ids })}
        options={personOptions} notFoundContent={targetsError ? "接口加载失败" : "暂无已映射员工"}/>
      {!targetsError && personOptions.length === 0 && <Typography.Text type="secondary">
        暂无飞书 Open ID 人员映射。可关闭规则编辑框，在「通知规则」页面点击「人员映射」登记。
      </Typography.Text>}
    </div>
    <div><Typography.Text strong>动态业务负责人</Typography.Text>
      <Checkbox.Group value={value.dynamic_roles} onChange={(a) => change({ dynamic_roles: a.map(String) })}
        options={Object.entries(ROLE_LABELS).map(([k, v]) => ({ value: k, label: v }))}/>
    </div>
    <Checkbox checked={value.group_mention} onChange={e => change({ group_mention: e.target.checked })}>
      群消息标记需要 @ 负责人（当前 Webhook 仅支持纯文本，不支持真实 @）
    </Checkbox>
  </div>;
}

function PreviewText({ rule }: { rule: NotificationRule }) {
  return <div className="nr-preview"><Typography.Text type="secondary">示意预览（不发送）</Typography.Text>
    <pre>{rule.group_template.replaceAll("{event_key}", EVENT_LABELS[rule.event_key] ?? rule.event_key)
      .replaceAll("{message}", "示例业务异常").replaceAll("{sku}", "SKU-DEMO")}</pre></div>;
}

function PageMetricSelector({ pages, pageKey, metricKey, metrics, pagesLoading, pagesError, metricsLoading, metricsError,
  onRetryPages, onRetryMetrics, onPageChange, onMetricChange }: {
  pages: NotificationPage[]; pageKey: string; metricKey: string; metrics: NotificationMetric[];
  pagesLoading: boolean; pagesError: string | null; metricsLoading: boolean; metricsError: string | null;
  onRetryPages: () => void; onRetryMetrics: () => void;
  onPageChange: (key: string) => void; onMetricChange: (key: string) => void;
}) {
  return <div className="nr-catalog">
    <label>业务页面（预警指标目录）</label>
    {pagesError && <Alert type="error" showIcon message="预警页面目录加载失败" description={pagesError}
      action={<Button size="small" onClick={onRetryPages}>重试页面</Button>} />}
    {!pagesError && !pagesLoading && pages.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
      description="暂无可配置预警的业务页面，需先完成通知用途的数据源决策" />}
    <Select aria-label="业务页面" style={{ width: "100%" }} value={pageKey || undefined} loading={pagesLoading}
      disabled={pagesLoading || !!pagesError || pages.length === 0} placeholder="选择业务页面"
      onChange={onPageChange}
      options={pages.map(p => ({ value: p.page_key, label: `${p.label}（${p.metrics_count} 个已批准指标）` }))}/>
    <label>预警指标</label>
    {metricsError && <Alert type="error" showIcon message="预警指标目录加载失败" description={metricsError}
      action={<Button size="small" onClick={onRetryMetrics}>重试指标</Button>} />}
    {pageKey && !metricsError && !metricsLoading && metrics.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
      description="该页面暂无已批准预警指标" />}
    <Select aria-label="预警指标" style={{ width: "100%" }} value={metricKey || undefined} loading={metricsLoading}
      disabled={!pageKey || metricsLoading || !!metricsError || metrics.length === 0} placeholder="选择预警指标"
      onChange={onMetricChange}
      options={metrics.map(m => ({ value: m.metric_key, label: m.label }))}/>
  </div>;
}

export default function NotificationRulesPanel({ canManage }: { canManage: boolean }) {
  const [messageApi, messageContext] = message.useMessage();
  const [rows, setRows] = useState<StoredNotificationRule[]>([]);
  const [fields, setFields] = useState<Record<string, Record<string, string>>>(FIELDS_FALLBACK);
  const [targets, setTargets] = useState<NotificationTarget>({ groups: [], people: [] });
  const [targetsError, setTargetsError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [editor, setEditor] = useState<NotificationRule | null>(null);
  const [editingId, setEditingId] = useState<string | undefined>();
  const [editorTab, setEditorTab] = useState("basic");
  const [saving, setSaving] = useState(false);
  const [saveReloadError, setSaveReloadError] = useState<string | null>(null);
  const [saveReloadBusy, setSaveReloadBusy] = useState(false);
  const savingRef = useRef(false);
  const [personModal, setPersonModal] = useState(false);
  const [personName, setPersonName] = useState("");
  const [employeeKey, setEmployeeKey] = useState("");
  const [openId, setOpenId] = useState("");
  const [deliveries, setDeliveries] = useState<NotificationDelivery[]>([]);
  const [logOpen, setLogOpen] = useState(false);
  const [historyId, setHistoryId] = useState<string | null>(null);
  const [revisions, setRevisions] = useState<NotificationRuleRevision[]>([]);
  const [sample, setSample] = useState<Record<string, string | number | boolean>>({});
  const [simulation, setSimulation] = useState<Simulation | null>(null);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [pages, setPages] = useState<NotificationPage[]>([]);
  const [pagesLoading, setPagesLoading] = useState(true);
  const [pagesError, setPagesError] = useState<string | null>(null);
  const [metrics, setMetrics] = useState<NotificationMetric[]>([]);
  const [metricsLoading, setMetricsLoading] = useState(false);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [metricCatalog, setMetricCatalog] = useState<NotificationMetric | null>(null);
  const [metricCatalogNotice, setMetricCatalogNotice] = useState<string | null>(null);
  const metricsRequestToken = useRef(0);
  const loadPages = useCallback(async () => {
    setPagesLoading(true);
    setPagesError(null);
    try {
      setPages(await getNotificationPages());
    } catch (reason) {
      setPages([]);
      setPagesError(notificationError(reason));
    } finally {
      setPagesLoading(false);
    }
  }, []);
  const loadMetrics = useCallback(async (pageKey: string, metricKey?: string | null): Promise<NotificationMetric[]> => {
    const token = ++metricsRequestToken.current;
    setMetricsLoading(true);
    setMetricsError(null);
    setMetrics([]);
    try {
      const loaded = await getNotificationMetrics(pageKey);
      if (token !== metricsRequestToken.current) return loaded;
      setMetrics(loaded);
      if (metricKey) {
        const matched = matchMetricCatalog(loaded, pageKey, metricKey);
        if (matched) {
          setMetricCatalog(matched);
          setMetricCatalogNotice(null);
        } else {
          setMetricCatalog(null);
          setMetricCatalogNotice(`当前草稿引用的预警指标已失效或不可见（${metricKey}），请重新选择已批准指标。`);
        }
      } else {
        setMetricCatalogNotice(null);
      }
      return loaded;
    } catch (reason) {
      if (token === metricsRequestToken.current) setMetricsError(notificationError(reason));
      return [];
    } finally {
      if (token === metricsRequestToken.current) setMetricsLoading(false);
    }
  }, []);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [rules, defs] = await Promise.allSettled([
        getNotificationRules(), getNotificationFields(),
      ]);
      if (rules.status === "fulfilled") setRows(rules.value);
      else messageApi.error("规则列表加载失败，请检查后端及现有数据库表");
      if (defs.status === "fulfilled") setFields(defs.value);
      else messageApi.error("规则字段加载失败，请检查接口权限");
    } catch {
      messageApi.error("规则数据处理失败，请检查控制台错误");
    } finally {
      setLoading(false);
    }
  }, [messageApi]);
  const targetsRequested = useRef(false);
  const ensureTargets = useCallback(async () => {
    // The live recipient directory is only needed by the legacy editor; catalog drafts never request it.
    if (targetsRequested.current) return;
    targetsRequested.current = true;
    try {
      setTargets(await getNotificationTargets());
      setTargetsError(null);
    } catch {
      targetsRequested.current = false;
      setTargets({ groups: [], people: [] });
      setTargetsError("TARGETS_API_FAILED");
      messageApi.error("通知对象加载失败，请检查 /notification-rules/targets 接口");
    }
  }, [messageApi]);
  useEffect(() => {
    // Defer the state-changing refresh outside the synchronous effect body.
    let active = true;
    void Promise.resolve().then(() => { if (active) void load(); });
    return () => { active = false; };
  }, [load]);
  useEffect(() => {
    // Catalog loads independently from legacy fields/targets; failure stays visible with retry.
    let active = true;
    void Promise.resolve().then(() => { if (active) void loadPages(); });
    return () => { active = false; };
  }, [loadPages]);
  const edit = (rule?: StoredNotificationRule) => {
    const spec = rule ? { ...CopyJson(rule.spec), enabled: false } : blankCatalogDraft();
    setEditor(spec); setEditingId(rule?.id); setEditorTab("basic"); setSample({}); setSimulation(null);
    setSaveReloadError(null); setSaveReloadBusy(false);
    metricsRequestToken.current += 1;
    setMetricCatalog(null); setMetricCatalogNotice(null); setMetrics([]); setMetricsError(null); setMetricsLoading(false);
    if (rule?.spec.metric_key && rule.spec.page_key) {
      // Initial load and the retry button share matchMetricCatalog; the token rejects stale responses.
      void loadMetrics(rule.spec.page_key, rule.spec.metric_key);
    }
    if (rule && rule.spec.event_key !== "metric_alert") void ensureTargets();
  };
  const change = (patch: Partial<NotificationRule>) => setEditor(v => v ? { ...v, ...patch } : v);
  // New rules and metric drafts use the catalog flow; legacy drafts (other events) keep the FIELDS editor.
  const metricRule = Boolean(editor && (editor.event_key === "metric_alert" || editor.page_key || editor.metric_key));
  const fieldTypes = editor ? (metricRule ? {} : fields[editor.event_key] ?? {}) : {};
  const selectPage = (pageKey: string) => {
    metricsRequestToken.current += 1;
    setMetricCatalog(null);
    setMetricCatalogNotice(null);
    setMetrics([]);
    setMetricsError(null);
    setMetricsLoading(false);
    if (pageKey) void loadMetrics(pageKey);
  };
  const selectMetric = (metricKey: string) => {
    const metric = matchMetricCatalog(metrics, editor?.page_key, metricKey);
    if (!metric || !editor) return;
    if (metricKey === editor.metric_key && metric.page_key === editor.page_key) return;
    const proceed = () => {
      // Switching metric resets conditions, recovery, branches, recipients and policy; recipients stay empty.
      setMetricCatalog(metric);
      setMetricCatalogNotice(null);
      setEditor({ ...metricDraft(metric, editor.name), scope: {} });
      setSample({}); setSimulation(null); setEditorTab("basic");
    };
    if (!editor.metric_key) { proceed(); return; }
    Modal.confirm({
      title: "切换预警指标？", okText: "切换并重置", cancelText: "取消",
      content: "切换将重置条件、恢复条件、条件分支、通知对象与发送策略。新指标默认不配置收件人，也不会请求真实通知对象目录。",
      onOk: proceed,
    });
  };
  const selectPageForEditor = (pageKey: string) => {
    if (!editor) return;
    if (editor.page_key && editor.page_key !== pageKey && editor.metric_key) {
      Modal.confirm({
        title: "切换业务页面？", okText: "切换并重置", cancelText: "取消",
        content: "切换页面将清空已选指标，并重置条件、恢复条件、条件分支、通知对象与发送策略。",
        onOk: () => { change({ page_key: pageKey, metric_key: null }); selectPage(pageKey); },
      });
      return;
    }
    change({ page_key: pageKey, metric_key: null });
    selectPage(pageKey);
  };
  const templateVariables = metricCatalog?.condition_fields.map(f => f.key) ?? [];
  const eventOptions = useMemo(() => Object.keys(fields).map(k => ({ value: k, label: EVENT_LABELS[k] ?? k })), [fields]);
  const receiverSummary = (rule: NotificationRule) => {
    const count = rule.recipients.group_ids.length;
    const num = rule.recipients.people_ids.length;
    const dynamic = rule.recipients.dynamic_roles.length;
    return [count ? `${count} 个群` : "", num ? `${num} 人` : "", dynamic ? `${dynamic} 个动态角色` : ""].filter(Boolean).join(" + ") || "未配置";
  };
  const retrySaveReload = async () => {
    if (saveReloadBusy) return;
    setSaveReloadBusy(true);
    try {
      // This retry is GET-only: it never re-submits the write.
      const reloaded = await getNotificationRules();
      setRows(reloaded);
      setSaveReloadError(null);
      if (editingId) {
        const stored = reloaded.find(r => r.id === editingId);
        if (stored) setEditor({ ...CopyJson(stored.spec), enabled: false });
      }
    } catch (reason) {
      setSaveReloadError(notificationError(reason));
    } finally {
      setSaveReloadBusy(false);
    }
  };
  const save = async () => {
    if (!editor || savingRef.current) return;
    if (!editor.name.trim()) { messageApi.warning("请填写规则名称"); setEditorTab("basic"); return; }
    if (metricRule && !editor.metric_key) { messageApi.warning("请先选择业务页面与已批准的预警指标，再保存草稿"); setEditorTab("basic"); return; }
    savingRef.current = true;
    setSaving(true);
    setSaveReloadError(null);
    let saved: StoredNotificationRule;
    try {
      saved = await putNotificationRule({ ...editor, enabled: false }, editingId);
    } catch (reason) {
      savingRef.current = false;
      setSaving(false);
      messageApi.error(metricRule ? `保存失败：${notificationError(reason)}` : "保存失败，请检查条件值、权限与数据库状态");
      return;
    }
    // From here the write is committed: remember the server id so any later save is PUT, not another POST.
    if (saved.id) {
      setEditingId(saved.id);
      setRows(prev => mergeStoredRule(prev, saved));
    }
    messageApi.success(metricRule ? "草稿已保存；未启用，不发送通知" : "通知规则已保存");
    try {
      // Post-save re-read is best effort: its failure must not be reported as a save failure.
      const reloaded = await getNotificationRules();
      setRows(reloaded);
      setSaveReloadError(null);
      const stored = saved.id ? reloaded.find(r => r.id === saved.id) : undefined;
      if (metricRule) {
        if (stored) { setEditor({ ...CopyJson(stored.spec), enabled: false }); setEditingId(stored.id); }
      } else {
        setEditor(null);
      }
    } catch (reason) {
      setSaveReloadError(notificationError(reason));
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };
  const runSimulation = async () => {
    if (!editor) return;
    setSampleBusy(true);
    try {
      const r = await simulateNotificationRule(editor, [{ object_key: "UI_TEST_SAMPLE", facts: sample }]);
      setSimulation(r);
    } catch { messageApi.error("模拟验证失败：请检查字段或条件配置"); }
    finally { setSampleBusy(false); }
  };
  const activeFieldNames = editor ? Array.from(new Set([
    ...editor.condition.groups.flatMap(g => g.conditions.map(c => c.field)),
    ...editor.branches.flatMap(b => b.when.groups.flatMap(g => g.conditions.map(c => c.field))),
    ...Object.keys(editor.scope),
  ])) : [];
  return <Card className="nr-panel" title="通知规则" loading={loading} extra={<Space>
    <Button size="small" icon={<ReloadOutlined />} onClick={() => void load()}>刷新列表</Button>
    <Button size="small" disabled title="无迁移模式暂不执行通知发送；当前没有新规则发送记录"
      onClick={() => { setLogOpen(true); void getNotificationDeliveries().then(setDeliveries).catch(() => messageApi.error("运行存储尚未启用")); }}>发送记录</Button>
    {canManage && <Button size="small" onClick={() => { setPersonModal(true); void ensureTargets(); }}>人员映射</Button>}
    {canManage && <Button type="primary" icon={<PlusOutlined />} onClick={() => edit()}>新增规则</Button>}
  </Space>}>
    {messageContext}
    <Alert type="warning" showIcon style={{ marginBottom: 12 }}
      message="无迁移安全模式：规则保存和模拟可用，真实通知发送暂不可用"
      description="规则只保存为草稿；不会在服务器建表或执行迁移，也不会自动发群消息或私聊。请勿将配置完成视为通知生效。" />
    <Alert type="info" showIcon style={{ marginBottom: 12 }}
      message="通知指标草稿（P1）"
      description="采购逾期指标仅支持保存草稿与合成模拟，不发送消息、不启用规则；切换页面或指标会重置条件、恢复条件、分支、通知对象与发送策略。旧草稿保留原编辑路径。" />
    <Table rowKey="id" size="small" dataSource={rows} pagination={{ pageSize: 10 }} scroll={{ x: 900 }} columns={[
      { title: "规则名称", dataIndex: "name", width: 210, render: (v: string, r: StoredNotificationRule) =>
        <Space direction="vertical" size={0}><Typography.Text strong>{v}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 11 }}>V{r.version}</Typography.Text></Space> },
      { title: "业务事件", dataIndex: "event_key", width: 150, render: (v: string, r: StoredNotificationRule) =>
        <Space direction="vertical" size={0}><span>{EVENT_LABELS[v] ?? v}</span>
          {r.spec.metric_key && <Typography.Text type="secondary" style={{ fontSize: 11 }}>指标：{r.spec.metric_key}</Typography.Text>}</Space> },
      { title: "触发规则", width: 120, render: (_: unknown, r: StoredNotificationRule) =>
        `${r.spec.condition.groups.length} 个条件组` },
      { title: "通知对象", render: (_: unknown, r: StoredNotificationRule) => receiverSummary(r.spec) },
      { title: "发送策略", width: 105, render: (_: unknown, r: StoredNotificationRule) =>
        ({ immediate: "立即", daily: "定时", aggregate: "合并" })[r.spec.policy.mode] },
      { title: "状态", dataIndex: "enabled", width: 95, render: () =>
        <Tag color="default">草稿</Tag> },
      { title: "操作", width: 150, fixed: "right" as const, render: (_: unknown, r: StoredNotificationRule) => <Space size={0}>
        <Button type="link" size="small" icon={<EditOutlined />} onClick={() => edit(r)}>编辑</Button>
        {canManage && <Button type="link" size="small" onClick={() => edit({ ...r, id: "", spec: { ...CopyJson(r.spec), name: r.name + "（副本）", enabled: false } })}>复制</Button>}
        <Button type="link" size="small" onClick={() => { setHistoryId(r.id); void getNotificationRevisions(r.id).then(setRevisions).catch(() => messageApi.error("版本记录读取失败")); }}>版本</Button>
      </Space> },
    ]}/>
    <Modal className="nr-modal" title={editingId ? "编辑通知规则" : "新增通知规则"} width={1050}
      open={!!editor} centered destroyOnHidden maskClosable={!saving} closable={!saving}
      onCancel={() => setEditor(null)}
      footer={<Space><Button disabled={saving} onClick={() => setEditor(null)}>取消</Button>
        {canManage && <Button type="primary" loading={saving} onClick={() => void save()}>{metricRule ? "保存草稿" : "保存配置"}</Button>}</Space>}>
      {editor && <div className="nr-editor">
        {saveReloadError && <Alert type="warning" showIcon message="保存成功，但列表刷新失败"
          description={`规则已保存，但重新读取规则列表失败：${saveReloadError}。这不影响已保存的数据；“重试刷新列表”只重新读取列表，不会再次保存。`}
          action={<Button size="small" loading={saveReloadBusy} onClick={() => void retrySaveReload()}>重试刷新列表</Button>} />}
        <Tabs activeKey={editorTab} onChange={setEditorTab} items={[
          { key: "basic", label: "基本信息" }, { key: "condition", label: "触发条件" },
          { key: "recipient", label: "通知对象" }, { key: "policy", label: "发送策略" },
          { key: "template", label: "通知内容" }, { key: "simulate", label: "模拟验证" },
        ]}/>
        {editorTab === "basic" && <div className="nr-section">
          <label>规则名称</label><Input value={editor.name} maxLength={120} placeholder="例如：库存低于7天通知负责人"
            onChange={e => change({ name: e.target.value })}/>
          {metricRule && <>
            <label>预警目录（页面 / 指标来自后端注册表，仅显示当前账号可见且已批准的条目）</label>
            <PageMetricSelector pages={pages} pageKey={editor.page_key ?? ""} metricKey={editor.metric_key ?? ""}
              metrics={metrics} pagesLoading={pagesLoading} pagesError={pagesError}
              metricsLoading={metricsLoading} metricsError={metricsError}
              onRetryPages={() => void loadPages()} onRetryMetrics={() => { if (editor.page_key) void loadMetrics(editor.page_key, editor.metric_key ?? null); }}
              onPageChange={selectPageForEditor} onMetricChange={selectMetric}/>
          </>}
          {metricRule && metricCatalogNotice && <Alert type="warning" showIcon
            message="预警指标目录中未找到当前草稿引用的指标" description={metricCatalogNotice} />}
          {metricCatalog && <div className="nr-metric-info">
            <Typography.Paragraph>{metricCatalog.description}</Typography.Paragraph>
            <Typography.Text type="secondary">
              时间口径：{metricCatalog.business_timezone} 刷新快照；新鲜度上限：
              {metricCatalog.freshness_max_minutes == null ? "未批准（保持 null）" : `${metricCatalog.freshness_max_minutes} 分钟`}；
              触发说明：{metricCatalog.trigger_cadence}（P1 不启动事件）。
            </Typography.Text>
          </div>}
          {metricRule && <Alert type="info" showIcon message="新指标草稿不请求真实通知对象目录"
            description="新指标默认不配置收件人。当前仅支持保存草稿与合成模拟，不提供启用入口，不会发送通知。" />}
          {!metricRule && <>
          <Alert type="info" showIcon message="旧通知规则保持业务事件配置"
            description="旧规则编辑不提供预警指标目录选择器，不能在此切换到指标类型；新建指标草稿请使用“新增规则”。"/>
          <label>业务事件</label><Select aria-label="业务事件" value={editor.event_key} options={eventOptions} showSearch optionFilterProp="label"
            onChange={v => { const first = Object.keys(fields[v]).find(k => fields[v][k] === "number") ?? Object.keys(fields[v])[0]; change({ event_key: v, scope: {},
              condition: { logic: "and", groups: [{ logic: "and", conditions: [freshCondition(first, fields[v][first])] }] }, branches: [] }); }}/>
          <label>适用范围（可选，按平台、店铺等限制）</label>
          {Object.entries(fieldTypes).filter(([, t]) => t === "text").slice(0, 5).map(([key]) => <div className="nr-scope-row" key={key}>
            <Typography.Text>{FIELD_LABELS[key] ?? key}</Typography.Text>
            <Select mode="tags" style={{ flex: 1 }} placeholder="留空表示不限；输入值回车"
              value={editor.scope[key] ?? []}
              onChange={v => change({ scope: { ...editor.scope, [key]: v } })}/>
          </div>)}
          <Checkbox checked={false} disabled>通知发送暂不可启用（无迁移模式）</Checkbox>
          <Typography.Text type="secondary">新规则默认停用。启用不代表自动接入业务事件，需由后端按接口推送标准化业务数据。</Typography.Text>
          </>}
          {metricRule && <>
          <label>适用范围（只缩小指标范围，留空表示不限）</label>
          {metricCatalog ? Object.entries(metricCatalog.scope_fields).map(([dimension, factKey]) => <div className="nr-scope-row" key={factKey}>
            <Typography.Text>{dimension}（{factKey}）</Typography.Text>
            <Select mode="tags" style={{ flex: 1 }} aria-label={`范围 ${factKey}`} placeholder="留空表示不限；输入值回车"
              value={editor.scope[factKey] ?? []}
              onChange={v => change({ scope: { ...editor.scope, [factKey]: v } })}/>
          </div>) : <Typography.Text type="secondary">目录未加载，范围字段不可编辑；请先完成页面与指标选择。</Typography.Text>}
          <Checkbox checked={false} disabled>规则启用暂不可用（P1 仅保存草稿）</Checkbox>
          <Typography.Text type="secondary">新指标草稿始终 enabled=false；页面不提供启用入口。</Typography.Text>
          </>}
        </div>}
        {editorTab === "condition" && <div className="nr-section">
          <Alert type="info" showIcon message="条件按受控业务字段判断；数据缺失会返回“无法判断”，不会视为零。"/>
          {metricRule && <Alert type="warning" showIcon message="硬准入条件由系统固定：采购单阶段属于 S2/S3/S4、已归属店铺、逾期天数 > 0。自定义条件只能缩小范围，不能放宽。" />}
          {metricRule && !metricCatalog && <Alert type="error" showIcon message="未读取到指标目录定义，无法编辑条件；请重新选择已批准指标。" />}
          {(!metricRule || metricCatalog) && <NotificationConditionEditor value={editor.condition} fieldTypes={fieldTypes}
            catalogFields={metricRule ? metricCatalog?.condition_fields : undefined}
            onChange={condition => change({ condition })}/>}
          {metricRule && <Typography.Text type="secondary">条件字段与运算符来自指标目录；数值单位与枚举值同样来自目录。</Typography.Text>}
          <Divider style={{ margin: "8px 0" }}/>
          {metricRule && <Alert type="info" showIcon message="新指标的恢复条件与条件分支同样只使用该指标的目录字段；切换指标会重置这些内容。" />}
          <Checkbox checked={!!editor.recovery_condition} onChange={e => change({ recovery_condition:
            e.target.checked ? CopyJson(editor.condition) : null })}>单独设置恢复阈值（避免指标在边界波动）</Checkbox>
          {editor.recovery_condition && <Card size="small" title="恢复条件：符合时解除当前异常">
            <NotificationConditionEditor fieldTypes={fieldTypes} value={editor.recovery_condition}
              catalogFields={metricRule ? metricCatalog?.condition_fields : undefined}
              onChange={recovery_condition => change({ recovery_condition })}/>
          </Card>}
          <Divider style={{ margin: "8px 0" }}/>
          <Typography.Text strong>条件分支（可选：根据严重程度发送给不同对象）</Typography.Text>
          {editor.branches.map((branch, i) => <Card size="small" key={i} title={<Input size="small" style={{ width: 220 }} value={branch.label} onChange={e =>
            change({ branches: editor.branches.map((b, j) => i === j ? { ...b, label: e.target.value } : b) })}/>} extra={<Button danger type="text" icon={<DeleteOutlined />} onClick={() => change({ branches: editor.branches.filter((_, j) => j !== i) })}/> }>
            <NotificationConditionEditor fieldTypes={fieldTypes} catalogFields={metricRule ? metricCatalog?.condition_fields : undefined} value={branch.when} onChange={when => change({ branches: editor.branches.map((b, j) => j === i ? { ...b, when } : b) })}/>
            <Divider/>{metricRule ? <Typography.Text type="secondary">新指标草稿的分支收件人保持为空，不读取真实收件人目录。</Typography.Text> :
              <ReceiverEditor targets={targets} targetsError={targetsError} value={branch.recipients}
                onChange={recipients => change({ branches: editor.branches.map((b, j) => j === i ? { ...b, recipients } : b) })}/>}
            <Input.TextArea rows={2} style={{ marginTop: 12 }} value={branch.group_template}
              onChange={e => change({ branches: editor.branches.map((b, j) => j === i ? { ...b, group_template: e.target.value } : b) })}/>
            <Input.TextArea rows={2} style={{ marginTop: 8 }} value={branch.personal_template}
              onChange={e => change({ branches: editor.branches.map((b, j) => j === i ? { ...b, personal_template: e.target.value } : b) })}/>
          </Card>)}
          <Button icon={<PlusOutlined />} size="small" disabled={editor.branches.length >= 8} onClick={() => change({
            branches: [...editor.branches, { label: "严重分支", when: { logic: "and", groups: [{ logic: "and", conditions: [metricRule && metricCatalog?.condition_fields[0] ? metricCondition(metricCatalog.condition_fields[0]) : { field: fieldTypes.risk_level ? "risk_level" : Object.keys(fieldTypes)[0], op: "eq", value: "critical" }] }] },
              recipients: emptyRecipients(), group_template: editor.group_template, personal_template: editor.personal_template }],
          })}>添加条件分支</Button>
        </div>}
        {editorTab === "recipient" && <div className="nr-section">
          {metricRule ? <Alert type="info" showIcon message="新指标草稿不配置收件人"
            description="P1 只保存草稿与合成模拟，不发送消息，也不会调用真实通知对象目录（targets）。草稿收件配置保持为空。" /> :
          <><ReceiverEditor value={editor.recipients} onChange={recipients => change({ recipients })} targets={targets} targetsError={targetsError}/>
          <Typography.Text type="secondary">指定人员与动态负责人均基于服务端已登记的飞书 Open ID；若仅配置 Webhook，个人私聊不会自动可用。</Typography.Text>
          </>}
        </div>}
        {editorTab === "policy" && <div className="nr-section">
          {metricRule && <Alert type="info" showIcon message="新指标发送策略仅随草稿保存，不启用、不发送。"
            description="切换指标会重置为默认策略。" />}
          <div className="nr-pair"><div><label>发送方式</label><Select value={editor.policy.mode}
            options={[{ label: "立即发送", value: "immediate" }, { label: "指定时间发送", value: "daily" }, { label: "延后合并窗口", value: "aggregate" }]}
            onChange={mode => change({ policy: { ...editor.policy, mode } })}/></div>
            <div><label>时区</label><Select value={editor.policy.timezone}
              options={[{ label: "北京时间", value: "Asia/Shanghai" }, { label: "美国东部", value: "America/New_York" }, { label: "UTC", value: "UTC" }]}
              onChange={timezone => change({ policy: { ...editor.policy, timezone } })}/></div></div>
          <div className="nr-pair"><div><label>定时发送时间（HH:MM）</label><Input value={editor.policy.daily_time} placeholder="09:00" onChange={e => change({ policy: { ...editor.policy, daily_time: e.target.value } })}/></div>
            <div><label>延后窗口（分钟）</label><InputNumber min={5} max={1440} value={editor.policy.aggregate_minutes} onChange={v => change({ policy: { ...editor.policy, aggregate_minutes: v ?? 30 } })}/></div></div>
          <div className="nr-pair"><div><label>冷却时间（分钟）</label><InputNumber min={0} max={10080} value={editor.policy.cooldown_minutes} onChange={v => change({ policy: { ...editor.policy, cooldown_minutes: v ?? 0 } })}/></div>
            <div><label>每日发送上限（按规则）</label><InputNumber min={1} max={10000} value={editor.policy.daily_limit} onChange={v => change({ policy: { ...editor.policy, daily_limit: v ?? 100 } })}/></div></div>
          <div className="nr-pair"><div><label>触发方式</label><Select value={editor.policy.trigger}
            options={[{ label: "首次进入异常状态", value: "on_enter" }, { label: "持续异常允许重复", value: "repeat" }]}
            onChange={trigger => change({ policy: { ...editor.policy, trigger } })}/></div>
            <div><label>连续命中次数（防抖）</label><InputNumber min={1} max={10} value={editor.policy.debounce_samples} onChange={v => change({ policy: { ...editor.policy, debounce_samples: v ?? 1 } })}/></div></div>
          <Checkbox checked={editor.policy.send_recovery} onChange={e => change({ policy: { ...editor.policy, send_recovery: e.target.checked } })}>恢复正常时发送通知</Checkbox>
          <div className="nr-pair"><div><label>免打扰开始（可空）</label><Input placeholder="22:00" value={editor.policy.quiet_from ?? ""} onChange={e => change({ policy: { ...editor.policy, quiet_from: e.target.value || null } })}/></div>
            <div><label>免打扰结束（可空）</label><Input placeholder="08:00" value={editor.policy.quiet_until ?? ""} onChange={e => change({ policy: { ...editor.policy, quiet_until: e.target.value || null } })}/></div></div>
          <Divider/><Typography.Text strong>逾期升级</Typography.Text>
          <div><label>未处理多少分钟后升级（0 表示不升级）</label><InputNumber min={0} max={10080} value={editor.policy.escalation_minutes} onChange={v => change({ policy: { ...editor.policy, escalation_minutes: v ?? 0 } })}/></div>
          {editor.policy.escalation_minutes > 0 && (metricRule
            ? <Typography.Text type="secondary">新指标草稿的升级收件人保持为空，不读取真实收件人目录。</Typography.Text>
            : <ReceiverEditor value={editor.policy.escalation_recipients} targets={targets} targetsError={targetsError}
              onChange={escalation_recipients => change({ policy: { ...editor.policy, escalation_recipients } })}/>)}
          <Typography.Text type="secondary">升级基于后台异常状态和确认记录，不以飞书消息已发送当作已处理。</Typography.Text>
        </div>}
        {editorTab === "template" && <div className="nr-section">
          <label>群通知模板</label><Input.TextArea rows={5} value={editor.group_template} onChange={e => change({ group_template: e.target.value })}/>
          <label>个人私聊模板</label><Input.TextArea rows={5} value={editor.personal_template} onChange={e => change({ personal_template: e.target.value })}/>
          {metricRule ? <Typography.Text type="secondary">
            仅允许指标条件字段与 {"{event_key}"}、{"{message}"}：{templateVariables.length ? templateVariables.map(k => `{${k}}`).join("、") : "目录未加载"}。无值字段显示“—”。
          </Typography.Text> : <Typography.Text type="secondary">支持字段变量，例如 {"{sku}"}、{"{available_stock}"}、{"{message}"}。无值字段显示“—”。</Typography.Text>}
          <PreviewText rule={editor}/>
        </div>}
        {editorTab === "simulate" && <div className="nr-section">
          {metricRule ? <NotificationMetricSimulation rule={editor} metric={metricCatalog ?? undefined}/> : <>
          <Alert type="info" showIcon message="离线样本模拟，不产生发送记录，也不会通知飞书。"/>
          {activeFieldNames.map(field => <div className="nr-sample" key={field}><Typography.Text>{FIELD_LABELS[field] ?? field}</Typography.Text>
            {fieldTypes[field] === "number" ? <InputNumber value={sample[field] as number | undefined} placeholder="输入测试数据"
              onChange={v => setSample(s => ({ ...s, [field]: v ?? 0 }))}/> :
              fieldTypes[field] === "bool" ? <Checkbox checked={Boolean(sample[field])}
                onChange={e => setSample(s => ({ ...s, [field]: e.target.checked }))}>是</Checkbox> :
              <Input value={String(sample[field] ?? "")} onChange={e => setSample(s => ({ ...s, [field]: e.target.value }))}/>}
          </div>)}
          <Button type="primary" loading={sampleBusy} onClick={() => void runSimulation()}>模拟验证</Button>
          {simulation && <Alert type={simulation.matches ? "success" : simulation.unknowns ? "warning" : "info"} showIcon
            message={simulation.matches ? "规则命中" : simulation.unknowns ? "部分字段缺失，无法判断" : "规则未命中"}
            description={`匹配 ${simulation.matches}，数据缺失 ${simulation.unknowns}，不匹配 ${simulation.no_matches}`}/>}
          </>}
        </div>}
      </div>}
    </Modal>
    <Modal title="历史版本" open={historyId !== null} onCancel={() => setHistoryId(null)} footer={null} width={650}>
      <Table size="small" rowKey="version" dataSource={revisions} pagination={{ pageSize: 10 }} columns={[
        { title: "版本", dataIndex: "version", render: (v: number) => `V${v}` },
        { title: "修改时间", dataIndex: "created_at" },
        { title: "操作", render: (_: unknown, rev: NotificationRuleRevision) => canManage && <Popconfirm
          title="恢复该版本？" description="恢复后默认停用，需要检查并再次启用。"
          onConfirm={() => historyId && restoreNotificationRevision(historyId, rev.version)
            .then(() => { setHistoryId(null); messageApi.success("版本已恢复（已停用）"); void load(); })
            .catch(() => messageApi.error("历史版本恢复失败"))}
        ><Button type="link" size="small">恢复</Button></Popconfirm> },
      ]}/>
    </Modal>
    <Modal title="人员飞书身份映射" open={personModal} onCancel={() => setPersonModal(false)} footer={null} width={610}>
      <Alert type="info" showIcon message="用于向员工发送私聊通知。需具备可用的飞书应用机器人和发送权限；不要粘贴个人 access token。"/>
      <Table size="small" style={{ marginTop: 12 }} rowKey="id" dataSource={targets.people}
        pagination={{ pageSize: 5 }} columns={[{ title: "员工", dataIndex: "name" },
          { title: "员工标识", dataIndex: "employee_key" }, { title: "飞书映射", dataIndex: "mapped", render: (v: boolean) => v ? "已配置" : "缺失" }]}/>
      <Form layout="vertical" onFinish={async () => {
        try { await saveNotificationPerson({ name: personName, employee_key: employeeKey, feishu_open_id: openId });
          setPersonName(""); setEmployeeKey(""); setOpenId(""); messageApi.success("人员映射已保存"); await load(); }
        catch { messageApi.error("人员映射保存失败"); }
      }}>
        <Form.Item label="员工姓名" required><Input value={personName} onChange={e => setPersonName(e.target.value)}/></Form.Item>
        <Form.Item label="内部员工标识" required><Input value={employeeKey} onChange={e => setEmployeeKey(e.target.value)}/></Form.Item>
        <Form.Item label="飞书 Open ID" required><Input.Password autoComplete="off" value={openId} onChange={e => setOpenId(e.target.value)}/></Form.Item>
        <Button htmlType="submit" type="primary" disabled={!personName.trim() || !employeeKey.trim() || !openId.trim()}>保存人员映射</Button>
      </Form>
    </Modal>
    <Modal title="通知发送记录" open={logOpen} onCancel={() => setLogOpen(false)} footer={null} width={800}>
      <Table size="small" rowKey="id" dataSource={deliveries} pagination={{ pageSize: 10 }} columns={[
        { title: "消息事件", dataIndex: "event_id", ellipsis: true },
        { title: "对象", dataIndex: "kind", width: 70, render: (k: string) => k === "group" ? "群" : "个人" },
        { title: "状态", dataIndex: "status", width: 85 },
        { title: "重试", dataIndex: "attempts", width: 60 },
        { title: "失败代码", dataIndex: "error_code", ellipsis: true },
      ]}/>
    </Modal>
  </Card>;
}
