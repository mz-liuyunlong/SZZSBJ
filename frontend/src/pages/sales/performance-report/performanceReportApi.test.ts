import { afterEach, describe, expect, it, vi } from "vitest";
import { BackendRequestError } from "@/api/backendApi";
import {
  PERFORMANCE_REPORT_API_PATH,
  PERFORMANCE_REPORT_PERMISSIONS,
  PERFORMANCE_REPORT_QUERY_KEYS,
  PERFORMANCE_REPORT_QUERY_ROOT,
  buildPerformanceReportSearch,
  fetchPerformanceReport,
  intersectPerformanceReportCapabilities,
  performanceReportCapabilities,
  performanceReportCapabilitySignature,
  performanceReportErrorInfo,
  performanceReportPermissionSignature,
  performanceReportResponseCapabilities,
  samePerformanceReportCapabilities,
} from "@/pages/sales/performance-report/performanceReportApi";
import type { PerformanceReportData } from "@/pages/sales/performance-report/performanceReportTypes";

const emptyReport: PerformanceReportData = {
  period: "week",
  start_date_la: "2026-12-12",
  end_date_la: "2026-12-18",
  previous_start_date_la: "2026-12-05",
  previous_end_date_la: "2026-12-11",
  can_view_all: false,
  can_view_profit: false,
  can_view_margin: false,
  options: { stores: [], owners: [] },
  warnings: [],
  currencies: [],
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("performance report API layer", () => {
  it("keeps the contract permission keys and query keys centralized", () => {
    expect(PERFORMANCE_REPORT_API_PATH).toBe("/api/sales/performance-report");
    expect(PERFORMANCE_REPORT_PERMISSIONS).toEqual({
      page: "page:sales:performance-report:view",
      orderProfitPage: "page:sales:order-profit:view",
      viewAll: "action:sales:performance-report:view-all",
      grossProfitField: "field:sales:order-profit:gross-profit",
      profitMarginField: "field:sales:order-profit:profit-margin",
    });
    expect(PERFORMANCE_REPORT_QUERY_KEYS).toEqual({
      period: "period",
      startDateLa: "start_date_la",
      endDateLa: "end_date_la",
      storeId: "store_id",
      ownerRef: "owner_ref",
    });
  });

  it("builds single-valued query params and omits blank optional filters", () => {
    const base = buildPerformanceReportSearch({
      period: "week",
      startDateLa: "2026-12-12",
      endDateLa: "2026-12-18",
    });
    expect(base).toBe("period=week&start_date_la=2026-12-12&end_date_la=2026-12-18");

    const withFilters = buildPerformanceReportSearch({
      period: "day",
      startDateLa: "2026-12-24",
      endDateLa: "2026-12-24",
      storeId: " 9001 ",
      ownerRef: " Alice ",
    });
    const params = new URLSearchParams(withFilters);
    expect(params.getAll("store_id")).toEqual(["9001"]);
    expect(params.getAll("owner_ref")).toEqual(["Alice"]);
    expect(params.getAll("period")).toEqual(["day"]);
    expect(params.getAll("start_date_la")).toEqual(["2026-12-24"]);

    const blanks = new URLSearchParams(buildPerformanceReportSearch({
      period: "month",
      startDateLa: "2026-11-01",
      endDateLa: "2026-11-30",
      storeId: "   ",
      ownerRef: "",
    }));
    expect(blanks.has("store_id")).toBe(false);
    expect(blanks.has("owner_ref")).toBe(false);
  });

  it("calls the contract route and returns the data payload", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      success: true,
      data: emptyReport,
      error: null,
      meta: null,
      request_id: "synthetic",
    }), { headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchPerformanceReport({
      period: "week",
      startDateLa: "2026-12-12",
      endDateLa: "2026-12-18",
    });

    expect(result).toEqual(emptyReport);
    expect(fetchMock).toHaveBeenCalledWith(
      `${PERFORMANCE_REPORT_API_PATH}?period=week&start_date_la=2026-12-12&end_date_la=2026-12-18`,
      expect.objectContaining({ credentials: "same-origin" }),
    );
  });

  it("propagates backend envelope errors with their code", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      success: false,
      data: null,
      error: { code: "DATA_SCOPE_DENIED", message: "数据范围不允许", details: {} },
      meta: null,
      request_id: "synthetic",
    }), { status: 403, headers: { "Content-Type": "application/json" } })));

    await expect(fetchPerformanceReport({
      period: "day",
      startDateLa: "2026-12-24",
      endDateLa: "2026-12-24",
    })).rejects.toMatchObject({
      status: 403,
      code: "DATA_SCOPE_DENIED",
    });
  });
});

describe("performanceReportErrorInfo", () => {
  it("maps authentication, permission, scope, validation, server and network errors", () => {
    expect(performanceReportErrorInfo(new BackendRequestError(401, "UNAUTHORIZED"))).toMatchObject({
      kind: "authentication",
      canRetry: false,
      canClearOwnerFilter: false,
    });
    expect(performanceReportErrorInfo(new BackendRequestError(403, "FORBIDDEN"))).toMatchObject({
      kind: "permission",
      title: "无权限查看运营业绩报表",
      canRetry: false,
    });
    expect(performanceReportErrorInfo(new BackendRequestError(403, "DATA_SCOPE_DENIED"))).toMatchObject({
      kind: "scope",
      canRetry: true,
      canClearOwnerFilter: false,
    });
    expect(performanceReportErrorInfo(
      new BackendRequestError(403, "DATA_SCOPE_DENIED"),
      { hasOwnerFilter: true },
    )).toMatchObject({
      kind: "scope",
      canClearOwnerFilter: true,
      canRetry: true,
    });
    expect(performanceReportErrorInfo(new BackendRequestError(422, "VALIDATION_ERROR"))).toMatchObject({
      kind: "validation",
      canRetry: false,
    });
    expect(performanceReportErrorInfo(new BackendRequestError(500, "INTERNAL_ERROR"))).toMatchObject({
      kind: "server",
      canRetry: true,
    });
    expect(performanceReportErrorInfo(
      new BackendRequestError(0, "NETWORK_ERROR", undefined, "network"),
    )).toMatchObject({
      kind: "network",
      canRetry: true,
    });
    expect(performanceReportErrorInfo(new Error("boom"))).toMatchObject({
      kind: "unknown",
      canRetry: true,
    });
  });

  it("gives owner-specific copy when a DATA_SCOPE_DENIED came from the owner filter", () => {
    const info = performanceReportErrorInfo(
      new BackendRequestError(403, "DATA_SCOPE_DENIED"),
      { hasOwnerFilter: true },
    );
    expect(info.description).toContain("所选负责人");
    expect(info.description).toContain("清除负责人筛选");
  });
});

describe("performance report authorization capability helpers", () => {
  it("derives capabilities from permission keys including super-admin wildcard", () => {
    expect(performanceReportCapabilities([
      PERFORMANCE_REPORT_PERMISSIONS.viewAll,
      PERFORMANCE_REPORT_PERMISSIONS.grossProfitField,
      PERFORMANCE_REPORT_PERMISSIONS.profitMarginField,
    ])).toEqual({ canViewAll: true, canViewProfit: true, canViewMargin: true });
    expect(performanceReportCapabilities([
      PERFORMANCE_REPORT_PERMISSIONS.viewAll,
      PERFORMANCE_REPORT_PERMISSIONS.grossProfitField,
    ])).toEqual({ canViewAll: true, canViewProfit: true, canViewMargin: false });
    expect(performanceReportCapabilities([PERFORMANCE_REPORT_PERMISSIONS.viewAll]))
      .toEqual({ canViewAll: true, canViewProfit: false, canViewMargin: false });
    expect(performanceReportCapabilities(["*"]))
      .toEqual({ canViewAll: true, canViewProfit: true, canViewMargin: true });
    expect(performanceReportCapabilities(undefined))
      .toEqual({ canViewAll: false, canViewProfit: false, canViewMargin: false });
  });

  it("never widens observed capabilities and signs them stably", () => {
    const full = { canViewAll: true, canViewProfit: true, canViewMargin: true };
    const self = performanceReportResponseCapabilities({
      can_view_all: false,
      can_view_profit: false,
      can_view_margin: false,
    });
    expect(self).toEqual({ canViewAll: false, canViewProfit: false, canViewMargin: false });
    expect(intersectPerformanceReportCapabilities(full, self)).toEqual(self);
    expect(intersectPerformanceReportCapabilities(self, full)).toEqual(self);
    expect(samePerformanceReportCapabilities(full, { ...full })).toBe(true);
    expect(samePerformanceReportCapabilities(full, self)).toBe(false);
    expect(performanceReportCapabilitySignature(full)).toBe("111");
    expect(performanceReportCapabilitySignature(self)).toBe("000");
    expect(performanceReportCapabilitySignature({
      canViewAll: true, canViewProfit: true, canViewMargin: false,
    })).toBe("110");
  });

  it("keeps permission signatures order-independent and query root centralized", () => {
    expect(performanceReportPermissionSignature(["b", "a", "c"]))
      .toBe(performanceReportPermissionSignature(["c", "b", "a"]));
    expect(performanceReportPermissionSignature(undefined)).toBe("");
    expect(PERFORMANCE_REPORT_QUERY_ROOT).toEqual(["sales", "performance-report"]);
  });
});
