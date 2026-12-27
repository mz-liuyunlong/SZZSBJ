/**
 * Typed API layer for GET /api/sales/performance-report.
 *
 * Centralizes query parameter names, permission keys, and error mapping so the
 * page never hard-codes contract strings. When ALERT-03A lands, only this file
 * should need adjustment for field/route changes.
 */
import { BackendRequestError, backendRequest } from "@/api/backendApi";
import { hasPermission } from "@/shared/permissions/mockAccess";
import type { PerformanceReportData, PerformanceReportQuery } from "@/pages/sales/performance-report/performanceReportTypes";

export const PERFORMANCE_REPORT_API_PATH = "/api/sales/performance-report";

/** Root query key for every cached slice of this report page. */
export const PERFORMANCE_REPORT_QUERY_ROOT = ["sales", "performance-report"] as const;

/** Manual query keys from the backend contract. Keep them in one place. */
export const PERFORMANCE_REPORT_QUERY_KEYS = {
  period: "period",
  startDateLa: "start_date_la",
  endDateLa: "end_date_la",
  storeId: "store_id",
  ownerRef: "owner_ref",
} as const;

export const PERFORMANCE_REPORT_PERMISSIONS = {
  page: "page:sales:performance-report:view",
  orderProfitPage: "page:sales:order-profit:view",
  viewAll: "action:sales:performance-report:view-all",
  grossProfitField: "field:sales:order-profit:gross-profit",
  profitMarginField: "field:sales:order-profit:profit-margin",
} as const;

export interface PerformanceReportCapabilities {
  canViewAll: boolean;
  canViewProfit: boolean;
  canViewMargin: boolean;
}

/** Capabilities the current browser auth snapshot claims for this page. */
export function performanceReportCapabilities(
  permissions: readonly string[] | undefined,
): PerformanceReportCapabilities {
  const canViewProfit = hasPermission(permissions, PERFORMANCE_REPORT_PERMISSIONS.grossProfitField);
  return {
    canViewAll: hasPermission(permissions, PERFORMANCE_REPORT_PERMISSIONS.viewAll),
    canViewProfit,
    canViewMargin: canViewProfit
      && hasPermission(permissions, PERFORMANCE_REPORT_PERMISSIONS.profitMarginField),
  };
}

/** Capabilities actually granted by a report response. */
export function performanceReportResponseCapabilities(
  data: Pick<PerformanceReportData, "can_view_all" | "can_view_profit" | "can_view_margin">,
): PerformanceReportCapabilities {
  return {
    canViewAll: data.can_view_all === true,
    canViewProfit: data.can_view_profit === true,
    canViewMargin: data.can_view_margin === true,
  };
}

/** Never widen authority from a response; only narrow it. */
export function intersectPerformanceReportCapabilities(
  current: PerformanceReportCapabilities,
  next: PerformanceReportCapabilities,
): PerformanceReportCapabilities {
  return {
    canViewAll: current.canViewAll && next.canViewAll,
    canViewProfit: current.canViewProfit && next.canViewProfit,
    canViewMargin: current.canViewMargin && next.canViewMargin,
  };
}

export function samePerformanceReportCapabilities(
  left: PerformanceReportCapabilities,
  right: PerformanceReportCapabilities,
): boolean {
  return left.canViewAll === right.canViewAll
    && left.canViewProfit === right.canViewProfit
    && left.canViewMargin === right.canViewMargin;
}

export function performanceReportCapabilitySignature(
  capabilities: PerformanceReportCapabilities,
): string {
  return [
    capabilities.canViewAll ? "1" : "0",
    capabilities.canViewProfit ? "1" : "0",
    capabilities.canViewMargin ? "1" : "0",
  ].join("");
}

/** Stable signature for auth-scoped query keys (order-independent permissions). */
export function performanceReportPermissionSignature(
  permissions: readonly string[] | undefined,
): string {
  return permissions ? [...permissions].sort().join("\u001f") : "";
}

const exactParam = (value: string | undefined): string | undefined => {
  const trimmed = value?.trim();
  return trimmed ? trimmed : undefined;
};

/**
 * Builds a single-valued query string. Empty optional filters are omitted and
 * duplicate keys are impossible, matching the backend's strict query contract.
 */
export function buildPerformanceReportSearch(query: PerformanceReportQuery): string {
  const search = new URLSearchParams();
  search.set(PERFORMANCE_REPORT_QUERY_KEYS.period, query.period);
  search.set(PERFORMANCE_REPORT_QUERY_KEYS.startDateLa, query.startDateLa);
  search.set(PERFORMANCE_REPORT_QUERY_KEYS.endDateLa, query.endDateLa);

  const storeId = exactParam(query.storeId);
  if (storeId) search.set(PERFORMANCE_REPORT_QUERY_KEYS.storeId, storeId);

  const ownerRef = exactParam(query.ownerRef);
  if (ownerRef) search.set(PERFORMANCE_REPORT_QUERY_KEYS.ownerRef, ownerRef);

  return search.toString();
}

export async function fetchPerformanceReport(
  query: PerformanceReportQuery,
  options: { signal?: AbortSignal } = {},
): Promise<PerformanceReportData> {
  const search = buildPerformanceReportSearch(query);
  const envelope = await backendRequest<PerformanceReportData, null>(
    `${PERFORMANCE_REPORT_API_PATH}?${search}`,
    options.signal ? { signal: options.signal } : undefined,
  );
  return envelope.data;
}

export type PerformanceReportErrorKind =
  | "authentication"
  | "permission"
  | "scope"
  | "validation"
  | "server"
  | "network"
  | "unknown";

export interface PerformanceReportErrorInfo {
  kind: PerformanceReportErrorKind;
  title: string;
  description: string;
  canRetry: boolean;
  canClearOwnerFilter: boolean;
}

/**
 * Maps backend envelope errors to user-facing copy without exposing internals.
 * 401/403 responses need distinct treatment: missing page permission is fixed
 * by an administrator, while DATA_SCOPE_DENIED may be caused by a stale owner
 * filter that the user can clear.
 */
export function performanceReportErrorInfo(
  error: unknown,
  options: { hasOwnerFilter?: boolean } = {},
): PerformanceReportErrorInfo {
  if (!(error instanceof BackendRequestError)) {
    return {
      kind: "unknown",
      title: "运营业绩数据加载失败",
      description: "请求未能完成，请稍后重试。",
      canRetry: true,
      canClearOwnerFilter: false,
    };
  }

  if (error.status === 401) {
    return {
      kind: "authentication",
      title: "登录状态已失效",
      description: "请重新登录后再查看运营业绩报表。",
      canRetry: false,
      canClearOwnerFilter: false,
    };
  }

  if (error.status === 403 && error.code === "DATA_SCOPE_DENIED") {
    if (options.hasOwnerFilter) {
      return {
        kind: "scope",
        title: "数据范围不足",
        description: "所选负责人不在当前账号可查看的数据范围内，或本人数据映射不可用。可清除负责人筛选后重试，或联系管理员核对数据权限。",
        canRetry: true,
        canClearOwnerFilter: true,
      };
    }
    return {
      kind: "scope",
      title: "数据范围不足",
      description: "当前账号的数据范围不足，或本人数据映射不可用，无法查看所选运营业绩数据。请联系管理员核对账号、店铺及负责人映射。",
      canRetry: true,
      canClearOwnerFilter: false,
    };
  }

  if (error.status === 403) {
    return {
      kind: "permission",
      title: "无权限查看运营业绩报表",
      description: "当前账号缺少运营业绩报表页面权限或订单利润查看权限，请联系管理员授权。",
      canRetry: false,
      canClearOwnerFilter: false,
    };
  }

  if (error.status === 422) {
    return {
      kind: "validation",
      title: "筛选条件无效",
      description: "日期或筛选参数不符合接口要求：日报须为单日，周报须为完整周六至周五，月报须为完整自然月。请重新选择。",
      canRetry: false,
      canClearOwnerFilter: false,
    };
  }

  if (error.status >= 500 || error.kind === "gateway" || error.kind === "server") {
    return {
      kind: "server",
      title: "运营业绩服务暂时不可用",
      description: "运营业绩报表加载失败，请稍后重试。",
      canRetry: true,
      canClearOwnerFilter: false,
    };
  }

  if (error.kind === "network" || error.kind === "timeout") {
    return {
      kind: "network",
      title: "网络连接失败",
      description: "无法连接运营业绩报表接口，请检查网络后重试。",
      canRetry: true,
      canClearOwnerFilter: false,
    };
  }

  return {
    kind: "unknown",
    title: "运营业绩数据加载失败",
    description: "请求未能完成，请稍后重试。",
    canRetry: true,
    canClearOwnerFilter: false,
  };
}
