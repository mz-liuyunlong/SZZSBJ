/** Catalog defaults and errors for the draft editor; no production metric registry lives here. */
import { BackendRequestError } from "@/api/backendApi";
import { defaultNotificationRule, type Condition, type MetricField, type NotificationMetric, type NotificationRule } from "@/api/notificationRulesApi";

export const OP_OPTIONS = [
  { label: "等于", value: "eq" }, { label: "不等于", value: "ne" },
  { label: "大于", value: "gt" }, { label: "≥", value: "gte" },
  { label: "小于", value: "lt" }, { label: "≤", value: "lte" },
  { label: "包含", value: "contains" }, { label: "属于", value: "in" },
  { label: "不属于", value: "not_in" }, { label: "介于", value: "between" },
];

/** Legacy FIELDS editor default; catalog fields use metricCondition instead. */
export const freshCondition = (field: string, kind = "text"): Condition => ({
  field, op: kind === "number" ? "lte" : "eq",
  value: kind === "number" ? 0 : kind === "bool" ? false : "",
});

export function metricCondition(field: MetricField): Condition {
  const op = field.default_op ?? field.operators[0];
  return { field: field.key, op, value: field.default_value ?? (op === "in" || op === "not_in" ? [] : op === "between" ? [0, 0] : field.kind === "number" ? 0 : field.kind === "bool" ? false : field.enum_values?.[0] ?? "") };
}

export function metricDraft(metric: NotificationMetric, name = ""): NotificationRule {
  const rule = defaultNotificationRule(metric.event_key);
  const defaults = metric.condition_fields.filter(f => f.default_op != null && f.default_value != null);
  return { ...rule, name, page_key: metric.page_key, metric_key: metric.metric_key,
    condition: { logic: "and", groups: [{ logic: "and", conditions: (defaults.length ? defaults : metric.condition_fields.slice(0, 1)).map(metricCondition) }] },
    group_template: "【{event_key}】{message}", personal_template: "【{event_key}】{message}",
    policy: { ...rule.policy, timezone: "UTC", send_recovery: false } };
}

/** Single matcher shared by the initial draft edit and the catalog retry path. */
export function matchMetricCatalog(list: NotificationMetric[], pageKey?: string | null, metricKey?: string | null): NotificationMetric | null {
  if (!pageKey || !metricKey) return null;
  return list.find(m => m.page_key === pageKey && m.metric_key === metricKey) ?? null;
}

/** Blank catalog draft: no page or metric yet, so no legacy event or real recipient directory is used. */
export function blankCatalogDraft(name = ""): NotificationRule {
  const rule = defaultNotificationRule("metric_alert", "overdue_days");
  return { ...rule, name, page_key: null, metric_key: null, condition: { logic: "and", groups: [{ logic: "and", conditions: [] }] },
    group_template: "【{event_key}】{message}", personal_template: "【{event_key}】{message}",
    policy: { ...rule.policy, timezone: "UTC", send_recovery: false } };
}

export function notificationError(error: unknown): string {
  if (!(error instanceof BackendRequestError)) return "请求失败，请重试";
  const messages: Record<string, string> = {
    NOTIFICATION_METRIC_NOT_APPROVED: "指标尚未批准或不可见，请重新选择",
    NOTIFICATION_METRIC_PAGE_MISMATCH: "页面与指标不匹配",
    NOTIFICATION_METRIC_EVENT_MISMATCH: "指标与业务事件不匹配",
    NOTIFICATION_METRIC_FIELD_UNREGISTERED: "条件或范围字段未登记，请检查条件配置",
    NOTIFICATION_METRIC_OPERATOR_UNSUPPORTED: "条件运算符不受支持，请检查条件配置",
    NOTIFICATION_METRICS_DISABLED: "运行能力尚未开放，仅可保存草稿",
    NOTIFICATION_STORAGE_UNAVAILABLE: "草稿存储未就绪，请联系管理员检查迁移",
    NOTIFICATION_RULE_MAINTENANCE: "规则正在维护，暂不可保存或恢复，请稍后重试",
  };
  return `${error.status === 403 ? "当前账号无权限配置预警规则" : messages[error.code ?? ""] ?? "请求失败，请重试"}（${error.code ?? error.status}）`;
}
