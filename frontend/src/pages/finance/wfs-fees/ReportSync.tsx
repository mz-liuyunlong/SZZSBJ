/**
 * WFS 费用报表自动拉取（WF-2，Rocky 2026-12-13）：「立即拉取」按钮、页面提示条、拉取记录抽屉。
 * - 一键全拉：不选店、不选期；确认框写店数和报表类型；今天已经拉过的跳过（后端按排期规则算，页面只显示）。
 * - 点确认 = 在任务中心那条同步上建一次手动运行；报表生成要一段时间，系统接着看，生成好自动导入。
 * - 提示条：店铺子服务器线路未就绪、近 7 天拉取失败、最近一次运行失败。
 * 全部读写 /api/finance/wfs-fees/report-sync，页面不调沃尔玛。
 */
import { Alert, Button, Drawer, Modal, Select, Space, Table, Tag, Tooltip, Typography, message } from "antd";
import { useState, type ReactNode } from "react";
import {
  JOB_STATUS_TEXT, REPORT_TYPE_TEXT, jobErrorText, pullBlockedReason, reportTypeTotal as total, startReportSync, useReportJobs, wfsErrorText,
  type ApiReportJob, type ApiReportSyncStatus, type ApiTypeCount, type JobStatus, type ReportType,
} from "./wfsFeesApi";

const cancelled = (j: ApiReportJob) => j.status === "failed" && j.error_code === "WFS_REPORT_CANCELLED_BY_USER";
const JOB_COLOR: Record<JobStatus, string> = { queued: "default", submitted: "processing", imported: "green", empty: "default", failed: "red", pii_blocked: "red" };
const ORIGIN_TEXT: Record<string, string> = { schedule: "定时", manual: "手动" };
const time = (value: string | null | undefined) => (value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—");
const countsText = (items: ApiTypeCount[]) => items.map((c) => `${REPORT_TYPE_TEXT[c.report_type] ?? c.report_type} ${c.count} 份`).join("、");
const SCHEDULE_OFF_TEXT = "任务中心的定向补拉会自动跟进，无需重复提交。本页全店拉取未开定时，请隔几分钟再点以推进。";

export function PullButton({ status, onDone }: { status: ApiReportSyncStatus | undefined; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [messageApi, holder] = message.useMessage();
  const blocked = pullBlockedReason(status);
  const submit = async () => {
    setBusy(true);
    try {
      const result = await startReportSync();
      void messageApi.success(result.started ? "已开始拉取，报表生成好会自动导入" : "已经在拉取中，这次没有重复开");
      setOpen(false);
      onDone();
    } catch (error) {
      void messageApi.error(wfsErrorText(error));
      onDone();
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      {holder}
      <Tooltip title={blocked ?? "拉所有能拉的店、今天该有的报表（今天拉过的跳过）"}>
        <Button loading={Boolean(status?.running)} disabled={Boolean(blocked) && !status?.running} onClick={() => setOpen(true)}>
          {status?.running ? "拉取中" : "立即拉取"}
        </Button>
      </Tooltip>
      <Modal open={open} title="立即拉取 WFS 费用报表" okText="开始拉取" cancelText="取消" confirmLoading={busy}
        onOk={() => void submit()} onCancel={() => setOpen(false)} destroyOnHidden>
        {status && (
          <Space direction="vertical" size={4}>
            {status.planned.length > 0 && (
              <Typography.Text>
                将拉取 <b>{status.stores.length}</b> 家店（{status.stores.join("、")}）：{countsText(status.planned)}。
              </Typography.Text>
            )}
            {status.unfinished > 0 && <Typography.Text>继续推进 <b>{status.unfinished}</b> 个未完成的任务。</Typography.Text>}
            {status.skipped_today.length > 0 && (
              <Typography.Text type="secondary">今天已排过的 {total(status.skipped_today)} 份跳过（{countsText(status.skipped_today)}）。</Typography.Text>
            )}
            <Typography.Text type="secondary">结算报表拉最近 45 天（导入按 Reference 去重，不会多出行）；仓储费按各店已结束的结算账期补拉，跳过已覆盖、处理中和重叠的账期。</Typography.Text>
            {status.schedule_enabled
              ? <Typography.Text type="secondary">点一次，系统自动完成：沃尔玛生成报表要一段时间，系统会接着看，生成好自动导入，不用一直点。</Typography.Text>
              : <Typography.Text type="warning">{SCHEDULE_OFF_TEXT}</Typography.Text>}
          </Space>
        )}
      </Modal>
    </>
  );
}

export function PullAlerts({ status, onOpenRecords }: { status: ApiReportSyncStatus | undefined; onOpenRecords: (status?: JobStatus[]) => void }) {
  if (!status) return null;
  const alerts: ReactNode[] = [];
  if (!status.schedule_enabled && status.unfinished > 0) {
    alerts.push(<Alert key="schedule" type="info" showIcon className="fin-wfs__checks" message={`还有 ${status.unfinished} 个任务没完成`} description={SCHEDULE_OFF_TEXT} />);
  }
  if (status.not_ready.length) {
    alerts.push(
      <Alert key="route" type="warning" showIcon className="fin-wfs__checks"
        message={`店铺子服务器线路未就绪：${status.not_ready.map((n) => `${n.store_code}（${time(n.since)} 起）`).join("、")}`}
        description="这些店的报表每 15 分钟自动重试，不计失败；超过 1 小时任务中心会标红，请找运维看子服务器。" />,
    );
  }
  if (status.failed_7d > 0) {
    alerts.push(
      <Alert key="failed" type="error" showIcon className="fin-wfs__checks"
        message={<span>近 7 天有 <b>{status.failed_7d}</b> 份报表拉取失败<Button type="link" size="small" onClick={() => onOpenRecords(["failed", "pii_blocked"])}>看拉取记录</Button></span>}
        description="失败的结算报表第二天会自动重排；仓储费天数不符、疑似个人信息的要人看。" />,
    );
  }
  const last = status.last_run;
  if (last && last.status === "failed") {
    alerts.push(
      <Alert key="run" type="warning" showIcon className="fin-wfs__checks"
        message={`最近一次拉取运行失败（${time(last.finished_at)}）：${jobErrorText(last.error_code) || "原因见任务中心"}`} />,
    );
  }
  return alerts.length ? <>{alerts}</> : null;
}

const STATUS_OPTIONS = (Object.keys(JOB_STATUS_TEXT) as JobStatus[]).map((value) => ({ value, label: JOB_STATUS_TEXT[value] }));
const TYPE_OPTIONS = (Object.keys(REPORT_TYPE_TEXT) as ReportType[]).map((value) => ({ value, label: REPORT_TYPE_TEXT[value] }));

export function PullRecordsDrawer({ open, initialStatus, stores = [], onClose }: { open: boolean; initialStatus?: JobStatus[]; stores?: string[]; onClose: () => void }) {
  const [statuses, setStatuses] = useState<JobStatus[]>(initialStatus ?? []);
  const [storeCodes, setStoreCodes] = useState<string[]>([]);
  const [types, setTypes] = useState<ReportType[]>([]);
  const [page, setPage] = useState({ page: 1, page_size: 20 });
  const jobs = useReportJobs({ store_code: storeCodes.join(",") || undefined, status: statuses.join(",") || undefined, report_type: types.join(",") || undefined, ...page }, open);
  return (
    <Drawer open={open} width={1080} title="拉取记录" onClose={onClose} destroyOnHidden>
      <Space style={{ marginBottom: 12 }}>
        <Select<string[]> mode="multiple" allowClear placeholder="店铺" aria-label="店铺" style={{ minWidth: 160 }} options={stores.map((code) => ({ value: code, label: code }))} value={storeCodes}
          onChange={(value) => { setStoreCodes(value); setPage((c) => ({ ...c, page: 1 })); }} />
        <Select<JobStatus[]> mode="multiple" allowClear placeholder="状态" aria-label="状态" style={{ minWidth: 200 }} options={STATUS_OPTIONS} value={statuses}
          onChange={(value) => { setStatuses(value); setPage((c) => ({ ...c, page: 1 })); }} />
        <Select<ReportType[]> mode="multiple" allowClear placeholder="报表类型" aria-label="报表类型" style={{ minWidth: 200 }} options={TYPE_OPTIONS} value={types}
          onChange={(value) => { setTypes(value); setPage((c) => ({ ...c, page: 1 })); }} />
      </Space>
      {jobs.error ? <Alert type="error" showIcon message={wfsErrorText(jobs.error)} /> : (
        <Table<ApiReportJob> size="small" bordered rowKey="id" loading={jobs.isPending} dataSource={jobs.data?.items ?? []} scroll={{ x: 1000 }}
          pagination={{ current: page.page, pageSize: page.page_size, total: jobs.data?.total ?? 0, showSizeChanger: true, onChange: (p, size) => setPage({ page: size === page.page_size ? p : 1, page_size: size }) }}
          columns={[
            { title: "店铺", dataIndex: "store_code", width: 80 },
            { title: "报表", width: 100, render: (_, j) => REPORT_TYPE_TEXT[j.report_type] ?? j.report_type },
            { title: "日期范围", width: 190, render: (_, j) => `${j.period_start} ~ ${j.period_end}` },
            { title: "状态", width: 120, render: (_, j) => cancelled(j) ? <Tag bordered={false}>已取消</Tag> : <Tag color={JOB_COLOR[j.status] ?? "default"} bordered={false}>{JOB_STATUS_TEXT[j.status] ?? j.status}</Tag> },
            { title: "说明", width: 280, render: (_, j) => {
              const text = [cancelled(j) ? "已手动取消，可在任务中心按原范围重新预览" : jobErrorText(j.error_code), ...j.warnings].filter(Boolean).join("；");
              return text ? <Tooltip title={j.error_code ?? undefined}><Typography.Text type={!cancelled(j) && (j.status === "failed" || j.status === "pii_blocked") ? "danger" : "secondary"}>{text}</Typography.Text></Tooltip> : "—";
            } },
            { title: "发起", width: 120, render: (_, j) => (j.origin === "manual"
              ? <Tooltip title={`用户编号 ${j.requested_by}`}>{j.requested_by_name ? `手动 · ${j.requested_by_name}` : "手动"}</Tooltip>
              : ORIGIN_TEXT[j.origin] ?? j.origin) },
            { title: "建立时间", width: 150, render: (_, j) => time(j.created_at) },
            { title: "完成时间", width: 150, render: (_, j) => time(j.finished_at) },
          ]} />
      )}
    </Drawer>
  );
}
