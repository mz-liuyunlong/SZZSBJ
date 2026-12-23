import { describe, expect, it } from "vitest";
import { apiDocModules } from "./apiDocsMockData";

describe("notification metrics catalog API docs", () => {
  it("registers the P1 catalog module in the API docs page", () => {
    const module = apiDocModules.find(item => item.key === "notification-metrics-catalog");
    expect(module).toBeDefined();
    const apis = module!.levels.flatMap(level => level.apis);
    expect(apis).toHaveLength(8);
    const keys = apis.map(api => `${api.method} ${api.path}`);
    expect(new Set(keys).size).toBe(8);
    expect(keys).toContain("GET /api/business-rules/notification-rules/pages");
    expect(keys).toContain("GET /api/business-rules/notification-rules/metrics");
    expect(keys).toContain("POST /api/business-rules/notification-rules/simulate");
    expect(keys).not.toContain("GET /api/business-rules/notification-rules/rules");
    expect(apis.every(api => !api.path.includes("/rules/"))).toBe(true);
    expect(module!.desc).toContain("不启用、不发送");
    expect(apis.find(api => api.path.endsWith("/simulate"))?.returnFields.some(f => f.name === "data.delivery_count")).toBe(true);
    expect(apis.find(api => api.method === "POST" && api.path === "/api/business-rules/notification-rules")?.purpose).toContain("409");
    expect(apis.some(api => /启用规则/.test(api.title))).toBe(false);
  });
});
