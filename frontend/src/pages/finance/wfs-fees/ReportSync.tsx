/**
 * WFS 费用报表自动拉取（WF-2，Rocky 2026-12-13）：「立即拉取」按钮、页面提示条、拉取记录抽屉。
 * - 一键全拉：不选店、不选期；确认框写店数和报表类型；今天已经拉过的跳过（后端按排期规则算，页面只显示）。
 * - 点确认 = 在任务中心那条同步上建一次手动运行；报表生成要一段时间，系统接着看，生成好自动导入。
 * - 提示条：店铺公共网关未就绪、近 7 天拉取失败、最近一次运行失败。
 * 全部读写 /api/finance/wfs-fees/report-sync，页面不调沃尔玛。
 */
import { Alert, Button, Drawer, Modal, Select, Space, Table, Tag, Tooltip, Typography, message } from "antd";
import { useState } from "react";
import {
  JOB_STATUS_TEXT, REPORT_TYPE_TEXT, jobErrorText, pullBlockedReason, reportTypeTotal as total, startReportSync, useReportJobs, wfsErrorText,
  type ApiReportJob, type ApiReportSyncStatus, type ApiTypeCount, type JobStatus, type ReportType,
} from "./wfsFeesApi";

const cancelled = (j: ApiReportJob) => j.status === "failed" && j.error_code === "WFS_REPORT_CANCELLED_BY_USER";
const NOT_ENROLLED_CODE = "WFS_REVIEW_SELLER_NOT_ENROLLED";
const NOT_ENROLLED_TEXT = "该店铺尚未开通评论加速器，满 7 天后系统将按排期自动复查。";
/** 仅逐店采集记录三项同时命中时按「未开通」展示；PullAlerts 的 last_run 是整次运行摘要，不按单个码推断。 */
const reviewNotEnrolled = (j: ApiReportJob) =>
  j.report_type === "REVIEW_ACCELERATOR" && j.status === "empty" && j.error_code === NOT_ENROLLED_CODE;
const JOB_COLOR: Record<JobStatus, string> = { queued: "default", submitted: "processing", imported: "green", empty: "default", failed: "red", pii_blocked: "red" };
const ORIGIN_TEXT: Record<string, string> = { schedule: "定时", manual: "手动" };
const time = (value: string | null | undefined) => (value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—");
const countsText = (items: ApiTypeCount[]) => items.map((c) => `${REPORT_TYPE_TEXT[c.report_type] ?? c.report_type} ${c.count} 份`).join("、");
const PULL_SCOPE = "任务中心「沃尔玛 WFS 费用报表自动拉取」会处理所有可运行店铺，不受当前店铺和账期筛选影响。指定店铺或历史日期请用「指定补拉」。";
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
      void messageApi.success(result.started ? (status?.schedule_enabled ? "已开始拉取，报表生成好会自动导入" : "已提交本轮拉取，定时未开启，请稍后查看拉取记录") : "已经在拉取中，这次没有重复开");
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
      <Tooltip title={blocked ? blocked + "。" + PULL_SCOPE : PULL_SCOPE}>
        <Button loading={Boolean(status?.running)} disabled={Boolean(blocked) && !status?.running} onClick={() => setOpen(true)}>
          {status?.running ? "拉取中" : "立即拉取"}
        </Button>
      </Tooltip>
      <Modal open={open} title="立即拉取 WFS 费用报表" okText="开始拉取" cancelText="取消" confirmLoading={busy}
        onOk={() => void submit()} onCancel={() => setOpen(false)} destroyOnHidden>
        {status && (
          <Space direction="vertical" size={4}>
            <Typography.Text strong>{PULL_SCOPE}</Typography.Text>
            {status.planned.length > 0 && (
              <Typography.Text>
                将拉取 <b>{status.stores.length}</b> 家店（{status.stores.join("、")}）：{countsText(status.planned)}。
              </Typography.Text>
            )}
            {status.unfinished > 0 && <Typography.Text>继续推进 <b>{status.unfinished}</b> 个未完成的任务。</Typography.Text>}
            {status.skipped_today.length > 0 && (
              <Typography.Text type="secondary">今天已排过的 {total(status.skipped_today)} 份跳过（{countsText(status.skipped_today)}）。</Typography.Text>
            )}
            <Typography.Text type="secondary">结算报表默认拉截至昨天的 45 天（导入按 Reference 去重，不会多出行）；仓储费按洛杉矶时间补拉最近 45 天内结束的完整周（周六至周五），跳过已入库、在途和待核日期。正式账单到达后自动对账。</Typography.Text>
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
  const notes = [
    !status.schedule_enabled && status.unfinished > 0 && `还有 ${status.unfinished} 个任务没完成`,
    status.not_ready.length > 0 && `店铺公共网关未就绪：${status.not_ready.map(n=>n.store_code).join("、")}`,
    status.failed_7d > 0 && `近 7 天 ${status.failed_7d} 份报表拉取失败`,
    status.last_run?.status === "failed" && "最近一次拉取运行失败",
    !status.schedule_enabled && status.unfinished > 0 && SCHEDULE_OFF_TEXT,
  ].filter(Boolean);
  if (!notes.length) return null;
  const detail = [...notes, ...status.not_ready.map((n) => `${n.store_code}（${time(n.since)} 起）每 15 分钟重试`),
    status.last_run?.status === "failed" && jobErrorText(status.last_run.error_code),
  ].filter(Boolean).join(" · ");
  return <div className="fin-wfs__notice">
    <Tooltip title={detail}><span>{notes.map((note,i)=><span key={String(note)}>{i ? " · " : ""}{note}</span>)}</span></Tooltip>
    <Button type="link" size="small" onClick={() => onOpenRecords(status.failed_7d ? ["failed","pii_blocked"] : undefined)}>看拉取记录</Button>
  </div>;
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
            { title: "状态", width: 120, render: (_, j) => cancelled(j) ? <Tag bordered={false}>已取消</Tag> : reviewNotEnrolled(j) ? <Tag color="warning" bordered={false}>未开通</Tag> : <Tag color={JOB_COLOR[j.status] ?? "default"} bordered={false}>{JOB_STATUS_TEXT[j.status] ?? j.status}</Tag> },
            { title: "说明", width: 280, render: (_, j) => {
              const text = [cancelled(j) ? "已手动取消，可在任务中心按原范围重新预览" : reviewNotEnrolled(j) ? NOT_ENROLLED_TEXT : jobErrorText(j.error_code), ...j.warnings].filter(Boolean).join("；");
              return text ? <Tooltip title={reviewNotEnrolled(j) ? undefined : (j.error_code ?? undefined)}><Typography.Text type={!cancelled(j) && (j.status === "failed" || j.status === "pii_blocked") ? "danger" : "secondary"}>{text}</Typography.Text></Tooltip> : "—";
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
