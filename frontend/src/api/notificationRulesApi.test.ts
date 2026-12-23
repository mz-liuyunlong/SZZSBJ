import { beforeEach, describe, expect, it, vi } from "vitest";

const backendRequestMock = vi.hoisted(() => vi.fn());
vi.mock("@/api/backendApi", () => ({ backendRequest: backendRequestMock }));

import {
  getNotificationMetrics, getNotificationPages, getNotificationRevisions,
  putNotificationRule, restoreNotificationRevision, simulateNotificationRule,
  type NotificationRule,
} from "@/api/notificationRulesApi";

const metricRule: NotificationRule = {
  name: "采购逾期草稿", event_key: "metric_alert", enabled: false,
  page_key: "pmc_purchase_board", metric_key: "pmc_purchase_board.overdue_purchase_order",
  scope: {}, condition: { logic: "and", groups: [{ logic: "and", conditions: [{ field: "overdue_days", op: "gt", value: 0 }] }] },
  recovery_condition: null, branches: [], recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false },
  group_template: "【{event_key}】", personal_template: "【{event_key}】",
  policy: { mode: "immediate", daily_time: "09:00", timezone: "UTC", aggregate_minutes: 30, quiet_from: null, quiet_until: null,
    cooldown_minutes: 60, daily_limit: 100, trigger: "on_enter", send_recovery: false, debounce_samples: 1, escalation_minutes: 0,
    escalation_recipients: { group_ids: [], people_ids: [], dynamic_roles: [], group_mention: false } },
};

beforeEach(() => backendRequestMock.mockReset());

describe("notification rules metric catalog API", () => {
  it("reads pages and page-scoped metrics from the frozen empty-suffix prefix", async () => {
    backendRequestMock.mockResolvedValueOnce({ data: [{ page_key: "pmc_purchase_board", label: "采购看板", permission_key: "page:pmc:purchase-board:view", metrics_count: 1 }] });
    const pages = await getNotificationPages();
    expect(backendRequestMock).toHaveBeenCalledWith("/api/business-rules/notification-rules/pages");
    expect(pages[0].metrics_count).toBe(1);

    backendRequestMock.mockResolvedValueOnce({ data: [] });
    await getNotificationMetrics("pmc_purchase_board");
    expect(backendRequestMock).toHaveBeenLastCalledWith("/api/business-rules/notification-rules/metrics?page_key=pmc_purchase_board");
  });

  it("encodes the page key in the metrics query", async () => {
    backendRequestMock.mockResolvedValue({ data: [] });
    await getNotificationMetrics("a/b c");
    expect(backendRequestMock).toHaveBeenCalledWith("/api/business-rules/notification-rules/metrics?page_key=a%2Fb%20c");
  });

  it("posts and updates rules on the empty suffix and never appends /rules", async () => {
    backendRequestMock.mockResolvedValue({ data: { id: "rule-1", version: 1 } });
    await putNotificationRule(metricRule);
    expect(backendRequestMock).toHaveBeenLastCalledWith("/api/business-rules/notification-rules", {
      method: "POST", body: JSON.stringify(metricRule),
    });
    await putNotificationRule(metricRule, "rule-1");
    expect(backendRequestMock).toHaveBeenLastCalledWith("/api/business-rules/notification-rules/rule-1", {
      method: "PUT", body: JSON.stringify(metricRule),
    });
    expect(backendRequestMock.mock.calls.every(([url]) => !String(url).includes("/rules"))).toBe(true);
  });

  it("sends synthetic samples and reads the versioned restore endpoints", async () => {
    backendRequestMock.mockResolvedValue({ data: { total: 1, matches: 0, unknowns: 1, no_matches: 0, delivery_count: 0,
      results: [{ object_key: "UI_SYNTHETIC_SAMPLE_1", result: "unknown", trace: [], branches: [], reason: "MISSING_HARD_FACT", rendered: { group: "", personal: "" } }] } });
    const samples = [{ object_key: "UI_SYNTHETIC_SAMPLE_1", facts: { stage_code: "S3", overdue_days: 5 } }];
    const result = await simulateNotificationRule(metricRule, samples);
    expect(backendRequestMock).toHaveBeenLastCalledWith("/api/business-rules/notification-rules/simulate", {
      method: "POST", body: JSON.stringify({ rule: metricRule, samples }),
    });
    expect(result.delivery_count).toBe(0);
    expect(result.results[0].result).toBe("unknown");

    backendRequestMock.mockResolvedValue({ data: [] });
    await getNotificationRevisions("rule-1");
    expect(backendRequestMock).toHaveBeenLastCalledWith("/api/business-rules/notification-rules/rule-1/versions");
    backendRequestMock.mockResolvedValue({ data: null });
    await restoreNotificationRevision("rule-1", 2);
    expect(backendRequestMock).toHaveBeenLastCalledWith("/api/business-rules/notification-rules/rule-1/restore/2", { method: "POST" });
  });

  it("never calls the live targets endpoint from the catalog client", async () => {
    backendRequestMock.mockResolvedValue({ data: [] });
    await getNotificationPages();
    await getNotificationMetrics("pmc_purchase_board");
    expect(backendRequestMock.mock.calls.some(([url]) => String(url).endsWith("/targets"))).toBe(false);
  });
});
