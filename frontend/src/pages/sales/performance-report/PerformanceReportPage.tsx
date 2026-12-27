/**
 * 销售 → 运营业绩报表（只读，ALERT-03B）。
 *
 * Contract: GET /api/sales/performance-report (ALERT-03A).
 * - Day / week / month reports on America/Los_Angeles business dates.
 * - Backend enforces page permissions, data scope, self-only mapping and
 *   field-level profit permissions; this page only hides unusable controls and
 *   explains 401/403 responses.
 * - Amounts and percentages stay as backend Decimal strings and are formatted
 *   to exactly two decimals without Number conversion for display values.
 *
 * Cache / authorization isolation (QA P1):
 * - Query keys include viewer identity, client permission signature, observed
 *   server capabilities, an auth epoch and a manual refresh nonce, and every
 *   old auth scope is removed when the scope changes.
 * - A response that narrows capabilities (view-all / gross profit / margin) or
 *   a 401/403 response clears cached sibling queries; a 200 downgrade triggers
 *   re-authorization before any data is rendered under the narrowed scope.
 * - Every query uses staleTime 0 and renders a loading state while fetching or
 *   revalidating, so cached old values are never painted during a transition.
 */
import { Alert, Button, Card, Result, Skeleton, Space, Tag, Typography } from "antd";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { BackendRequestError } from "@/api/backendApi";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import type { AuthUser } from "@/pages/auth/authTypes";
import EmptyState from "@/shared/states/EmptyState";
import {
  PERFORMANCE_REPORT_QUERY_ROOT,
  fetchPerformanceReport,
  intersectPerformanceReportCapabilities,
  performanceReportCapabilities,
  performanceReportCapabilitySignature,
  performanceReportErrorInfo,
  performanceReportPermissionSignature,
  performanceReportResponseCapabilities,
  samePerformanceReportCapabilities,
  type PerformanceReportCapabilities,
  type PerformanceReportErrorInfo,
} from "@/pages/sales/performance-report/performanceReportApi";
import {
  normalizeWarningList,
  preferredCurrency,
} from "@/pages/sales/performance-report/performanceReportFormat";
import type {
  PerformanceReportPeriod,
  PerformanceReportQuery,
} from "@/pages/sales/performance-report/performanceReportTypes";
import {
  defaultAnchorDate,
  performanceRangeForAnchor,
} from "@/pages/sales/performance-report/performanceReportPeriod";
import PerformanceReportDataQuality from "@/pages/sales/performance-report/components/PerformanceReportDataQuality";
import PerformanceReportRankingTable from "@/pages/sales/performance-report/components/PerformanceReportRankingTable";
import PerformanceReportSummaryCards from "@/pages/sales/performance-report/components/PerformanceReportSummaryCards";
import PerformanceReportToolbar from "@/pages/sales/performance-report/components/PerformanceReportToolbar";
import PerformanceReportTrendChart from "@/pages/sales/performance-report/components/PerformanceReportTrendChart";
import "@/pages/sales/performance-report/PerformanceReportPage.css";

const STALE_SCOPE_ERROR = () => (
  new BackendRequestError(0, "STALE_AUTH_SCOPE", undefined, "cancelled")
);
const REQUEST_CANCELLED_ERROR = () => (
  new BackendRequestError(0, "REQUEST_CANCELLED", undefined, "cancelled")
);
const CAPABILITY_CONFLICT_ERROR = () => (
  new BackendRequestError(0, "CAPABILITY_SCOPE_CONFLICT", undefined, "cancelled")
);
/** One bounded auth + report recheck after an authority mismatch. */
const MAX_CAPABILITY_RECONCILE_ROUNDS = 1;
const AUTH_REVALIDATE_TITLE = "重新验证登录与权限失败";
const CONFLICT_REVALIDATE_TITLE = "权限范围与报表数据不一致";

interface PerformanceReportPageProps {
  page: NavigationPage;
  permissions?: readonly string[];
  /** Identity boundary used in cache keys; routes passes id+username. */
  viewerKey?: string;
}

interface PerformanceReportContentProps {
  page: NavigationPage;
  permissions?: readonly string[];
  viewerKey: string;
}

const removeOtherReportQueries = (
  queryClient: QueryClient,
  keepKey: readonly unknown[],
) => {
  const keep = JSON.stringify(keepKey);
  queryClient.removeQueries({
    queryKey: PERFORMANCE_REPORT_QUERY_ROOT,
    predicate: (cached) => JSON.stringify(cached.queryKey) !== keep,
  });
};

/** Clear cached data for a denied request while keeping its error observable. */
const invalidateCurrentReportData = (
  queryClient: QueryClient,
  queryKey: readonly unknown[],
) => {
  removeOtherReportQueries(queryClient, queryKey);
  const cached = queryClient.getQueryCache().find({
    queryKey: queryKey as readonly unknown[],
    exact: true,
  });
  cached?.setState({ data: undefined, dataUpdatedAt: 0 });
};

function PerformanceReportContent({
  page,
  permissions,
  viewerKey,
}: PerformanceReportContentProps) {
  const queryClient = useQueryClient();
  const [period, setPeriod] = useState<PerformanceReportPeriod>("day");
  const [anchorDate, setAnchorDate] = useState(() => defaultAnchorDate("day"));
  const [storeId, setStoreId] = useState<string | undefined>();
  const [ownerRef, setOwnerRef] = useState<string | undefined>();
  const [refreshNonce, setRefreshNonce] = useState(0);
  const [freshPermissions, setFreshPermissions] = useState<readonly string[] | null>(null);
  const [authEpoch, setAuthEpoch] = useState(0);
  const [authRevalidateError, setAuthRevalidateError] = useState<string | null>(null);
  const [authRevalidateTitle, setAuthRevalidateTitle] = useState(AUTH_REVALIDATE_TITLE);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [reauthing, setReauthing] = useState(false);

  const propCapabilities = useMemo(
    () => performanceReportCapabilities(permissions),
    [permissions],
  );
  const [observedCapabilities, setObservedCapabilities] = useState<PerformanceReportCapabilities>(
    propCapabilities,
  );
  const observedCapabilitiesRef = useRef<PerformanceReportCapabilities>(propCapabilities);
  const authEpochRef = useRef(0);
  const freshPermissionsRef = useRef<readonly string[] | null>(null);
  const reauthingRef = useRef(false);
  const conditionsVersionRef = useRef(0);
  const authBlockedRef = useRef(false);
  const authHoldRef = useRef<Promise<void> | null>(null);
  const authHoldResolveRef = useRef<(() => void) | null>(null);
  const authHoldCountRef = useRef(0);
  const verifiedAuthEpochRef = useRef(-1);
  const verifiedAuthConditionsRef = useRef(-1);

  /**
   * Pause every new report request while an authorization revalidation is in
   * flight. The current query keeps running, but any newer query (rapid period
   * switch/reset) waits here and only proceeds under the latest epoch,
   * conditions version and permissions.
   */
  const beginAuthHold = () => {
    authHoldCountRef.current += 1;
    if (!authHoldRef.current) {
      authHoldRef.current = new Promise<void>((resolve) => {
        authHoldResolveRef.current = resolve;
      });
    }
  };

  const endAuthHold = () => {
    authHoldCountRef.current = Math.max(0, authHoldCountRef.current - 1);
    if (authHoldCountRef.current === 0) {
      const resolve = authHoldResolveRef.current;
      authHoldRef.current = null;
      authHoldResolveRef.current = null;
      resolve?.();
    }
  };

  const waitForAuthHold = async (signal: AbortSignal) => {
    const hold = authHoldRef.current;
    if (!hold) return;
    await new Promise<void>((resolve, reject) => {
      if (signal.aborted) {
        reject(REQUEST_CANCELLED_ERROR());
        return;
      }
      const onAbort = () => reject(REQUEST_CANCELLED_ERROR());
      signal.addEventListener("abort", onAbort, { once: true });
      void hold.then(() => {
        signal.removeEventListener("abort", onAbort);
        resolve();
      });
    });
  };

  const bumpConditionsVersion = () => {
    conditionsVersionRef.current += 1;
  };

  const blockAuth = () => {
    authBlockedRef.current = true;
  };

  const unblockAuth = () => {
    authBlockedRef.current = false;
  };

  const markAuthRevalidateFailure = (title: string, message: string) => {
    blockAuth();
    setAuthRevalidateTitle(title);
    setAuthRevalidateError(message);
  };

  const clearAuthRevalidateFailure = () => {
    unblockAuth();
    setAuthRevalidateTitle(AUTH_REVALIDATE_TITLE);
    setAuthRevalidateError(null);
  };

  const clientCapabilities = useMemo(
    // Re-authorized `/api/auth/me` permissions supersede the stale login
    // snapshot; a server-side grant must update labels, controls and fields
    // together with the newly authorized response.
    () => performanceReportCapabilities(freshPermissions ?? permissions),
    [freshPermissions, permissions],
  );
  const effectiveCapabilities = useMemo(
    () => intersectPerformanceReportCapabilities(clientCapabilities, observedCapabilities),
    [clientCapabilities, observedCapabilities],
  );
  const effectiveCanViewAll = effectiveCapabilities.canViewAll;

  const range = useMemo(
    () => performanceRangeForAnchor(period, anchorDate),
    [anchorDate, period],
  );
  const queryOwnerRef = effectiveCanViewAll ? ownerRef : undefined;

  const query = useMemo<PerformanceReportQuery>(() => ({
    period,
    startDateLa: range.startDate,
    endDateLa: range.endDate,
    storeId,
    // Backend rejects owner_ref without view-all permission; only send when the
    // current effective authorization still holds view-all.
    ownerRef: queryOwnerRef,
  }), [period, queryOwnerRef, range.endDate, range.startDate, storeId]);

  const scopeKey = [
    viewerKey,
    performanceReportPermissionSignature(permissions),
    freshPermissions ? performanceReportPermissionSignature(freshPermissions) : "none",
    performanceReportCapabilitySignature(observedCapabilities),
    String(authEpoch),
    String(refreshNonce),
  ].join("\u001f");
  const queryKey = useMemo(
    () => [...PERFORMANCE_REPORT_QUERY_ROOT, scopeKey, query] as const,
    [query, scopeKey],
  );

  // Whenever auth scope changes (user, permissions, observed capabilities,
  // reauth epoch or manual refresh), drop every cached slice from old scopes.
  useEffect(() => {
    queryClient.removeQueries({
      queryKey: PERFORMANCE_REPORT_QUERY_ROOT,
      predicate: (cached) => cached.queryKey[2] !== scopeKey,
    });
  }, [queryClient, scopeKey]);

  const report = useQuery({
    queryKey,
    queryFn: async ({ signal, queryKey: currentQueryKey }) => {
      const requestEpoch = authEpochRef.current;
      const requestConditionsVersion = conditionsVersionRef.current;
      // A 401/403 starts an authorization hold: newer queries may be created
      // by rapid period/reset actions but must not hit the report endpoint
      // with stale filters or permissions until revalidation completes.
      await waitForAuthHold(signal);
      if (
        signal.aborted
        || authBlockedRef.current
        || requestEpoch !== authEpochRef.current
        || requestConditionsVersion !== conditionsVersionRef.current
      ) {
        throw STALE_SCOPE_ERROR();
      }
      let data;
      try {
        data = await fetchPerformanceReport(query, { signal });
      } catch (error) {
        if (
          error instanceof BackendRequestError
          && (error.status === 401 || error.status === 403)
        ) {
          // Old cached periods must not survive a denied request. Hold every
          // newer report query until /auth/me completes, then apply the fresh
          // permissions/filter state before releasing the hold.
          invalidateCurrentReportData(queryClient, currentQueryKey);
          if (
            error.status === 403
            && requestEpoch === verifiedAuthEpochRef.current
            && requestConditionsVersion === verifiedAuthConditionsRef.current
          ) {
            // This query was issued after a successful auth verification at
            // the same epoch and filter conditions; do not flash loading or
            // duplicate auth calls on an already-authorized 403.
            throw error;
          }
          beginAuthHold();
          reauthingRef.current = true;
          setReauthing(true);
          let refreshedUser: AuthUser | undefined;
          let authRequestFailed = false;
          try {
            refreshedUser = await fetchCurrentUser();
          } catch {
            authRequestFailed = true;
          }
          try {
            if (error.status === 401) {
              blockAuth();
              setSessionExpired(true);
              throw error;
            }
            if (authRequestFailed) {
              markAuthRevalidateFailure(
                AUTH_REVALIDATE_TITLE,
                "重新验证登录状态失败，请稍后重试。",
              );
              throw error;
            }
            if (!refreshedUser) {
              blockAuth();
              setSessionExpired(true);
              throw error;
            }
            if (requestEpoch === authEpochRef.current) {
              const freshCapabilities = performanceReportCapabilities(refreshedUser.permissions);
              const previousClientCapabilities = performanceReportCapabilities(
                freshPermissionsRef.current ?? permissions,
              );
              const clientCapabilitiesChanged = !samePerformanceReportCapabilities(
                previousClientCapabilities,
                freshCapabilities,
              );
              const observedCapabilitiesChanged = !samePerformanceReportCapabilities(
                observedCapabilitiesRef.current,
                freshCapabilities,
              );
              const invalidOwnerFilter = Boolean(query.ownerRef) && !freshCapabilities.canViewAll;
              if (
                clientCapabilitiesChanged
                || observedCapabilitiesChanged
                || invalidOwnerFilter
              ) {
                const nextEpoch = authEpochRef.current + 1;
                authEpochRef.current = nextEpoch;
                freshPermissionsRef.current = refreshedUser.permissions;
                setFreshPermissions(refreshedUser.permissions);
                observedCapabilitiesRef.current = freshCapabilities;
                setObservedCapabilities(freshCapabilities);
                setAuthEpoch(nextEpoch);
                clearAuthRevalidateFailure();
                bumpConditionsVersion();
                if (invalidOwnerFilter || !freshCapabilities.canViewAll) {
                  setOwnerRef(undefined);
                }
                verifiedAuthEpochRef.current = nextEpoch;
                verifiedAuthConditionsRef.current = conditionsVersionRef.current;
              }
            }
          } finally {
            reauthingRef.current = false;
            setReauthing(false);
            endAuthHold();
          }
        }
        throw error;
      }

      // A newer request/filter change already superseded this response.
      if (
        signal.aborted
        || requestEpoch !== authEpochRef.current
        || requestConditionsVersion !== conditionsVersionRef.current
      ) {
        throw STALE_SCOPE_ERROR();
      }

      let currentData = data;
      let responseCapabilities = performanceReportResponseCapabilities(currentData);
      if (samePerformanceReportCapabilities(
        observedCapabilitiesRef.current,
        responseCapabilities,
      )) {
        return currentData;
      }

      // The report capability snapshot disagrees with the last verified
      // `/auth/me` snapshot. Block all display, hold newer queries and perform
      // a bounded symmetric reconciliation: recheck auth, then recheck report.
      removeOtherReportQueries(queryClient, currentQueryKey);
      beginAuthHold();
      reauthingRef.current = true;
      setReauthing(true);
      let refreshedUser: AuthUser | undefined;
      let freshCapabilities: PerformanceReportCapabilities;
      let authFailed = false;
      let sessionLost = false;
      let consistent = false;
      try {
        const fetchAuthSnapshot = async () => {
          if (requestEpoch !== authEpochRef.current) throw STALE_SCOPE_ERROR();
          let user: AuthUser | undefined;
          let failed = false;
          try {
            user = await fetchCurrentUser();
          } catch {
            failed = true;
          }
          if (requestEpoch !== authEpochRef.current) throw STALE_SCOPE_ERROR();
          return { user, failed };
        };
        const initialAuth = await fetchAuthSnapshot();
        if (initialAuth.failed) {
          authFailed = true;
        } else if (!initialAuth.user) {
          sessionLost = true;
        } else {
          refreshedUser = initialAuth.user;
          freshCapabilities = performanceReportCapabilities(refreshedUser.permissions);
          let round = 0;
          while (
            !samePerformanceReportCapabilities(freshCapabilities, responseCapabilities)
            && round < MAX_CAPABILITY_RECONCILE_ROUNDS
          ) {
            round += 1;
            // First recheck whether the auth snapshot catches up with report.
            const authStep = await fetchAuthSnapshot();
            if (authStep.failed) {
              authFailed = true;
              break;
            }
            if (!authStep.user) {
              sessionLost = true;
              break;
            }
            refreshedUser = authStep.user;
            freshCapabilities = performanceReportCapabilities(refreshedUser.permissions);
            if (samePerformanceReportCapabilities(freshCapabilities, responseCapabilities)) {
              break;
            }
            // Otherwise recheck whether the report catches up with auth.
            currentData = await fetchPerformanceReport(query, { signal });
            if (
              signal.aborted
              || requestEpoch !== authEpochRef.current
              || requestConditionsVersion !== conditionsVersionRef.current
            ) {
              throw STALE_SCOPE_ERROR();
            }
            responseCapabilities = performanceReportResponseCapabilities(currentData);
          }
          consistent = !authFailed
            && !sessionLost
            && samePerformanceReportCapabilities(freshCapabilities, responseCapabilities);
        }

        if (consistent && refreshedUser) {
          if (
            signal.aborted
            || requestEpoch !== authEpochRef.current
            || requestConditionsVersion !== conditionsVersionRef.current
          ) {
            throw STALE_SCOPE_ERROR();
          }
          const nextEpoch = authEpochRef.current + 1;
          authEpochRef.current = nextEpoch;
          freshPermissionsRef.current = refreshedUser.permissions;
          setFreshPermissions(refreshedUser.permissions);
          observedCapabilitiesRef.current = responseCapabilities;
          setObservedCapabilities(responseCapabilities);
          setAuthEpoch(nextEpoch);
          clearAuthRevalidateFailure();
          const nextClientCapabilities = performanceReportCapabilities(refreshedUser.permissions);
          if (
            !intersectPerformanceReportCapabilities(
              nextClientCapabilities,
              responseCapabilities,
            ).canViewAll
          ) {
            bumpConditionsVersion();
            setOwnerRef(undefined);
          }
          verifiedAuthEpochRef.current = nextEpoch;
          verifiedAuthConditionsRef.current = conditionsVersionRef.current;
          return currentData;
        }

        const fallbackObserved = intersectPerformanceReportCapabilities(
          observedCapabilitiesRef.current,
          responseCapabilities,
        );
        const nextEpoch = authEpochRef.current + 1;
        authEpochRef.current = nextEpoch;
        observedCapabilitiesRef.current = fallbackObserved;
        setObservedCapabilities(fallbackObserved);
        setAuthEpoch(nextEpoch);
        if (sessionLost) {
          blockAuth();
          setSessionExpired(true);
          if (!fallbackObserved.canViewAll) {
            bumpConditionsVersion();
            setOwnerRef(undefined);
          }
          throw new BackendRequestError(401, "UNAUTHORIZED");
        }
        if (authFailed) {
          markAuthRevalidateFailure(
            AUTH_REVALIDATE_TITLE,
            "权限已变化，但重新验证登录状态失败，请稍后重试。",
          );
          if (!fallbackObserved.canViewAll) {
            bumpConditionsVersion();
            setOwnerRef(undefined);
          }
          throw STALE_SCOPE_ERROR();
        }

        // Both snapshots still disagree after the bounded rechecks: never
        // render either side; keep the error-only state until a fresh
        // revalidation confirms matching scopes.
        if (refreshedUser) {
          freshPermissionsRef.current = refreshedUser.permissions;
          setFreshPermissions(refreshedUser.permissions);
        }
        markAuthRevalidateFailure(
          CONFLICT_REVALIDATE_TITLE,
          "当前账号权限范围与报表返回的数据范围不一致，已阻止展示；请重试以重新验证身份。",
        );
        if (!fallbackObserved.canViewAll) {
          bumpConditionsVersion();
          setOwnerRef(undefined);
        }
        throw CAPABILITY_CONFLICT_ERROR();
      } finally {
        reauthingRef.current = false;
        setReauthing(false);
        endAuthHold();
      }
    },
    retry: false,
    // Sensitive permission-scoped data is never served from a stale cache; any
    // navigation refetches and shows the loading state until fresh data lands.
    staleTime: 0,
    gcTime: 5 * 60_000,
    enabled: !sessionExpired && !authRevalidateError,
  });

  const settled = !report.isPending
    && !report.isFetching
    && !report.isError
    && !sessionExpired
    && !authRevalidateError
    && !reauthing;
  const data = settled ? report.data : undefined;

  const currencies = useMemo(() => data?.currencies ?? [], [data]);
  const currency = useMemo(() => preferredCurrency(currencies), [currencies]);
  const rangeErrorInfo = report.isError
    ? performanceReportErrorInfo(report.error, { hasOwnerFilter: Boolean(queryOwnerRef) })
    : null;
  const sessionErrorInfo = performanceReportErrorInfo(
    new BackendRequestError(401, "UNAUTHORIZED"),
  );

  const handlePeriodChange = (next: PerformanceReportPeriod) => {
    bumpConditionsVersion();
    setPeriod(next);
    setAnchorDate(defaultAnchorDate(next));
    retryAuthorizationAfterBlockedAction();
  };

  /**
   * Re-validates the session before leaving the auth-error state. A retry
   * while `/api/auth/me` is still failing must not issue a report request or
   * paint cached data; only a successful re-auth applies fresh permissions and
   * unlocks a fresh authorization-scoped report read.
   */
  const retryAuthorization = async () => {
    if (reauthingRef.current) return;
    reauthingRef.current = true;
    setReauthing(true);
    try {
      const refreshedUser = await fetchCurrentUser();
      if (!refreshedUser) {
        blockAuth();
        setAuthRevalidateTitle(AUTH_REVALIDATE_TITLE);
        setAuthRevalidateError(null);
        setSessionExpired(true);
        return;
      }
      const refreshedCapabilities = performanceReportCapabilities(refreshedUser.permissions);
      freshPermissionsRef.current = refreshedUser.permissions;
      setFreshPermissions(refreshedUser.permissions);
      observedCapabilitiesRef.current = refreshedCapabilities;
      setObservedCapabilities(refreshedCapabilities);
      setSessionExpired(false);
      clearAuthRevalidateFailure();
      if (!refreshedCapabilities.canViewAll) {
        bumpConditionsVersion();
        setOwnerRef(undefined);
      }
      const nextEpoch = authEpochRef.current + 1;
      authEpochRef.current = nextEpoch;
      setAuthEpoch(nextEpoch);
      verifiedAuthEpochRef.current = nextEpoch;
      verifiedAuthConditionsRef.current = conditionsVersionRef.current;
      setRefreshNonce((current) => current + 1);
    } catch {
      blockAuth();
      setAuthRevalidateTitle(AUTH_REVALIDATE_TITLE);
      setAuthRevalidateError((current) => (
        current ?? "重新验证登录状态失败，请稍后重试。"
      ));
    } finally {
      reauthingRef.current = false;
      setReauthing(false);
    }
  };

  const retryAuthorizationAfterBlockedAction = () => {
    if (authRevalidateError) void retryAuthorization();
  };

  const handleAnchorDateChange = (nextAnchorDate: string) => {
    bumpConditionsVersion();
    setAnchorDate(nextAnchorDate);
    retryAuthorizationAfterBlockedAction();
  };

  const handleStoreChange = (nextStoreId?: string) => {
    bumpConditionsVersion();
    setStoreId(nextStoreId);
    retryAuthorizationAfterBlockedAction();
  };

  const handleOwnerChange = (nextOwnerRef?: string) => {
    bumpConditionsVersion();
    setOwnerRef(nextOwnerRef);
    retryAuthorizationAfterBlockedAction();
  };

  const resetFilters = () => {
    bumpConditionsVersion();
    setPeriod("day");
    setAnchorDate(defaultAnchorDate("day"));
    setStoreId(undefined);
    setOwnerRef(undefined);
    // Reset must also force a fresh authorization-scoped read even when the
    // filter state already equals the default state.
    setRefreshNonce((current) => current + 1);
    retryAuthorizationAfterBlockedAction();
  };

  const renderErrorResult = (errorInfo: PerformanceReportErrorInfo) => (
    <Card size="small" className="performance-report__state-card">
      <Result
        status={
          errorInfo.kind === "authentication" || errorInfo.kind === "validation"
            ? "warning"
            : errorInfo.kind === "permission" || errorInfo.kind === "scope"
              ? "403"
              : "error"
        }
        title={errorInfo.title}
        subTitle={errorInfo.description}
        extra={(
          <Space wrap>
            {errorInfo.canClearOwnerFilter && queryOwnerRef && (
              <Button
                type="primary"
                onClick={() => {
                  bumpConditionsVersion();
                  setOwnerRef(undefined);
                }}
              >
                清除负责人筛选并重试
              </Button>
            )}
            {errorInfo.canRetry && (
              <Button
                type={errorInfo.canClearOwnerFilter && queryOwnerRef ? "default" : "primary"}
                loading={report.isFetching}
                onClick={() => void report.refetch()}
              >
                重试
              </Button>
            )}
          </Space>
        )}
      />
    </Card>
  );

  const renderContent = () => {
    if (sessionExpired) {
      return renderErrorResult(sessionErrorInfo);
    }

    // Re-auth and report reads share the same loading boundary: never render
    // stale values (or the previous auth error) while revalidating.
    if (reauthing) {
      return (
        <Card size="small" className="performance-report__state-card" aria-busy="true">
          <Skeleton active paragraph={{ rows: 6 }} />
        </Card>
      );
    }

    if (authRevalidateError) {
      return (
        <Card size="small" className="performance-report__state-card">
          <Result
            status="error"
            title={authRevalidateTitle}
            subTitle={authRevalidateError}
            extra={(
              <Button type="primary" onClick={() => void retryAuthorization()}>
                重试
              </Button>
            )}
          />
        </Card>
      );
    }

    // Also blocks painting cached values while a manual reset/refetch or a
    // denied query revalidates auth.
    if (report.isPending || report.isFetching) {
      return (
        <Card size="small" className="performance-report__state-card" aria-busy="true">
          <Skeleton active paragraph={{ rows: 6 }} />
        </Card>
      );
    }

    if (report.isError && rangeErrorInfo) {
      return renderErrorResult(rangeErrorInfo);
    }

    if (!data) return null;

    const canViewAll = effectiveCapabilities.canViewAll && data.can_view_all;
    const canViewProfit = effectiveCapabilities.canViewProfit && data.can_view_profit;
    const canViewMargin = effectiveCapabilities.canViewMargin && data.can_view_margin;
    const storeOptions = data.options?.stores ?? [];
    const reportWarnings = normalizeWarningList(data.warnings);

    return (
      <>
        {reportWarnings.length > 0 && (
          <Alert
            type="warning"
            showIcon
            message="币种异常提示"
            description={(
              <ul className="performance-report__warning-list">
                {reportWarnings.map((warning, index) => (
                  <li key={`report-${index}-${warning}`}>{warning}</li>
                ))}
              </ul>
            )}
          />
        )}
        {data.currencies.length === 0 && (
          <Card size="small" className="performance-report__state-card">
            <EmptyState
              title="当前筛选下暂无运营业绩数据"
              description="无匹配行时接口返回空数组，不表示金额为 0；请调整周期、日期、店铺或负责人筛选。"
              actions={[{ key: "reset", label: "重置筛选", type: "primary", onClick: resetFilters }]}
            />
          </Card>
        )}
        {data.currencies.length > 0 && (
          <>
            {!canViewAll && (
              <Alert
                type="info"
                showIcon
                message="本人数据视图"
                description="仅展示当前账号有权限的本人运营业绩；不提供负责人筛选与负责人排名。如需查看全部负责人业绩，请联系管理员授予「查看全部运营业绩」权限。"
              />
            )}
            {currency && currency.current == null && (
              <Alert
                type="info"
                showIcon
                message="当期无数据"
                description="当前币种在所选当期没有匹配行；指标、趋势与排名不展示当期值，空集不表示金额为 0。可查看上期值或调整筛选。"
              />
            )}
            <PerformanceReportSummaryCards
              currency={currency}
              canViewProfit={canViewProfit}
              canViewMargin={canViewMargin}
            />
            <PerformanceReportTrendChart
              points={currency?.trend ?? []}
              currencyCode={currency?.currency_code ?? null}
              canViewProfit={canViewProfit}
              canViewMargin={canViewMargin}
            />
            <div className="performance-report__rankings">
              <PerformanceReportRankingTable
                title="店铺业绩"
                ariaLabel="店铺业绩及排名"
                dimension="store"
                rows={currency?.stores ?? []}
                storeOptions={storeOptions}
                currencyCode={currency?.currency_code ?? null}
                canViewProfit={canViewProfit}
                canViewMargin={canViewMargin}
                emptyDescription="当前币种当期暂无店铺业绩数据"
              />
              {canViewAll && (
                <PerformanceReportRankingTable
                  title="负责人业绩及排名"
                  ariaLabel="负责人业绩及排名"
                  dimension="owner"
                  rows={currency?.owners ?? []}
                  storeOptions={storeOptions}
                  currencyCode={currency?.currency_code ?? null}
                  canViewProfit={canViewProfit}
                  canViewMargin={canViewMargin}
                  emptyDescription="当前币种当期暂无负责人业绩数据"
                />
              )}
            </div>
            {!canViewAll && (
              <Typography.Paragraph type="secondary" className="performance-report__self-note">
                本人视图不展示负责人排名与他人数据；如需查看全部负责人业绩，请联系管理员授予「查看全部运营业绩」权限。
              </Typography.Paragraph>
            )}
            <PerformanceReportDataQuality
              currency={currency}
              canViewProfit={canViewProfit}
              canViewMargin={canViewMargin}
            />
          </>
        )}
      </>
    );
  };

  const visibleData = data;
  const visibleCanViewAll = Boolean(
    visibleData && effectiveCapabilities.canViewAll && visibleData.can_view_all,
  );
  const toolbarCanViewAll = effectiveCanViewAll
    && !sessionExpired
    && !authRevalidateError
    && !reauthing;
  const storeOptions = visibleData?.options?.stores ?? [];
  const ownerOptions = visibleData?.options?.owners ?? [];

  return (
    <PageShell page={page}>
      <div className="performance-report">
        <section className="performance-report__page-header" aria-label="运营业绩报表页面说明">
          <div>
            <Typography.Title level={3}>运营业绩报表</Typography.Title>
            <Typography.Paragraph type="secondary">
              按 America/Los_Angeles 业务日查看运营日报、周报、月报，展示销售额、订单利润、利润率与广告费，并提供上期环比、趋势及店铺/负责人业绩。
            </Typography.Paragraph>
          </div>
          {visibleData && (
            <Space wrap className="performance-report__header-tags">
              <Tag color="blue">当期 {visibleData.start_date_la} ~ {visibleData.end_date_la}</Tag>
              <Tag>上期 {visibleData.previous_start_date_la} ~ {visibleData.previous_end_date_la}</Tag>
              <Tag color={visibleCanViewAll ? "geekblue" : "default"}>
                {visibleCanViewAll ? "全部业绩视图" : "本人数据视图"}
              </Tag>
            </Space>
          )}
        </section>

        <Card size="small" className="performance-report__toolbar-card">
          <PerformanceReportToolbar
            period={period}
            anchorDate={anchorDate}
            range={range}
            storeId={storeId}
            ownerRef={toolbarCanViewAll ? ownerRef : undefined}
            canViewAll={toolbarCanViewAll}
            storeOptions={storeOptions}
            ownerOptions={ownerOptions}
            onPeriodChange={handlePeriodChange}
            onAnchorDateChange={handleAnchorDateChange}
            onStoreChange={handleStoreChange}
            onOwnerChange={handleOwnerChange}
            onReset={resetFilters}
          />
        </Card>

        {renderContent()}
      </div>
    </PageShell>
  );
}

/**
 * Wrapper forces a fresh page state whenever the viewer identity or the
 * browser permission snapshot changes; query keys additionally carry the
 * identity/permission signature for cache isolation.
 */
function PerformanceReportPage({
  page,
  permissions,
  viewerKey = "current",
}: PerformanceReportPageProps) {
  const scope = `${viewerKey}\u001f${performanceReportPermissionSignature(permissions)}`;
  return (
    <PerformanceReportContent
      key={scope}
      page={page}
      permissions={permissions}
      viewerKey={viewerKey}
    />
  );
}

export default PerformanceReportPage;
