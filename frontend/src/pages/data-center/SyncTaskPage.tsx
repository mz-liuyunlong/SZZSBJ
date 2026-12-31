import WfsReportBackfillModal from "./components/WfsReportBackfillModal";
import { CalendarOutlined } from "@ant-design/icons";
import { adBackfillWindow, adReportTasks } from "@/pages/data-center/adReportTasks";
import { Button, Checkbox, DatePicker, Input, Modal, Select, Spin, Typography, message } from "antd";
import { useEffect, useMemo, useRef, useState, type Key } from "react";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import SyncTaskConfigDrawer, {
  type SyncTaskConfigFormValues,
} from "@/pages/data-center/components/SyncTaskConfigDrawer";
import SyncTaskLogDrawer from "@/pages/data-center/components/SyncTaskLogDrawer";
import SyncTaskScheduleDrawer from "@/pages/data-center/components/SyncTaskScheduleDrawer";
import SyncTaskSummaryCards from "@/pages/data-center/components/SyncTaskSummaryCards";
import SyncTaskTable from "@/pages/data-center/components/SyncTaskTable";
import SyncTaskAnomalyCenter from "@/pages/data-center/components/SyncTaskAnomalyCenter";
import SyncTaskToolbar from "@/pages/data-center/components/SyncTaskToolbar";
import {
  useCreateIntegrationSyncManualRunMutation,
  useIntegrationSyncTasksQuery,
  useRetryIntegrationSyncRunMutation,
  useUpdateIntegrationSyncConfigMutation,
} from "@/pages/data-center/integrationSyncTaskQueries";
import {
  getAutoSyncGuard,
  getManualSyncGuard,
  getRetryGuard,
  getSaveConfigGuard,
} from "@/pages/data-center/syncTaskOperationGuards";
import { formatSyncTaskOperationError } from "@/pages/data-center/syncTaskOperationMessages";
import { formatSyncTaskFrequency, supportsBackfillDays } from "@/pages/data-center/syncTaskDisplayFormatters";
import { buildSyncScheduleViews } from "@/pages/data-center/syncTaskScheduleViews";
import { usePageStateCache } from "@/shared/page-state/pageStateCache";
import { useElementScrollRestoration } from "@/shared/page-state/useElementScrollRestoration";
import type {
  SyncScheduleItem,
  SyncScheduleTab,
  SyncTaskFilters,
  SyncTaskLog,
  SyncTaskModule,
  SyncTaskRow,
  SyncTaskStatus,
} from "@/pages/data-center/syncTaskTypes";
import "@/pages/data-center/SyncTaskPage.css";

const anomalyStatuses = new Set<SyncTaskStatus>(["失败", "超时", "部分成功", "需关注"]);

const createInitialFilters = (): SyncTaskFilters => ({
  keyword: "",
});

const defaultColumnWidths: Record<string, number> = {
  taskName: 190,
  module: 96,
  autoSync: 104,
  frequency: 128,
  nextRunAt: 168,
  lastStatus: 128,
  lastRunAt: 168,
  todayResult: 136,
  actions: 178,
};

interface SyncTaskOverview {
  rows: SyncTaskRow[];
  logs: SyncTaskLog[];
  schedules: SyncScheduleItem[];
}

const emptySyncTaskOverview: SyncTaskOverview = {
  rows: [],
  logs: [],
  schedules: [],
};

const parseTime = (value?: string) => {
  const match = value?.trim().match(/^(\d{1,2}):(\d{2})$/);
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return null;
  return { hour, minute };
};

const CHINA_UTC_OFFSET_HOURS = 8;
const toSchedulerUtcHour = (chinaHour: number) =>
  (chinaHour - CHINA_UTC_OFFSET_HOURS + 24) % 24;

const buildScheduleCron = (values: SyncTaskConfigFormValues) => {
  if (!values.autoSync) return null;

  if (values.frequencyPreset === "5m") return "*/5 * * * *";
  if (values.frequencyPreset === "10m") return "*/10 * * * *";
  if (values.frequencyPreset === "15m") return "*/15 * * * *";
  if (values.frequencyPreset === "30m") return "*/30 * * * *";
  if (values.frequencyPreset === "1h") return "0 * * * *";
  if (values.frequencyPreset === "2h") return "0 */2 * * *";

  if (values.frequencyPreset === "hourly_minutes") {
    const minutes = Array.from(new Set(values.hourlyMinutes ?? []))
      .map(Number)
      .filter((value) => Number.isInteger(value) && value >= 0 && value <= 59)
      .sort((left, right) => left - right);
    return minutes.length ? `${minutes.join(",")} * * * *` : null;
  }

  if (values.frequencyPreset === "advanced_cron") {
    const cron = values.customCron?.trim();
    return cron || null;
  }

  const runTimes = values.fixedRunTimes?.length
    ? values.fixedRunTimes
    : values.runTimes;
  const parsedTimes =
    runTimes
      ?.map(parseTime)
      .filter((time): time is { hour: number; minute: number } =>
        Boolean(time),
      ) ?? [];

  if (parsedTimes.length === 0) return null;

  const minutes = Array.from(new Set(parsedTimes.map((time) => time.minute)));
  if (minutes.length !== 1) return null;

  const schedulerHours = Array.from(
    new Set(parsedTimes.map((time) => toSchedulerUtcHour(time.hour))),
  ).sort((left, right) => left - right);

  return `${minutes[0]} ${schedulerHours.join(",")} * * *`;
};

const formatAutoSyncPlan = (task: SyncTaskRow) =>
  formatSyncTaskFrequency(task.scheduleCron || task.frequency);

const buildConfigPayload = (interfaceKey: string, values: SyncTaskConfigFormValues) => {
  const scheduleCron = buildScheduleCron(values);
  const payload: {
    is_enabled: boolean;
    schedule_enabled: boolean;
    schedule_cron: string | null;
    max_attempts: number;
    max_pages?: number;
  } = {
    is_enabled: true,
    schedule_enabled: Boolean(values.autoSync && scheduleCron),
    schedule_cron: scheduleCron,
    max_attempts: 3,
  };

  if (supportsBackfillDays(interfaceKey) && values.backfillDays !== undefined) {
    payload.max_pages = values.backfillDays;
  }

  return payload;
};

interface SyncTaskPageProps {
  permissions?: readonly string[];
  page: NavigationPage;
}

function SyncTaskPage({ page, permissions = [] }: SyncTaskPageProps) {
  const [messageApi, messageContextHolder] = message.useMessage();
  const [wfsConfig, setWfsConfig] = useState<string>();
  const [modalApi, modalContextHolder] = Modal.useModal();
  const messageApiRef = useRef(messageApi);
  const pageStateKey = `sync-task:${page.key}`;
  const syncTaskPageRootRef = useRef<HTMLDivElement | null>(null);
  const shownErrorsRef = useRef(new Set<string>());
  const [filters, setFilters] = usePageStateCache(
    `${pageStateKey}:filters`,
    createInitialFilters,
  );
  const [currentPage, setCurrentPage] = usePageStateCache(
    `${pageStateKey}:currentPage`,
    1,
  );
  const [pageSize, setPageSize] = usePageStateCache(
    `${pageStateKey}:pageSize`,
    50,
  );
  const [selectedRowKeys, setSelectedRowKeys] = usePageStateCache<Key[]>(
    `${pageStateKey}:selectedRowKeys`,
    [],
  );
  const [columnWidths, setColumnWidths] = usePageStateCache(
    `${pageStateKey}:columnWidths`,
    defaultColumnWidths,
  );
  const [configTask, setConfigTask] = usePageStateCache<
    SyncTaskRow | undefined
  >(`${pageStateKey}:configTask`, undefined);
  const [logTask, setLogTask] = usePageStateCache<SyncTaskRow | undefined>(
    `${pageStateKey}:logTask`,
    undefined,
  );
  const [logOpen, setLogOpen] = usePageStateCache(
    `${pageStateKey}:logOpen`,
    false,
  );
  const [scheduleOpen, setScheduleOpen] = usePageStateCache(
    `${pageStateKey}:scheduleOpen`,
    false,
  );
  const [scheduleInitialTab, setScheduleInitialTab] =
    usePageStateCache<SyncScheduleTab>(
      `${pageStateKey}:scheduleInitialTab`,
      "day",
    );

  useElementScrollRestoration(
    `${pageStateKey}:tableScroll`,
    syncTaskPageRootRef,
    ".ant-table-body",
  );
  const tasksQuery = useIntegrationSyncTasksQuery();
  const manualRunMutation = useCreateIntegrationSyncManualRunMutation();
  const retryRunMutation = useRetryIntegrationSyncRunMutation();
  const updateConfigMutation = useUpdateIntegrationSyncConfigMutation();
  const syncTaskOverview = tasksQuery.data ?? emptySyncTaskOverview;
  const rows: SyncTaskRow[] = syncTaskOverview.rows;
  const logs = syncTaskOverview.logs;
  const scheduleViews = useMemo(() => buildSyncScheduleViews(rows), [rows]);

  useEffect(() => {
    messageApiRef.current = messageApi;
  }, [messageApi]);

  useEffect(() => {
    if (!tasksQuery.error) return;
    const text =
      tasksQuery.error instanceof Error
        ? tasksQuery.error.message
        : "BACKEND_REQUEST_FAILED";
    if (shownErrorsRef.current.has(text)) return;
    shownErrorsRef.current.add(text);
    void messageApiRef.current.error(text);
  }, [tasksQuery.error]);

  const syncTaskModules = useMemo<SyncTaskModule[]>(
    () => Array.from(new Set(rows.map((row: SyncTaskRow) => row.module))),
    [rows],
  );
  const syncTaskStatuses: SyncTaskStatus[] = [
    "成功",
    "进行中",
    "已完成",
    "需关注",
    "已调度",
    "失败",
    "运行中",
    "部分成功",
    "超时",
    "已停用",
    "未执行",
  ];

  const filteredRows = useMemo(() => {
    const keyword = filters.keyword.trim().toLocaleLowerCase();

    return rows.filter((row: SyncTaskRow) => {
      const keywordTarget =
        `${row.taskName}${row.interfaceName}${row.module}${row.lastStatus}`.toLocaleLowerCase();
      return (
        (!filters.module || row.module === filters.module) &&
        (!filters.status || row.lastStatus === filters.status) &&
        (!filters.autoSync ||
          (filters.autoSync === "on" ? row.autoSync : !row.autoSync)) &&
        (!filters.anomalyOnly || anomalyStatuses.has(row.lastStatus)) &&
        (!keyword || keywordTarget.includes(keyword))
      );
    });
  }, [filters, rows]);

  const resetPageAndSelection = () => {
    setCurrentPage(1);
    setSelectedRowKeys([]);
  };

  const updateFilters = (nextFilters: SyncTaskFilters) => {
    setFilters(nextFilters);
    resetPageAndSelection();
  };

  const resetFilters = () => {
    setFilters(createInitialFilters());
    resetPageAndSelection();
  };

  const openSchedule = (tab: SyncScheduleTab) => {
    setScheduleInitialTab(tab);
    setScheduleOpen(true);
  };

  const openLogDrawer = (task?: SyncTaskRow) => {
    setLogTask(task);
    setLogOpen(true);
  };

  const requestManualSync = (task: SyncTaskRow) => {
    const operationGuard = getManualSyncGuard(task);
    if (!operationGuard.allowed || !task.configId) {
      void messageApi.warning(operationGuard.reason);
      return;
    }

    if (task.interfaceKey === "walmartWfsFeeReports") {
      setWfsConfig(task.configId);
      return;
    }
    let reason = `手动触发同步：${task.taskName}`;
    let dates: [string, string] | undefined;
    const isOffsite = task.interfaceKey === "wfsProfitOrder";
    let store = "";
    let revisit = false;
    let mode = isOffsite ? "" : "normal";
    const validScope = () => mode === "promotion" ? Boolean(store && dates)
      : mode === "normal" && !store && !dates && !revisit;
    const refreshScope = () => confirm.update({ okButtonProps: { disabled: !validScope() } });
    const confirm = modalApi.confirm({
      okButtonProps: { disabled: isOffsite },
      title: operationGuard.confirmTitle,
      content: (
        <div>
          <Typography.Paragraph>
            {operationGuard.confirmDescription}
          </Typography.Paragraph>
          <Typography.Paragraph type="secondary">
            任务：{task.taskName}；接口：{task.interfaceName}
          </Typography.Paragraph>
          {isOffsite && <div>
            <Select style={{ width: "100%" }} placeholder="选择任务范围" onChange={v => { mode = v; refreshScope(); }}
              options={[{value:"promotion",label:"单店补采站外推广费（按完整账期）"},{value:"normal",label:"常规同步（所有配置店铺）"}]} />
            <Input placeholder="补采店铺代码，如 CN2501" onChange={e => { store = e.target.value.trim(); refreshScope(); }} />
            <DatePicker.RangePicker onChange={(value, labels) => { dates = value ? labels : undefined; refreshScope(); }} />
            <Checkbox onChange={e => { revisit = e.target.checked; refreshScope(); }}>随原定时任务回查至关账</Checkbox>
            <Typography.Paragraph type="secondary">补采只查所选店铺的完整结算日期，费用变化将触发未关账月份重算。常规同步请留空。</Typography.Paragraph>
          </div>}
          {adReportTasks.has(task.interfaceKey) && (
            <Typography.Paragraph>
              补数日期（洛杉矶，最多 31 天）。留空按配置同步，选择日期只补当前广告类型。
              <DatePicker.RangePicker
                onChange={(value, labels) => { dates = value ? labels : undefined; }}
              />
            </Typography.Paragraph>
          )}
          <Input.TextArea
            defaultValue={reason}
            rows={3}
            maxLength={1000}
            showCount
            onChange={(event) => {
              reason = event.target.value;
            }}
          />
        </div>
      ),
      okText: "确认执行",
      cancelText: "取消",
      onOk: async () => {
        try {
          if (isOffsite && !validScope()) {
            void messageApi.warning("请选择任务范围。单店补采须填店铺和完整账期，常规同步请清空补采条件。");
            return;
          }
          if (dates && !isOffsite) {
            try {
              adBackfillWindow(dates);
            } catch (error) {
              void messageApi.warning((error as Error).message);
              return Promise.reject(error);
            }
          }
          await manualRunMutation.mutateAsync({
            configId: task.configId!,
            reason,
            ...(dates ? { dates } : {}),
            ...(mode === "promotion" ? { offsite: { store, revisit } } : {}),
          });
          void messageApi.success("已创建同步任务");
        } catch (reason_) {
          void messageApi.error(formatSyncTaskOperationError(reason_));
        }
      },
    });
  };

  const requestRetry = (task: SyncTaskRow) => {
    const operationGuard = getRetryGuard(task);
    if (!operationGuard.allowed || !task.latestRunId) {
      void messageApi.warning(operationGuard.reason);
      return;
    }

    const reason = "retry latest failed run from task center";
    modalApi.confirm({
      className: "sync-task__retry-confirm-modal",
      width: 520,
      title: `重试${task.taskName}`,
      icon: null,
      content: (
        <div className="sync-task__retry-confirm">
          <Typography.Paragraph className="sync-task__retry-confirm-main">
            系统将基于最近一次失败记录创建新的重试任务，并交给后台 Worker 执行。
          </Typography.Paragraph>
          <div className="sync-task__retry-confirm-card">
            <div>
              <span>最近状态</span>
              <strong>{task.lastStatus}</strong>
            </div>
            <div>
              <span>错误码</span>
              <strong>{task.errorCode ?? "-"}</strong>
            </div>
            <div>
              <span>run_id</span>
              <strong>
                {task.latestRunId
                  ? `${task.latestRunId.slice(0, 8)}...${task.latestRunId.slice(-4)}`
                  : "-"}
              </strong>
            </div>
            <div>
              <span>任务</span>
              <strong>{task.taskName}</strong>
            </div>
          </div>
          <Typography.Paragraph
            type="secondary"
            className="sync-task__retry-confirm-note"
          >
            确认后只会创建 retry run，不会修改同步配置，不会展示 token、payload
            或原始响应。
          </Typography.Paragraph>
        </div>
      ),
      okText: "确认重试",
      cancelText: "取消",
      okButtonProps: { type: "primary" },
      onOk: async () => {
        try {
          await retryRunMutation.mutateAsync({
            runId: task.latestRunId!,
            reason,
          });
          void messageApi.success("已创建重试任务");
        } catch (reason_) {
          void messageApi.error(formatSyncTaskOperationError(reason_));
        }
      },
    });
  };

  const toggleAutoSync = (task: SyncTaskRow, checked: boolean) => {
    const operationGuard = getAutoSyncGuard(task, checked);
    if (!operationGuard.allowed || !task.configId) {
      if (checked && task.configId && !task.scheduleCron) {
        setConfigTask(task);
      }
      void messageApi.warning(operationGuard.reason);
      return;
    }

    const actionText = checked ? "开启" : "关闭";
    const planText = formatAutoSyncPlan(task);

    modalApi.confirm({
      centered: true,
      icon: null,
      title: null,
      width: 400,
      className: "sync-task__switch-confirm-modal",
      content: (
        <div className="sync-task__switch-confirm">
          <Typography.Title
            level={5}
            className="sync-task__switch-confirm-title"
          >
            {actionText}自动同步
          </Typography.Title>
          <Typography.Paragraph className="sync-task__switch-confirm-desc">
            {checked
              ? "开启后，系统会按当前计划自动执行该任务。"
              : "关闭后，将暂停该任务的自动调度，不影响手动执行与重试。"}
          </Typography.Paragraph>
          <div className="sync-task__switch-confirm-info">
            <div>
              <span>任务</span>
              <strong>{task.taskName}</strong>
            </div>
            <div>
              <span>当前计划</span>
              <strong>{planText}</strong>
            </div>
          </div>
        </div>
      ),
      okText: `确认${actionText}`,
      cancelText: "取消",
      okButtonProps: checked ? undefined : { danger: true },
      onOk: async () => {
        try {
          await updateConfigMutation.mutateAsync({
            configId: task.configId!,
            payload: checked
              ? {
                  is_enabled: true,
                  schedule_enabled: true,
                  schedule_cron: task.scheduleCron,
                  max_attempts: 3,
                }
              : {
                  schedule_enabled: false,
                },
          });
          void messageApi.success(
            checked ? "已开启自动同步" : "已关闭自动同步",
          );
        } catch (reason_) {
          void messageApi.error(formatSyncTaskOperationError(reason_));
        }
      },
    });
  };

  const saveConfig = (task: SyncTaskRow, values: SyncTaskConfigFormValues) => {
    const operationGuard = getSaveConfigGuard(task);
    if (!operationGuard.allowed || !task.configId) {
      void messageApi.warning(operationGuard.reason);
      return;
    }

    const payload = buildConfigPayload(task.interfaceKey, values);
    if (values.autoSync && !payload.schedule_cron) {
      void messageApi.warning(
        "开启自动同步需要选择执行频率；固定时间任务需要选择每天几点执行。",
      );
      return;
    }

    const autoSyncText = payload.schedule_enabled ? "开启" : "关闭";
    const planText = payload.schedule_enabled
      ? formatSyncTaskFrequency(payload.schedule_cron)
      : "未开启";

    modalApi.confirm({
      centered: true,
      icon: null,
      title: null,
      width: 400,
      className: "sync-task__switch-confirm-modal",
      content: (
        <div className="sync-task__switch-confirm">
          <Typography.Title
            level={5}
            className="sync-task__switch-confirm-title"
          >
            保存同步配置
          </Typography.Title>
          <Typography.Paragraph className="sync-task__switch-confirm-desc">
            保存后会更新该任务的同步配置，不会立即执行同步任务。
          </Typography.Paragraph>
          <div className="sync-task__switch-confirm-info">
            <div>
              <span>任务</span>
              <strong>{task.taskName}</strong>
            </div>
            <div>
              <span>自动同步</span>
              <strong>{autoSyncText}</strong>
            </div>
            <div>
              <span>当前计划</span>
              <strong>{planText}</strong>
            </div>
          </div>
        </div>
      ),
      okText: "确认保存",
      cancelText: "取消",
      onOk: async () => {
        try {
          await updateConfigMutation.mutateAsync({
            configId: task.configId!,
            payload,
          });
          setConfigTask(undefined);
          void messageApi.success("同步配置已保存");
        } catch (reason_) {
          void messageApi.error(formatSyncTaskOperationError(reason_));
        }
      },
    });
  };

  const refreshTasks = () => {
    void tasksQuery.refetch();
  };

  const bulkAction = () => {
    const selected = rows.filter((row) => selectedRowKeys.includes(row.id));
    if (selected.length === 0) {
      void messageApi.warning("请先勾选任务");
      return;
    }
    type BulkAction = "enable" | "disable" | "manual" | "retry";
    let action: BulkAction = "disable";
    modalApi.confirm({
      title: "批量任务操作",
      width: 560,
      content: (
        <div>
          <Typography.Paragraph>
            已选择 {selected.length} 项。所有操作均逐项进行后端权限校验并留下审计记录；
            立即同步及失败重试会创建真实 Worker 任务，每次最多 10 项。
          </Typography.Paragraph>
          <Select
            defaultValue="disable"
            style={{ width: "100%" }}
            options={[
              { label: "关闭自动同步", value: "disable" },
              { label: "开启自动同步（要求合法的 Cron）", value: "enable" },
              { label: "立即同步（真实执行，最多 10 项）", value: "manual" },
              { label: "重试失败任务（真实执行，最多 10 项）", value: "retry" },
            ]}
            onChange={(value: BulkAction) => { action = value; }}
          />
        </div>
      ),
      okText: "确认执行所选操作",
      cancelText: "取消",
      onOk: async () => {
        if ((action === "manual" || action === "retry") && selected.length > 10) {
          void messageApi.warning("真实同步和重试每次最多选择 10 个任务，请减少选择数量");
          return;
        }
        if (action === "manual" && selected.some(task => task.interfaceKey === "walmartWfsFeeReports")) {
          void messageApi.warning("WFS 费用报表需要单独选择店铺、类型和账期，请使用该行的立即同步。");
          return;
        }
        const checked = selected.map((task) => ({
          task,
          guard: action === "manual" ? getManualSyncGuard(task)
            : action === "retry" ? getRetryGuard(task)
              : getAutoSyncGuard(task, action === "enable"),
        }));
        const blocked = checked.filter(({ guard }) => !guard.allowed);
        const executable = checked.filter(({ guard }) => guard.allowed);
        if (executable.length === 0) {
          void messageApi.warning(`没有可执行的任务；${blocked.length} 项被权限或配置校验阻止`);
          return;
        }
        let succeeded = 0;
        const failed: string[] = [];
        const failedIds: string[] = blocked.map(({ task }) => task.id);
        for (const { task } of executable) {
          try {
            if (action === "manual") {
              await manualRunMutation.mutateAsync({
                configId: task.configId!,
                reason: `批量手动同步：${task.taskName}`,
              });
            } else if (action === "retry") {
              await retryRunMutation.mutateAsync({
                runId: task.latestRunId!,
                reason: `批量重试失败 Run：${task.taskName}`,
              });
            } else {
              await updateConfigMutation.mutateAsync({
                configId: task.configId!,
                payload: action === "enable"
                  ? { is_enabled: true, schedule_enabled: true, schedule_cron: task.scheduleCron }
                  : { schedule_enabled: false },
              });
            }
            succeeded += 1;
          } catch (error) {
            failedIds.push(task.id);
            failed.push(`${task.taskName}：${formatSyncTaskOperationError(error)}`);
          }
        }
        setSelectedRowKeys(failedIds);
        void tasksQuery.refetch();
        if (failed.length || blocked.length) {
          void modalApi.info({
            title: "批量操作完成（存在未成功项）",
            content: `成功 ${succeeded}，执行失败 ${failed.length}，校验阻止 ${blocked.length}。\n${failed.slice(0, 8).join("\n")}`,
            width: 600,
          });
        } else {
          void messageApi.success(`已完成 ${succeeded} 项批量操作`);
        }
      },
    });
  };

  const [activeTab, setActiveTab] = useState<"tasks" | "anomalies">("tasks");
  return (
    <PageShell page={page}>
      {messageContextHolder}
      {modalContextHolder}
      {wfsConfig && <WfsReportBackfillModal key={wfsConfig} configId={wfsConfig}
        onCancel={() => setWfsConfig(undefined)} onSubmitted={() => {
          setWfsConfig(undefined);
          void messageApi.info("WFS 补拉已提交，请在执行日志查看各份报表的入库进度。");
          refreshTasks();
        }} />}
      <div ref={syncTaskPageRootRef} className="sync-task">
        <section className="sync-task__hero">
          <div className="sync-task__hero-main">
            <div className="sync-task__hero-copy">
              <Typography.Title level={3} className="sync-task__hero-title">
                同步任务管理
              </Typography.Title>
              <Typography.Text
                className="sync-task__hero-description"
                type="secondary"
              >
                集中管理平台、ERP、广告、财务等接口同步任务，支持自动同步、失败重试、日/周计划与日志追踪。
              </Typography.Text>
            </div>
            <Button
              type="primary"
              icon={<CalendarOutlined aria-hidden="true" />}
              onClick={() => openSchedule("day")}
            >
              同步日程
            </Button>
          </div>
        </section>

        <nav aria-label="同步任务页面标签" style={{ display: "flex", gap: 8, marginBottom: 12 }}>
          <Button type={activeTab === "tasks" ? "primary" : "default"}
            onClick={() => setActiveTab("tasks")}>同步任务</Button>
          <Button type={activeTab === "anomalies" ? "primary" : "default"}
            onClick={() => setActiveTab("anomalies")}>异常中心</Button>
        </nav>
        {activeTab === "anomalies" ? <SyncTaskAnomalyCenter canHandle={permissions.includes("*") || permissions.includes("action:data-center:task-center:handle-anomaly")} /> : <section className="sync-task__card">
          <div className="sync-task__card-head">
            <div>
              <span className="sync-task__card-title">任务总控</span>
              <span className="sync-task__card-sub">
                按任务配置维度管理同步状态
              </span>
            </div>
          </div>
          <SyncTaskToolbar
            filters={filters}
            modules={syncTaskModules}
            statuses={syncTaskStatuses}
            onChange={updateFilters}
            onReset={resetFilters}
            onRefresh={refreshTasks}
          />
          {tasksQuery.isPending && (
            <span className="sync-task__loading" role="status">
              <Spin size="small" />
              <span>正在加载同步任务</span>
            </span>
          )}
          <SyncTaskSummaryCards rows={filteredRows} />
          <SyncTaskTable
            rows={filteredRows}
            columnWidths={columnWidths}
            selectedRowKeys={selectedRowKeys}
            currentPage={currentPage}
            pageSize={pageSize}
            onCurrentPageChange={setCurrentPage}
            onColumnWidthChange={(key, width) =>
              setColumnWidths((current) => ({
                ...current,
                [key]: width,
              }))
            }
            onPageSizeChange={(nextPageSize) => {
              setPageSize(nextPageSize);
              resetPageAndSelection();
            }}
            onSelectionChange={setSelectedRowKeys}
            onOpenConfig={setConfigTask}
            onOpenLog={openLogDrawer}
            onRequestSync={requestManualSync}
            onRequestRetry={requestRetry}
            onToggleAutoSync={toggleAutoSync}
            onBulkAction={bulkAction}
          />
        </section>}
      </div>

      <SyncTaskConfigDrawer
        open={Boolean(configTask)}
        task={configTask}
        modules={syncTaskModules}
        onClose={() => setConfigTask(undefined)}
        onSave={saveConfig}
      />
      <SyncTaskLogDrawer
        open={logOpen}
        task={logTask}
        logs={logs}
        todayTotals={logTask
          ? { success: logTask.todaySuccess, failed: logTask.todayFailed, runs: logTask.todayRuns ?? 0 }
          : { success: rows.reduce((sum, row) => sum + row.todaySuccess, 0),
              failed: rows.reduce((sum, row) => sum + row.todayFailed, 0),
              runs: rows.reduce((sum, row) => sum + (row.todayRuns ?? 0), 0) }}
        onClose={() => setLogOpen(false)}
      />
      <SyncTaskScheduleDrawer
        open={scheduleOpen}
        initialTab={scheduleInitialTab}
        dayItems={scheduleViews.day}
        weekItems={scheduleViews.week}
        weeklyItems={scheduleViews.weekly}
        truncated={scheduleViews.dayTruncated}
        unsupportedCount={scheduleViews.unsupported.length}
        onClose={() => setScheduleOpen(false)}
        onOpenGlobalLog={() => {
          setScheduleOpen(false);
          openLogDrawer(undefined);
        }}
      />
    </PageShell>
  );
}

export default SyncTaskPage;
