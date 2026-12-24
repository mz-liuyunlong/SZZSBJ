import type { ApiDocModule } from "./apiDocsTypes";
const base = "/api/business-rules/notification-studio";
const routes = [
  [
    "GET",
    "",
    "规则与页面字段",
    "pages、scopes、options、accounts、rules、installed、trial_enabled、auto_enabled、outbound",
  ],
  ["POST", "", "保存、上线或暂停", "id、version、status、规则配置"],
  ["GET", "/{rule_id}/versions", "历史版本", "最近 50 个版本"],
  ["POST", "/trial", "飞书试发入队", "count 入队数，不代表送达"],
  ["GET", "/deliveries", "投递记录", "状态、尝试次数、原因、飞书回执"],
] as const;
export const studioDocs: ApiDocModule = {
  key: "notification-studio",
  name: "通知规则中心",
  icon: "🔔",
  desc: "业务页面触发规则，详情见 docs/api/notification-studio.md",
  levels: [
    {
      name: "通知规则",
      desc: "运行规则与投递",
      apis: routes.map(([method, suffix, title, result], i) => ({
        id: "studio-" + i,
        moduleKey: "notification-studio",
        moduleName: "通知规则中心",
        levelName: "通知规则",
        levelDesc: "运行规则与投递",
        method,
        title,
        path: base + suffix,
        purpose: title,
        scenario: "业务配置中心 → 通知规则",
        requestMode:
          method === "POST"
            ? suffix
              ? "request_id + spec"
              : "id + version + action + spec"
            : "按路径查询",
        successReturn: result,
        authScope: "有效超管配置，个人按原页面、范围和字段复核。群仅任务状态通用提醒，试发仅固定示例",
        queryParams: [],
        bodyParams: [],
        returnFields: [
          {
            name: "data",
            type: "object | array",
            required: true,
            description: result,
          },
        ],
        requestExample: { method, url: base + suffix },
        responseExample: {
          success: true,
          data: { note: result },
          error: null,
          meta: null,
          request_id: "example",
        },
      })),
    },
  ],
};
