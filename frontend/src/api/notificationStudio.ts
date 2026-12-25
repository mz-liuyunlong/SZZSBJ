import { backendRequest, BackendRequestError } from "@/api/backendApi";
export type Parameter = {
  label: string;
  unit: string;
  choices: Record<string, string>;
  sample: string | number;
  initial: number;
  op: string;
};
export type ScopeItem = { ref: string; code: string; label: string };
export type Rule = {
  id: string;
  version: number;
  status: string;
  checked_at?: string | null;
  error_code?: string | null;
  name: string;
  k: string;
  account: string | string[] | null;
  scope: string;
  selections: ScopeItem[];
  maxAge: number | null;
  match: string;
  conditions: Array<{ key: string; op: string; value: string[] | number }>;
  to: string[];
  timing: string;
  time: string;
  cooldown: string;
  limit: number;
  quiet: boolean;
  trigger: string;
  groupFields?: string[] | null;
  messageFields?: string[] | null;
  body: string;
};
export type Studio = {
  public_fields?: Record<string,string[]>;
  pages: Record<string, Record<string, Parameter>>;
  accounts: string[];
  scopes: Record<string, string[]>;
  options: ScopeItem[];
  people: Record<string, string>;
  rules: Rule[];
  installed: boolean;
  outbound: boolean;
  trial_enabled?: boolean;
  auto_enabled?: boolean;
};
export type Log = {
  id: string;
  title: string;
  target: string;
  created_at: string;
  status: string;
  attempts: number;
  reason: string | null;
  receipt: string | null;
  version: number | null;
};
const base = "/api/business-rules/notification-studio";
export const fetchStudio = async () =>
  (await backendRequest<Studio>(base)).data;
export async function fetchScope(page: string, scope: string, term: string) {
  return (
    await backendRequest<Studio>(
      base +
        "?" +
        new URLSearchParams({ scope_page: page, scope_kind: scope, term }),
    )
  ).data.options;
}
export const fetchLog = async () =>
  (await backendRequest<Log[]>(base + "/deliveries")).data;
export const fetchVersions = async (id: string) =>
  (await backendRequest<Rule[]>(base + "/" + id + "/versions")).data;
export async function submitRule(
  rule: Rule,
  action: string,
  requestId: string,
) {
  const { id, version, status, checked_at, error_code, ...spec } = rule;
  void status;
  void checked_at;
  void error_code;
  if (action === "试发")
    return (
      await backendRequest<{ count: number }>(base + "/trial", {
        method: "POST",
        body: JSON.stringify({ spec, request_id: requestId }),
      })
    ).data;
  return (
    await backendRequest<Rule>(base, {
      method: "POST",
      body: JSON.stringify({ id, version, action, spec }),
    })
  ).data;
}
const messages: Record<string, string> = {
  FEISHU_APP_NOT_CONFIGURED_IN_CURRENT_BACKEND:
    "当前环境未开启飞书目录或缺少应用凭据。群机器人无需读取目录。",
  FEISHU_BACKEND_SETTINGS_UNAVAILABLE: "暂时无法读取飞书应用配置",
  FEISHU_DIRECTORY_READ_FAILED:
    "读取失败，请检查飞书应用凭据、通讯录和群聊权限或网络。可直接选择群机器人。",
  FEISHU_ENDPOINT_INVALID: "请填写飞书群机器人完整的 HTTPS Webhook 地址",
  NOTICE_SCOPE_INVALID: "监控范围已变化，请重新选择",
  NOTICE_ACCOUNT_DENIED: "当前没有可用的数据权限，请联系管理员",
  NOTICE_OUTBOUND_DISABLED: "飞书发送未开启，可先保存草稿",
  NOTICE_TRIAL_DISABLED: "试发已暂停，请使用模拟验证",
  NOTICE_AUTO_DISABLED: "自动发送已暂停，请先保存草稿",
  NOTICE_APPLICATION_UNAVAILABLE:
    "飞书应用暂不可用，请检查应用机器人配置，或仅选择群聊机器人",
  NOTICE_TARGET_DENIED:
    "通知对象已失效或不在可见范围，请刷新目录并检查机器人状态",
  RULE_OR_TARGET_CHANGED: "规则、权限或发送开关已变化",
  FEISHU_RESPONSE_UNKNOWN: "飞书未返回明确结果，请先核实收件情况",
  FEISHU_REJECTED: "飞书拒绝接收消息，请检查应用权限和通知对象",
  NOTICE_AGE_REQUIRED: "请设置数据有效期",
  NOTICE_RATE_LIMIT: "试发达到限额，请稍后再试",
  NOTICE_SELECT_FIXED_RECIPIENT: "试发需选择固定群或人员，不能使用动态负责人",
  NOTICE_VERSION_CONFLICT: "规则版本发生变化，请刷新后重试",
  NOTIFICATION_STUDIO_MIGRATION_REQUIRED:
    "当前数据库尚未安装通知规则表（0125）",
  NOTIFICATION_RULE_MAINTENANCE: "维护中，请稍后再试",
  OWNER_UNAVAILABLE: "负责人未映射或未获授权",
  NO_FRESH_DATA: "暂无有效期内的新数据",
  DAILY_LIMIT: "今日达到上限",
  MISSING_FACTS: "部分数据缺失",
  SCAN_LIMIT: "数据量超出单次扫描上限",
  ACCOUNT_OR_TARGET_UNAVAILABLE: "账号或接收目标已失效",
  SCAN_FAILED: "数据读取失败",
  queued: "排队中",
  sent: "已送达飞书接口",
  retry: "等待重试",
  blocked: "已阻止",
  failed: "失败",
  unknown: "待核实",
};
export const explain = (key: string) => messages[key] ?? key;
export function describeError(e: unknown) {
  if (e instanceof BackendRequestError)
    return (
      messages[e.code ?? ""] ??
      (e.status === 403
        ? "当前账号无操作权限"
        : e.status === 422
          ? "请检查规则字段、时间和数值"
          : e.code || "请求失败，请重试")
    );
  return "操作未完成，请检查连接后重试";
}
