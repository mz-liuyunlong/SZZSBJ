import { reportEvents, reportSummary, syncProgress } from "./wfsReportDetails";
import { WfsBatch, WfsProgress } from "./WfsReportProgress";
import { wfsOrderReviewCode } from "@/pages/data-center/wfsOrderReview";
import {
  Alert,
  Button,
  DatePicker,
  Descriptions,
  Empty,
  Modal,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
  type TableColumnsType,
} from "antd";
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getAdsExecution, listIntegrationSyncRunLogPage, listRefundMartPendingDays } from "@/pages/data-center/integrationSyncTaskApi";
import dayjs, { type Dayjs } from "dayjs";
import {
  useIntegrationSyncRunRawRequestRefsQuery,
  useIntegrationSyncRunWorkItemsQuery,
} from "@/pages/data-center/integrationSyncTaskQueries";
import type {
  SyncTaskLog,
  SyncTaskRawRequestRef,
  SyncTaskRow,
  SyncTaskStatus,
  SyncTaskTriggerType,
  SyncTaskWorkItem,
} from "@/pages/data-center/syncTaskTypes";
import { formatSyncTaskDateTime } from "@/pages/data-center/syncTaskDisplayFormatters";

export function AdsExecutionPanel({ data, log }: { data: NonNullable<SyncTaskLog["adsExecution"]>; log: SyncTaskLog }) {
  return (
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      <Alert type={log.status === "成功" ? "success" : log.status === "运行中" ? "info" : "warning"}
        message={`${data.store} · ${data.progress}`}
        description={`开始 ${latestRunTime(log)} · 最近记录 ${formatSyncTaskDateTime(data.received_at)} · 耗时 ${formatDurationToReadable(log.duration ?? null)}`} />
      {data.captured_at && <Typography.Text>采集完成 {formatSyncTaskDateTime(data.captured_at)}</Typography.Text>}
      {data.inserted != null && <Typography.Text>
        新增 {data.inserted} 张 · 更新 {data.updated} 张 · 未变化 {data.unchanged} 张 · 明细 {data.lines} 行
      </Typography.Text>}
      <Table size="small" pagination={false} scroll={{ y: 360 }} dataSource={data.steps ?? []}
        rowKey="at" locale={{ emptyText: "暂无专机步骤记录" }}
        columns={[
          { title: "接收时间", dataIndex: "at", render: formatSyncTaskDateTime },
          { title: "采集步骤", dataIndex: "action" },
          { title: "累计秒数", dataIndex: "elapsed_ms", render: (ms: number) => ms ? (ms / 1000).toFixed(2) : "—" },
          { title: "数量", dataIndex: "count", render: (n: number) => n || "—" },
          { title: "HTTP", dataIndex: "http", render: (n: number) => n || "—" },
        ]} />
    </Space>
  );
}

interface SyncTaskLogDrawerProps {
  open: boolean;
  task?: SyncTaskRow;
  logs: SyncTaskLog[];
  todayTotals?: { success: number; failed: number; runs: number };
  onClose: () => void;
}

const statusColors: Record<SyncTaskStatus, string> = {
  进行中: "processing",
  已完成: "success",
  需关注: "warning",
  已调度: "blue",
  成功: "success",
  失败: "error",
  运行中: "processing",
  部分成功: "warning",
  超时: "orange",
  已停用: "default",
  未执行: "default",
};

const overviewAlertTypes: Partial<Record<SyncTaskStatus, "success" | "info" | "warning">> = {
  成功: "success",
  运行中: "info",
  部分成功: "warning",
};

const workStatusLabels: Record<string, SyncTaskStatus> = {
  succeeded: "成功",
  failed: "失败",
  running: "运行中",
  queued: "运行中",
  canceled: "已停用",
};

const triggerTypes: SyncTaskTriggerType[] = ["自动", "手动", "重试"];
const logStatuses: SyncTaskStatus[] = [
  "成功",
  "失败",
  "运行中",
  "已停用",
];

function statusTag(value: string) {
  const label = workStatusLabels[value] ?? "失败";
  return <Tag color={statusColors[label]}>{label}</Tag>;
}

function errorText(reason: unknown) {
  if (!reason) return undefined;
  return reason instanceof Error ? reason.message : "BACKEND_REQUEST_FAILED";
}

function shortId(value?: string | null) {
  if (!value) return "-";
  return value.length > 12
    ? `${value.slice(0, 8)}...${value.slice(-4)}`
    : value;
}

function formatDurationToReadable(value?: string | null) {
  if (!value) return "-";

  const msMatch = value.match(/^(\d+)ms$/);
  const secondsMatch = value.match(/^(\d+(?:\.\d+)?)s$/);

  let totalSeconds: number | null = null;

  if (msMatch) {
    const ms = Number(msMatch[1]);
    if (!Number.isFinite(ms)) return value;
    if (ms < 1000) return "<1秒";
    totalSeconds = Math.round(ms / 1000);
  } else if (secondsMatch) {
    totalSeconds = Math.round(Number(secondsMatch[1]));
  }

  if (totalSeconds === null || !Number.isFinite(totalSeconds)) {
    return value;
  }

  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;

  if (minutes <= 0) {
    return `${seconds}秒`;
  }

  return `${minutes}分${String(seconds).padStart(2, "0")}秒`;
}

function failureStage(errorCode?: string | null) {
  if (errorCode === wfsOrderReviewCode) return "结算订单待核对";
  if (!errorCode) return "-";
  if (errorCode.includes("AUTH")) return "授权";
  if (errorCode.includes("LOCK")) return "锁";
  if (errorCode.includes("TRANSPORT") || errorCode.includes("HTTP"))
    return "请求";
  if (
    errorCode.includes("OWNER") ||
    errorCode.includes("PARSE") ||
    errorCode.includes("ANOMALY")
  )
    return "解析";
  if (errorCode.includes("MART") || errorCode.includes("WRITE"))
    return "写入/汇总";
  if (errorCode.includes("SYNC_EXECUTION")) return "执行";
  return "待确认";
}

function diagnosisByCode(errorCode?: string | null) {
  if (errorCode === wfsOrderReviewCode) {
    return {
      title: "核对 WFS 结算订单",
      description: "部分订单的费用归属需要核对。请到任务中心的“异常中心”查看订单号、MSKU 和异常原因。",
      suggestions: [
        "在异常中心找到对应店铺的 WFS 结算订单，打开“核对详情”。",
        "按订单号和 MSKU 核对领星结算明细。来源数据有更新后，再重试相同结算窗口。",
      ],
    };
  }

  if (!errorCode) {
    return {
      title: "暂无错误码",
      description:
        "当前执行没有记录错误码。若任务仍在运行，请等待结束后再查看。",
      suggestions: [
        "等待任务完成",
        "查看 执行批次 是否仍在 running / queued",
        "确认是否存在同组 dataPages 锁",
      ],
    };
  }

  if (errorCode.includes("AUTH")) {
    return {
      title: "授权阶段失败",
      description:
        "请求未产生 执行元信息 时，通常代表失败发生在 token、授权开关或执行前置校验阶段。",
      suggestions: [
        "检查 worker 实际环境变量",
        "执行 token smoke test",
        "对比自动执行和手动/重试执行是否都失败",
        "若手动成功但自动失败，优先排查 schedule 执行路径",
      ],
    };
  }

  if (errorCode.includes("SYNC_EXECUTION")) {
    return {
      title: "同步执行阶段失败",
      description:
        "执行器抛出通用失败，当前安全日志未暴露原始响应，需要结合 执行批次、执行元信息 和事件时间线判断失败位置。",
      suggestions: [
        "查看是否生成 执行批次",
        "查看是否产生 执行元信息",
        "检查是否有 dataPages 锁",
        "若 retry 成功，优先检查自动调度并发和错峰配置",
      ],
    };
  }

  if (errorCode.includes("TRANSPORT") || errorCode.includes("HTTP")) {
    return {
      title: "请求阶段失败",
      description: "通常是网络、接口超时、HTTP 状态异常或服务端返回失败。",
      suggestions: [
        "查看 执行元信息 的 HTTP 和 Provider Code",
        "检查失败批次 attemptCount",
        "短时间后重试",
        "若重复失败，降低 page_size 或拆小批次",
      ],
    };
  }

  if (errorCode.includes("LOCK")) {
    return {
      title: "锁或并发冲突",
      description: "同组任务可能正在运行，当前任务需要等待或被阻止。",
      suggestions: [
        "查看当前锁是否 expired",
        "等待 running 任务结束",
        "不要重复点击重试",
        "将自动任务时间错峰",
      ],
    };
  }

  return {
    title: "待确认失败",
    description: "当前错误码未匹配内置诊断模板。",
    suggestions: [
      "复制诊断信息发给开发",
      "查看 执行批次 和 执行元信息",
      "检查最近一次手动/重试是否成功",
    ],
  };
}

function WfsSyncStatus({ rows }: { rows?: SyncTaskLog["wfsReports"] }) {
  if (!rows?.length) return <>—</>;
  const progress = syncProgress(rows);
  return <><Tag color={statusColors[progress]}>{progress}</Tag>{reportSummary(rows)}</>;
}

function buildDiagnosisText(
  task: SyncTaskRow | undefined,
  log: SyncTaskLog,
  workItems: SyncTaskWorkItem[],
  rawRefs: SyncTaskRawRequestRef[],
) {
  return [
    `任务：${task?.taskName ?? "-"}`,
    `run_id：${log.id}`,
    `request_id：${log.requestId ?? "-"}`,
    `触发方式：${log.triggerType}`,
    `状态：${log.status}`,
    `错误码：${log.errorSummary ?? "-"}`,
    `执行时间：${log.runAt}`,
    `耗时：${log.duration ?? "-"}`,
    ...(log.wfsReports?.length ? [
      `同步状态 ${syncProgress(log.wfsBatchReports ?? log.wfsReports)}`,
      `本次关联 ${reportSummary(log.wfsReports)}`,
      ...(log.wfsBatchReports?.length ? [`同批进度 ${reportSummary(log.wfsBatchReports)}`] : []),
      ...(log.wfsBatchReports ?? log.wfsReports).map(r =>
        `${r.store_code} ${r.report_type} ${r.period_start} ～ ${r.period_end} ${reportSummary([r])} ${r.error_code ?? ""}`),
    ] : [`执行批次：成功 ${log.success ?? 0}，失败 ${log.failed ?? 0}`]),
    `执行元信息：${rawRefs.length}`,
    `失败阶段：${failureStage(log.errorSummary)}`,
    `Work Item 错误：${
      workItems
        .map((item) => item.errorCode)
        .filter(Boolean)
        .join(", ") || "-"
    }`,
    `上游返回：${
      workItems
        .filter((item) => item.providerCode || item.providerMessage || item.httpStatus)
        .map(
          (item) =>
            `[${item.httpStatus ?? "-"}/${item.providerCode ?? "-"}] ${item.providerMessage ?? ""}`,
        )
        .join("; ") || "-"
    }`,
  ].join("\n");
}

function copyText(value: string) {
  if (!navigator.clipboard) return;
  void navigator.clipboard.writeText(value);
}

function latestRunTime(log?: SyncTaskLog) {
  return log ? (formatSyncTaskDateTime(log.runAt) ?? log.runAt) : "-";
}

function SyncTaskLogDrawer({
  open,
  task,
  logs,
  todayTotals,
  onClose,
}: SyncTaskLogDrawerProps) {
  const [status, setStatus] = useState<SyncTaskStatus>();
  const [triggerType, setTriggerType] = useState<SyncTaskTriggerType>();
  const [dateRange, setDateRange] = useState<[Dayjs, Dayjs] | null>(null);
  const ads = task?.interfaceKey === "walmartAdsBilling";
  const wfs = task?.interfaceKey === "walmartWfsFeeReports";
  const [selectedLog, setDetailLog] = useState<SyncTaskLog>();
  const [page, setPage] = useState(1);
  const pageSize = 20;
  const logQuery = useQuery({
    queryKey: ["integration-sync-log-page", task?.interfaceKey, task?.source, page, status, triggerType, dateRange?.map((d) => d.format("YYYY-MM-DD"))],
    queryFn: () => listIntegrationSyncRunLogPage({
      page,
      pageSize,
      sourceAccount: task?.source,
      interfaceKey: task?.interfaceKey,
      includeProductDetail: task?.interfaceKey === "productList" && Boolean(task.source),
      status: status ? ({ "成功": "succeeded", "失败": "failed", "运行中": "running", "已停用": "canceled" } as Record<string, string>)[status] : undefined,
      triggerType: triggerType ? ({ "自动": "schedule", "手动": "manual", "重试": "retry", "导入": "import" } as Record<string, string>)[triggerType] : undefined,
      createdFrom: dateRange?.[0].startOf("day").format("YYYY-MM-DDTHH:mm:ssZ"),
      createdTo: dateRange?.[1].endOf("day").format("YYYY-MM-DDTHH:mm:ssZ"),
    }),
    enabled: open,
    refetchInterval: (query) =>
      query.state.data?.items.some((item) => item.status === "运行中" || (item.wfsBatchReports ?? item.wfsReports)?.some((r) => ["queued", "submitted"].includes(r.status))) ? 5_000 : 60_000,
  });

  const latestSuccessQuery = useQuery({
    queryKey: [
      "integration-sync-latest-success",
      task?.interfaceKey,
      task?.source,
    ],
    queryFn: () => listIntegrationSyncRunLogPage({
      page: 1,
      pageSize: 1,
      sourceAccount: task?.source,
      interfaceKey: task?.interfaceKey,
      includeProductDetail: task?.interfaceKey === "productList" && Boolean(task.source),
      status: "succeeded",
    }),
    enabled: open,
    staleTime: 30_000,
  });
  const refundPendingQuery = useQuery({
    queryKey: ["integration-refund-mart-pending"],
    queryFn: listRefundMartPendingDays,
    enabled: open && task?.interfaceKey === "walmartReturnOrderList",
    staleTime: 30_000,
  });
  const pendingDays = (refundPendingQuery.data ?? []).filter(
    (item) => !task?.source || item.source_account_ref === task.source,
  );
  const detailRunId = selectedLog?.id;
  const refreshedDetail = logQuery.data?.items.find((item) => item.id === detailRunId)
    ?? logs.find((item) => item.id === detailRunId);
  const detailLog = refreshedDetail ?? selectedLog;
  const execution = useQuery({
    queryKey: ["ads-execution", task?.source, detailRunId, detailLog?.status],
    queryFn: () => getAdsExecution(detailRunId!),
    enabled: open && ads && Boolean(detailRunId),
    refetchInterval: ads && detailLog?.status === "运行中" ? 5000 : false,
  });
  const detailActive = detailLog?.status === "运行中";
  const workItemsQuery = useIntegrationSyncRunWorkItemsQuery(
    detailRunId,
    open && !ads && Boolean(detailLog),
    detailActive,
  );
  const rawRefsQuery = useIntegrationSyncRunRawRequestRefsQuery(
    detailRunId,
    open && !ads && Boolean(detailLog),
    detailActive,
  );
  const workItems = workItemsQuery.data ?? [];
  // 只有上游真的回了错误码的失败分页才算「上游失败」；本地校验失败只带 HTTP 状态，不算。
  const upstreamFailures = workItems.filter(
    (item) => item.status === "failed" && Boolean(item.providerCode),
  );
  const hasUpstreamInfo = workItems.some(
    (item) => item.httpStatus || item.providerCode || item.providerMessage,
  );
  const rawRefs = rawRefsQuery.data ?? [];
  const detailLoading = workItemsQuery.isFetching || rawRefsQuery.isFetching;
  const workItemError = errorText(workItemsQuery.error);
  const rawRefError = errorText(rawRefsQuery.error);

  const taskLogs = useMemo(() => logQuery.data?.items ?? (open ? [] : logs), [logQuery.data, open, logs]);
  const errorMessage = logQuery.error instanceof Error ? logQuery.error.message : null;

  const filteredLogs = taskLogs;

  const logStats = useMemo(() => {
    const today = dayjs().format("YYYY-MM-DD");
    const todayLogs = taskLogs.filter((log) => dayjs(log.runAt).format("YYYY-MM-DD") === today);
    const successLogs = taskLogs.filter((log) => ["成功", "已调度"].includes(log.status));
    const failedLogs = taskLogs.filter((log) => ["失败", "部分成功", "超时"].includes(log.status));
    const autoFailedLogs = taskLogs.filter(
      (log) => log.triggerType === "自动" && ["失败", "部分成功", "超时"].includes(log.status),
    );
    const manualOrRetrySuccess = taskLogs.some(
      (log) =>
        (log.triggerType === "手动" || log.triggerType === "重试") &&
        ["成功", "已调度"].includes(log.status),
    );
    return {
      total: todayTotals?.runs ?? todayLogs.length,
      success: todayTotals?.success ?? todayLogs.filter((log) => ["成功", "已调度"].includes(log.status)).length,
      failed: todayTotals?.failed ?? todayLogs.filter((log) => ["失败", "部分成功", "超时"].includes(log.status)).length,
      autoFailed: autoFailedLogs.length,
      latestSuccess: successLogs[0],
      latestFailed: failedLogs[0],
      autoFailureButManualSuccess:
        autoFailedLogs.length > 0 && manualOrRetrySuccess,
    };
  }, [taskLogs, todayTotals]);

  const resetFilters = () => {
    setStatus(undefined);
    setTriggerType(undefined);
    setDateRange(null);
    setPage(1);
  };

  const openDetailLog = (log: SyncTaskLog) => {
    setDetailLog(log);
  };

  const closeDetailLog = () => {
    setDetailLog(undefined);
  };

  const logColumns: TableColumnsType<SyncTaskLog> = [
    {
      title: "执行时间",
      dataIndex: "runAt",
      key: "runAt",
      width: 138,
      render: (value: string) => formatSyncTaskDateTime(value) ?? "-",
    },
    { title: "触发", dataIndex: "triggerType", key: "triggerType", width: 78 },
    {
      title: wfs ? "本次关联" : "状态",
      dataIndex: "status",
      key: "status",
      width: 88,
      render: (value: SyncTaskStatus, log) => value === "已调度" && log.wfsReports?.length
        ? <WfsProgress reports={log.wfsReports} compact />
        : <Tag color={statusColors[value]}>{value}</Tag>,
    },
    {
      title: "耗时",
      dataIndex: "duration",
      key: "duration",
      width: 88,
      render: (value: string | null) => formatDurationToReadable(value),
    },
    {
      title: wfs ? "同步进度" : ads ? "采集进度" : "失败阶段",
      key: "stage",
      width: wfs ? 210 : ads ? 180 : 92,
      render: (_, log) => wfs
        ? <WfsSyncStatus rows={log.wfsBatchReports ?? log.wfsReports} />
        : ads ? log.adsExecution?.progress ?? "—" : failureStage(log.errorSummary),
    },
    {
      title: "错误码",
      dataIndex: "errorSummary",
      key: "errorSummary",
      width: 168,
      render: (value: string | null) =>
        value ? <Typography.Text code>{value}</Typography.Text> : "-",
    },
    {
      title: "请求ID",
      dataIndex: "requestId",
      key: "requestId",
      width: 110,
      render: (value: string | null) => (
        <Typography.Text copyable={Boolean(value)}>
          {shortId(value)}
        </Typography.Text>
      ),
    },
    {
      title: "操作",
      key: "actions",
      width: 72,
      fixed: "right",
      render: (_, log) => (
        <Button type="link" onClick={() => openDetailLog(log)}>
          详情
        </Button>
      ),
    },
  ];

  const workItemColumns: TableColumnsType<SyncTaskWorkItem> = [
    { title: "批次", dataIndex: "ordinal", key: "ordinal", width: 70 },
    {
      title: "请求类型",
      dataIndex: "requestKind",
      key: "requestKind",
      width: 116,
    },
    {
      title: "状态",
      dataIndex: "status",
      key: "status",
      width: 96,
      render: (value: string) => statusTag(value),
    },
    {
      title: "尝试次数",
      dataIndex: "attemptCount",
      key: "attemptCount",
      width: 86,
    },
    {
      title: "响应数量",
      dataIndex: "responseCount",
      key: "responseCount",
      width: 86,
      render: (value: number | null) => value ?? "-",
    },
    {
      title: "错误码",
      dataIndex: "errorCode",
      key: "errorCode",
      width: 170,
      render: (value: string | null) => value ?? "-",
    },
    {
      title: "错误说明",
      dataIndex: "errorMessage",
      key: "errorMessage",
      width: 190,
      render: (value: string | null) => value ?? "-",
    },
    ...(hasUpstreamInfo
      ? [
          {
            title: "HTTP",
            dataIndex: "httpStatus",
            key: "httpStatus",
            width: 70,
            render: (value: number | null) => value ?? "-",
          },
          {
            title: "上游返回码",
            dataIndex: "providerCode",
            key: "providerCode",
            width: 110,
            render: (value: string | null) => value ?? "-",
          },
          {
            title: "上游说明",
            dataIndex: "providerMessage",
            key: "providerMessage",
            width: 220,
            ellipsis: true,
            render: (value: string | null) => value ?? "-",
          },
        ]
      : []),
  ];

  const rawRefColumns: TableColumnsType<SyncTaskRawRequestRef> = [
    { title: "尝试", dataIndex: "attemptNo", key: "attemptNo", width: 64 },
    {
      title: "状态码",
      dataIndex: "httpStatus",
      key: "httpStatus",
      width: 72,
      render: (value: number | null) => value ?? "-",
    },
    {
      title: "平台码",
      dataIndex: "providerCode",
      key: "providerCode",
      width: 118,
      render: (value: string | null) => value ?? "-",
    },
    {
      title: "成功",
      dataIndex: "isSuccess",
      key: "isSuccess",
      width: 70,
      render: (value: boolean) => (
        <Tag color={value ? "success" : "error"}>{value ? "是" : "否"}</Tag>
      ),
    },
    {
      title: "数量",
      dataIndex: "responseCount",
      key: "responseCount",
      width: 70,
      render: (value: number | null) => value ?? "-",
    },
    {
      title: "大小",
      dataIndex: "payloadBytes",
      key: "payloadBytes",
      width: 86,
    },
    { title: "存储", dataIndex: "storageMode", key: "storageMode", width: 90 },
    {
      title: "创建时间",
      dataIndex: "receivedAt",
      key: "receivedAt",
      width: 148,
      render: (value: string) => formatSyncTaskDateTime(value) ?? value,
    },
  ];

  const linked = detailLog?.wfsReports ?? [];
  const batch = detailLog?.wfsBatchReports ?? [];
  const reports = batch.length ? batch : linked;
  const currentStatus = detailLog?.status === "已调度" ? syncProgress(reports) : detailLog?.status;
  const imported = reports.filter(r => r.status === "imported");
  const importedRows = imported.length && imported.every(r => r.rows_new != null)
    ? `${batch.length ? "同批" : "关联"} ${imported.reduce((n, r) => n + (r.rows_new ?? 0), 0)} 行` : "—";
  const issues = reports.filter(r => r.error_code || ["failed", "pii_blocked"].includes(r.status));
  const diagnosis = detailLog?.status === "已调度" && !detailLog.errorSummary ? {
    title: issues.length ? "有报表需要关注" : "如何判断是否完成",
    description: "",
    suggestions: [
      ...issues.map(r => `${r.store_code} · ${r.period_start} ～ ${r.period_end} · ${r.error_code ?? r.status}`),
      "每轮调度只推进部分步骤。等待生成或待下载时，系统会继续处理，无需重复申请。",
      "已入库表示文件已处理。滚动报表可能包含以前的数据，新增行数可以为零。",
      "待核对时请先检查平台受理记录，避免重复提交。",
    ],
  } : diagnosisByCode(detailLog?.errorSummary);

  const timelineItems = detailLog
    ? [
        {
          key: "queued",
          label: "任务创建",
          children: `${latestRunTime(detailLog)} · ${detailLog.triggerType}触发`,
        },
        {
          key: "status",
          label: "执行结果",
          children: `${detailLog.status} · ${detailLog.errorSummary ?? "无错误码"}`,
        },
        ...workItems.slice(0, 8).map((item) => ({
          key: item.id,
          label: `Work Item #${item.ordinal}`,
          children: `${workStatusLabels[item.status] ?? item.status} · ${item.errorCode ?? "无错误码"} · 响应 ${item.responseCount ?? "-"}`,
        })),
      ]
    : [];

  return (
    <>
      <Modal
        centered
        zIndex={1000}
        className="sync-task__log-modal sync-task__log-modal-v2"
        title={task ? `任务执行日志：${task.taskName}` : "任务执行日志"}
        width={1040}
        open={open}
        destroyOnHidden
        onCancel={onClose}
        footer={
          <Button type="primary" onClick={onClose}>
            关闭
          </Button>
        }
      >
        {task?.interfaceKey === "walmartReturnOrderList" && pendingDays.length > 0 && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            message={`待完成财务重算：${pendingDays.length} 个业务日`}
            description={`已采集的退款事实不代表历史利润已重新校验。待重算日期：${pendingDays.slice(0, 12).map((day) => day.business_date).join("、")}${pendingDays.length > 12 ? " 等" : ""}。请审核数据归集异常后通过受控流程重算。`}
          />
        )}
        {refundPendingQuery.error && task?.interfaceKey === "walmartReturnOrderList" && (
          <Alert type="warning" showIcon message="财务待重算状态暂不可用" />
        )}
        <div className="sync-task__log-summary-grid">
          <div className="sync-task__log-summary-card">
            <span>今日执行</span>
            <strong>{logStats.total}</strong>
          </div>
          <div className="sync-task__log-summary-card">
            <span>{wfs ? "调度成功" : "成功"}</span>
            <strong>{logStats.success}</strong>
          </div>
          <div className="sync-task__log-summary-card sync-task__log-summary-card--danger">
            <span>失败</span>
            <strong>{logStats.failed}</strong>
          </div>
          <div className="sync-task__log-summary-card">
            <span>{wfs ? "最近调度成功" : "最近成功"}</span>
            <strong>{latestRunTime(latestSuccessQuery.data?.items[0])}</strong>
          </div>
        </div>

        <Space className="sync-task__log-toolbar" wrap>
          <Select
            allowClear
            className="sync-task__log-filter"
            placeholder="全部状态"
            value={status}
            options={logStatuses.map((value) => ({ label: wfs && value === "成功" ? "已调度" : value, value }))}
            onChange={(value) => { setStatus(value); setPage(1); }}
          />
          <Select
            allowClear
            className="sync-task__log-filter"
            placeholder="全部触发方式"
            value={triggerType}
            options={(ads ? [...triggerTypes, "导入"] : triggerTypes).map((value) => ({ label: value, value }))}
            onChange={(value) => { setTriggerType(value); setPage(1); }}
          />
          <DatePicker.RangePicker className="sync-task__log-range" value={dateRange} onChange={(values) => { setDateRange(values && values[0] && values[1] ? [values[0], values[1]] : null); setPage(1); }} />
          <Button onClick={() => { setStatus("失败"); setPage(1); }}>只看异常</Button>
          <Button onClick={resetFilters}>重置</Button>
        </Space>

        {errorMessage && <Alert type="error" showIcon message="日志分页加载失败" description={errorMessage} />}
        <Table<SyncTaskLog>
          size="small"
          rowKey="id"
          columns={logColumns}
          dataSource={filteredLogs}
          loading={logQuery.isFetching}
          pagination={{ current: page, pageSize, total: logQuery.data?.total ?? 0, onChange: setPage, showTotal: (total) => `共 ${total} 条` }}
          scroll={{ x: "max-content", y: 420 }}
        />
      </Modal>

      <Modal
        centered
        zIndex={1600}
        className="sync-task__run-detail-modal"
        title={
          detailLog
            ? `${currentStatus} · ${task?.taskName ?? "执行详情"} · ${detailLog.errorSummary ?? "无错误码"}`
            : "执行详情"
        }
        open={Boolean(detailLog)}
        width={1080}
        onCancel={closeDetailLog}
        footer={
          <Space>
            {detailLog && !ads && (
              <Button
                onClick={() =>
                  copyText(
                    buildDiagnosisText(task, detailLog, workItems, rawRefs),
                  )
                }
              >
                复制诊断信息
              </Button>
            )}
            <Button type="primary" onClick={closeDetailLog}>
              关闭
            </Button>
          </Space>
        }
      >
        {detailLog && ads ? (
          execution.isError ? <Alert type="error" message="无法读取采集日志，请检查权限或稍后重试" />
            : execution.data ? <AdsExecutionPanel data={execution.data} log={detailLog} />
            : <Empty description={execution.isPending ? "正在读取采集日志" : "暂无采集日志"} />
        ) : detailLog && (
          <Tabs
            items={[
              {
                key: "overview",
                label: "概览",
                children: (
                  <Space
                    direction="vertical"
                    size={14}
                    style={{ width: "100%" }}
                  >
                    {detailLog.status === "已调度" ? <Alert
                      showIcon type={issues.length ? "warning" : "info"} message={batch.length ? `同批进度 · ${reportSummary(batch)}` : "本次调度已完成"}
                      description={detailLog.wfsReports?.length
                        ? <><div>本次关联（显示最新状态）</div><WfsProgress reports={linked} /></>
                        : "本次没有可显示的关联报表，不能据此确认入库。"}
                    /> : <Alert
                      showIcon
                      type={overviewAlertTypes[detailLog.status] ?? "error"}
                      message={`${detailLog.status} · ${failureStage(detailLog.errorSummary)}`}
                      description={diagnosis.description}
                    />}
                    <Descriptions
                      bordered
                      size="small"
                      column={2}
                      items={[
                        {
                          key: "run_id",
                          label: "run_id",
                          children: (
                            <Typography.Text copyable>
                              {shortId(detailLog.id)}
                            </Typography.Text>
                          ),
                        },
                        {
                          key: "request_id",
                          label: "request_id",
                          children: (
                            <Typography.Text
                              copyable={Boolean(detailLog.requestId)}
                            >
                              {shortId(detailLog.requestId)}
                            </Typography.Text>
                          ),
                        },
                        {
                          key: "trigger",
                          label: "触发方式",
                          children: detailLog.triggerType,
                        },
                        {
                          key: "status",
                          label: wfs ? "同步状态" : "执行状态",
                          children: (
                            <>
                              <Tag color={statusColors[currentStatus ?? detailLog.status]}>
                                {currentStatus}
                              </Tag>
                              {currentStatus !== detailLog.status && `本轮${detailLog.status}`}
                            </>
                          ),
                        },
                        {
                          key: "time",
                          label: "执行时间",
                          children:
                            formatSyncTaskDateTime(detailLog.runAt) ??
                            detailLog.runAt,
                        },
                        {
                          key: "duration",
                          label: "耗时",
                          children: detailLog.duration ?? "-",
                        },
                        {
                          key: "items",
                          label: wfs ? "本次关联" : "执行批次",
                          children: wfs ? `${linked.length} 份可见报表` : `成功 ${detailLog.success ?? 0}，失败 ${detailLog.failed ?? 0}`,
                        },
                        {
                          key: "raw",
                          label: wfs ? "已入库新增" : "执行元信息",
                          children: wfs ? importedRows : rawRefs.length,
                        },
                        {
                          key: "records",
                          label: "数据量",
                          children: wfs
                            ? `新建 ${detailLog.total ?? 0} 份，投递 ${detailLog.recordsWritten ?? 0} 步`
                            : task?.interfaceKey === "productSalesSpec"
                              ? `同步 ${detailLog.total ?? 0} 个 SKU，更新 ${detailLog.recordsWritten ?? 0} 个 SKU`
                              : `读取 ${detailLog.total ?? 0} 条，写入 ${detailLog.recordsWritten ?? "—"} 条`,
                        },
                        {
                          key: "error",
                          label: "错误码",
                          children: detailLog.errorSummary ?? "-",
                        },
                      ]}
                    />
                  </Space>
                ),
              },
              {
                key: "work-items",
                label: wfs ? (batch.length ? "同批店铺" : "关联报表") : "执行批次",
                children: (
                  <Space
                    direction="vertical"
                    size={12}
                    style={{ width: "100%" }}
                  >
                    {wfs && (reports.length ? <WfsBatch rows={reports} /> : <Empty description="本次没有可见的关联报表" />)}
                    {workItemError && (
                      <Alert
                        showIcon
                        type="warning"
                        message="Work Item 读取失败"
                        description={workItemError}
                      />
                    )}
                    {upstreamFailures.length > 0 && (
                      <Alert
                        showIcon
                        type="error"
                        message={`上游接口返回失败 ${upstreamFailures.length} 条`}
                        description={
                          <ul style={{ margin: 0, paddingLeft: 18 }}>
                            {upstreamFailures.map((item) => (
                              <li key={item.id}>
                                批次 {item.ordinal} · {item.errorCode ?? "-"} · HTTP{" "}
                                {item.httpStatus ?? "-"} · 上游码 {item.providerCode ?? "-"}
                                {item.providerMessage ? ` · ${item.providerMessage}` : ""}
                              </li>
                            ))}
                          </ul>
                        }
                      />
                    )}
                    {(!wfs || workItems.length > 0) && <Table<SyncTaskWorkItem>
                      size="small"
                      rowKey="id"
                      loading={detailLoading}
                      columns={workItemColumns}
                      dataSource={workItems}
                      pagination={{
                        pageSize: 8,
                        showSizeChanger: false,
                        showTotal: (total) => `共 ${total} 条`,
                      }}
                      scroll={{ x: "max-content", y: 360 }}
                    />}
                  </Space>
                ),
              },
              {
                key: "raw",
                label: wfs ? "本次执行" : "执行元信息",
                children: (
                  <Space
                    direction="vertical"
                    size={12}
                    style={{ width: "100%" }}
                  >
                    {wfs && linked.length > 0 && <WfsBatch rows={linked} />}
                    {rawRefError && (
                      <Alert
                        showIcon
                        type="warning"
                        message="执行元信息读取失败"
                        description={rawRefError}
                      />
                    )}
                    {wfs && rawRefs.length === 0 ? <span>本次调度没有独立的请求元信息，报表由后台分步处理。</span> : rawRefs.length === 0 ? (
                      <Empty
                        description={
                          <span>
                            本次没有产生 Raw
                            Metadata。可能原因：请求未发出、授权阶段失败、真实请求开关未开启，或任务在前置校验阶段失败。
                          </span>
                        }
                      />
                    ) : (
                      <Table<SyncTaskRawRequestRef>
                        size="small"
                        rowKey="id"
                        loading={detailLoading}
                        columns={rawRefColumns}
                        dataSource={rawRefs}
                        pagination={{
                          pageSize: 8,
                          showSizeChanger: false,
                          showTotal: (total) => `共 ${total} 条`,
                        }}
                        scroll={{ x: "max-content", y: 360 }}
                      />
                    )}
                  </Space>
                ),
              },
              {
                key: "timeline",
                label: "事件时间线",
                children: (
                  <div className="sync-task__timeline-list">
                    {wfs && linked.length > 0 && <strong>关联报表时间线（可跨多次调度）</strong>}
                    {reportEvents(linked).map(item => <div key={item.key}><strong>{item.label}</strong> · {item.children}</div>)}
                    {wfs && <strong>本次调度</strong>}
                    {timelineItems.map((item) => (
                      <div className="sync-task__timeline-item" key={item.key}>
                        <div className="sync-task__timeline-dot" />
                        <div>
                          <strong>{item.label}</strong>
                          <p>{item.children}</p>
                        </div>
                      </div>
                    ))}
                  </div>
                ),
              },
              {
                key: "advice",
                label: "诊断建议",
                children: (
                  <Alert
                    showIcon
                    type="info"
                    message={diagnosis.title}
                    description={
                      <ul className="sync-task__advice-list">
                        {diagnosis.suggestions.map((item) => (
                          <li key={item}>{item}</li>
                        ))}
                      </ul>
                    }
                  />
                ),
              },
            ]}
          />
        )}
      </Modal>
    </>
  );
}

export default SyncTaskLogDrawer;
