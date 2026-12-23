import type { ApiDocItem, ApiDocModule } from "./apiDocsTypes";

const base = "/api/business-rules/notification-rules/pilot";
const bodies: Record<string, ApiDocItem["bodyParams"]> = {
  "/activate": [
    { name: "rule_id", type: "UUID", required: true, description: "已保存的通知规则 ID" },
    { name: "expected_version", type: "integer", required: true, description: "管理员确认的草稿版本" },
  ],
  "/test": [{ name: "request_id", type: "UUID", required: true, description: "固定文本试发的去重 ID" }],
};

const endpoints = [
  ["", "GET", "查看试点状态"],
  ["/activate", "POST", "启用采购计划失败通知"],
  ["/pause", "POST", "暂停自动通知"],
  ["/test", "POST", "加入一条固定试发消息"],
  ["/deliveries", "GET", "查看投递记录"],
] as const;

export const notificationPilotApiDocs: ApiDocModule = {
  key: "notification_pilot",
  name: "通知规则",
  icon: "🔔",
  desc: "采购计划失败通知试点",
  levels: [{
    name: "飞书试点",
    desc: "规则版本启用、固定试发和飞书投递回执",
    apis: endpoints.map(([suffix, method, title]): ApiDocItem => ({
      id: `notification-pilot${suffix.replace("/", "-")}`,
      moduleKey: "notification_pilot",
      moduleName: "通知规则",
      levelName: "飞书试点",
      levelDesc: "领星采购计划同步失败",
      method,
      title,
      path: base + suffix,
      purpose: title,
      requestMode: method === "GET" ? "Query / 无 Body" : "JSON / 按接口参数",
      scenario: "业务配置中心 › 通知规则",
      authScope: "超级管理员；采购计划 primary 与试点群白名单",
      successReturn: "统一 success/data/error/meta/request_id",
      queryParams: suffix === "/deliveries" ? [
        { name: "limit", type: "integer", required: false, description: "1 至 100，默认 50" },
      ] : [],
      bodyParams: bodies[suffix] ?? [],
      returnFields: [{
        name: "data", type: suffix === "/deliveries" ? "DeliveryRead[]" : "object", required: true,
        description: "试点状态或投递记录，完整说明见 docs/api/notification-purchase-plan-pilot.md",
      }],
      requestExample: { method, url: base + suffix },
      responseExample: {
        success: true,
        data: suffix === "/deliveries" ? [] : suffix === "/test"
          ? { id: "<delivery-id>", status: "queued", provider_message_id: null }
          : { configured: false, rule_id: null, rule_version: null, activated_at: null },
        error: null, meta: null, request_id: "example-request",
      },
    })),
  }],
};
