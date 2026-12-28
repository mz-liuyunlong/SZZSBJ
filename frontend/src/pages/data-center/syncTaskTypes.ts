export type SyncTaskModule =
  "商品" | "订单" | "广告" | "仓库" | "财务" | "售后";

export type SyncTaskStatus =
  "进行中" | "已完成" | "需关注" | "已调度" | "成功" | "失败" | "运行中" | "部分成功" | "超时" | "已停用" | "未执行";

export type SyncTaskCycle = "日任务" | "周任务" | "手动任务";

export type SyncTaskTriggerType = "自动" | "手动" | "重试" | "导入";

export type SyncScheduleTab = "day" | "week" | "weeklyOnly";

export interface SyncTaskFilters {
  module?: SyncTaskModule;
  status?: SyncTaskStatus;
  autoSync?: "on" | "off";
  keyword: string;
  anomalyOnly?: boolean;
}

export interface WfsReportProgress {
  submitted_at?: string | null;
  finished_at?: string | null;
  rows_new?: number | null;
  rows_duplicate?: number | null;
  download_ready?: boolean;
  store_code: string;
  report_type: string;
  period_start: string;
  period_end: string;
  status: string;
  error_code: string | null;
  next_action_at: string | null;
}

export interface SyncTaskRow {
  adsBillingProgress?: string;
  wfsReports?: WfsReportProgress[];
  id: string;
  configId: string | null;
  latestRunId: string | null;
  scheduleCron: string | null;
  backfillDays: number | null;
  interfaceId: string;
  interfaceKey: string;
  taskName: string;
  interfaceName: string;
  provider: string;
  source: string | null;
  taskType: string;
  status: "enabled" | "disabled";
  module: SyncTaskModule;
  autoSync: boolean;
  frequency: string;
  nextRunAt?: string;
  lastStatus: SyncTaskStatus;
  lastRunAt: string | null;
  lastRunFinishedAt: string | null;
  todaySuccess: number;
  todayFailed: number;
  todayRuns?: number;
  description: string;
  cycle: SyncTaskCycle;
  workItemsPlanned: number;
  workItemsSucceeded: number;
  workItemsFailed: number;
  recordsSeen: number;
  recordsWritten: number;
  errorCode: string | null;
  dryRun: boolean | null;
  updatedAt: string | null;
  dailyRunCount: number | null;
  runTimes: string[];
  weekDays: string[];
  timeoutSeconds: number | null;
  maxFailureTimes: number | null;
  duplicatePolicy: string | null;
  retryEnabled: boolean;
  retryTimes: number | null;
  retryInterval: string | null;
  notificationScenes: string[];
  notificationChannels: string[];
  notificationTargets: string | null;
}

export interface SyncTaskLog {
  adsExecution?: {
    store: string;
    progress: string;
    received_at: string;
    captured_at?: string | null;
    inserted: number | null;
    updated: number | null;
    unchanged: number | null;
    lines: number | null;
    steps?: { at: string; action: string; elapsed_ms: number; count: number; http: number }[] | null;
  };
  wfsReports?: WfsReportProgress[];
  wfsBatchReports?: WfsReportProgress[];
  id: string;
  taskId: string;
  runAt: string;
  triggerType: SyncTaskTriggerType;
  status: SyncTaskStatus;
  duration: string | null;
  total?: number;
  recordsWritten?: number;
  success?: number;
  failed?: number;
  requestId: string | null;
  errorSummary?: string | null;
}

export interface SyncTaskWorkItem {
  id: string;
  runId: string;
  ordinal: number;
  requestKind: string;
  status: string;
  attemptCount: number;
  requestSafeParams: Record<string, unknown>;
  responseCount: number | null;
  errorCode: string | null;
  errorMessage: string | null;
  httpStatus: number | null;
  providerCode: string | null;
  providerMessage: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  createdAt: string;
}

export interface SyncTaskRawRequestRef {
  id: string;
  runId: string;
  workItemId: string;
  rawBlobId: string;
  requestKind: string;
  attemptNo: number;
  requestSafeParams: Record<string, unknown>;
  httpStatus: number | null;
  providerCode: string | null;
  isSuccess: boolean;
  responseCount: number | null;
  responseHash: string;
  payloadBytes: number;
  storageMode: "database" | "archive";
  archivePresent: boolean;
  requestedAt: string;
  receivedAt: string;
}

export interface SyncScheduleItem {
  id: string;
  time: string;
  taskName: string;
  module: SyncTaskModule;
  frequency: string;
  status: SyncTaskStatus;
  weekDay?: string;
}
