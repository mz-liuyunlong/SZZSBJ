/** 打包费审核页（国内仓下独立页，Rocky 2026-11-05）：给中台核对审核。版式同仓库打包：筛选 → 统计卡 → 操作栏 → 表格。
 * 只改「审核后金额」（包材费 / 人工费）和备注，必须写原因；装箱数据由仓库在仓库打包里直接改，单价去耗材清单改。
 * 没通过的单仓库可直接改装箱、费用自动重算；审核通过后金额冻结、装箱不能再改（Rocky 2026-11-05 取消「退回」）。每次操作都留记录。 */
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import { Alert, Button, Card, DatePicker, Descriptions, Empty, Form, Input, InputNumber, Modal, Pagination, Select, Space, Table, Tag, Tooltip, Typography, message } from "antd";
import type { ColumnsType } from "antd/es/table";
import zhCN from "antd/es/date-picker/locale/zh_CN";
import dayjs from "dayjs";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { BackendRequestError } from "@/api/backendApi";
import CommittedSearch from "@/components/report-table/CommittedSearch";
import ManagementStatCards, { type ManagementStatCardItem, type ManagementStatTone } from "@/components/report-table/ManagementStatCards";
import ReportTableShell, { ReportTableSelectionBar } from "@/components/report-table/ReportTableShell";
import ResetButton from "@/components/report-table/ResetButton";
import { MoneyCell, StatusTagCell } from "@/components/report-table/cells";
import { usePageStateCache } from "@/shared/page-state/pageStateCache";
import PackingFeeHistory from "./PackingFeeHistory";
import { yuan } from "./packingMaterialsApi";
import { getWarehouseOptions, warehouseError } from "./packingWarehouseApi";
import { feeBlockedShort, feeBlockedText, feeStateLabel, listFees, usePackingFees, type FeeAmounts, type FeeApproveResult, type FeeFilters, type FeeFlag, type FeeLine, type FeeRow, type FeeState } from "./packingFeeApi";

interface Props { scope: string }
const initialFilters = (): FeeFilters => ({ month: dayjs().format("YYYY-MM"), keyword: "" });
const stateColor = { pending: "processing", approved: "success" } as const;

const errorText = (error: unknown) => {
  if (error instanceof BackendRequestError && error.status === 403) return "没有这个操作的权限（查看 / 修改 / 审核打包费分开授权）";
  if (error instanceof BackendRequestError && error.status === 409) return "这张单刚被改过（装箱、审核或金额），请刷新后再操作";
  if (error instanceof BackendRequestError && error.status === 422) return "请检查金额和原因（原因至少 2 个字）";
  return warehouseError(error);
};

type CardKey = "all" | FeeState | FeeFlag;
const activeCard = (f: FeeFilters): CardKey => f.state ?? f.flag ?? "all";
const money = (v: string | null | undefined) => <MoneyCell value={v === null || v === undefined ? null : Number(v)} currency="¥" />;

function amountCell(a: FeeAmounts, row: FeeRow, reviewed: boolean) {
  if (a.total === null) return <Tag color="gold">待定价</Tag>;
  const tag = reviewed
    ? row.adjusted ? <Tag color="orange">已调整</Tag> : null
    : row.frozen ? <Tag color="success">已冻结</Tag> : row.labor_estimated ? <Tag color="warning">预估</Tag> : null;
  return <div className="domestic-packing__fee-amount">
    <span>{money(a.total)}{tag}</span>
    <Typography.Text type="secondary">包材 {yuan(a.material_fee)} · 人工 {yuan(a.labor_fee)}</Typography.Text>
  </div>;
}

const lineColumns: ColumnsType<FeeLine> = [
  { title: "行", dataIndex: "line_no", width: 50 },
  { title: "包装", width: 160, render: (_, l) => l.packaging_mode === "replaced" ? `换箱 ${l.carton_spec ?? l.size}` : `原箱 ${l.size}` },
  { title: "箱数 × 每箱件数", width: 130, render: (_, l) => `${l.boxes} × ${l.units_per_box}` },
  { title: "纸箱费", width: 160, render: (_, l) => l.packaging_mode === "replaced" ? `${yuan(l.carton_price, 4)} × ${l.boxes} 箱` : "原箱不收" },
  { title: "快递袋", render: (_, l) => l.bag_spec ? `${l.bag_spec} · ${yuan(l.bag_price, 4)} × ${l.bags_per_box} 袋/箱 × ${l.boxes} 箱` : "不用" },
  { title: "本行包材费", dataIndex: "material_fee", width: 110, render: (v: string | null) => v === null ? <Tag color="gold">待定价</Tag> : money(v) },
];

export default function PackingFeePanel({ scope }: Props) {
  const key = `domestic-packing-fees:${scope}`;
  const [filters, setFilters] = usePageStateCache<FeeFilters>(`${key}:filters`, initialFilters);
  const [pagination, setPagination] = usePageStateCache(`${key}:pagination`, { page: 1, pageSize: 50 });
  const [selected, setSelected] = useState<FeeRow[]>([]);
  const [editing, setEditing] = useState<FeeRow>();
  const [history, setHistory] = useState<FeeRow>();
  const [exporting, setExporting] = useState(false);
  const [form] = Form.useForm<{ adjusted_material_fee?: number | null; adjusted_labor_fee?: number | null; note?: string; reason?: string }>();
  const [messages, context] = message.useMessage();
  const api = usePackingFees(filters, pagination.page, pagination.pageSize, scope);
  const stores = useQuery({ queryKey: ["domestic-packing-warehouse", scope, "options"], queryFn: ({ signal }) => getWarehouseOptions(signal) });
  const storeOptions = stores.data?.data.stores ?? [];
  const data = api.list.data?.data;
  const summary = data?.summary;
  const commit = (next: FeeFilters) => { setFilters(next); setPagination({ ...pagination, page: 1 }); setSelected([]); };

  const approve = async (rows: FeeRow[]) => {
    try {
      const result = (await api.write.mutateAsync({ kind: "approve", items: rows.map((r) => ({ order_id: r.order_id, box_set_version: r.box_set_version })) })).data as FeeApproveResult;
      setSelected([]);
      if (result.skipped.length) {
        const pk = (id: string) => rows.find((r) => r.order_id === id)?.pk ?? id;
        void messages.warning(<>通过 {result.approved.length} 张，{result.skipped.length} 张没通过：{result.skipped.map((s) => `${pk(s.order_id)}（${feeBlockedText(s.reason)}）`).join("；")}</>, 8);
      } else void messages.success(`已审核通过 ${result.approved.length} 张，金额已冻结`);
    } catch (error) { void messages.error(errorText(error)); }
  };
  const saveEdit = async () => {
    if (!editing) return;
    const v = await form.validateFields();
    try {
      await api.write.mutateAsync({ kind: "edit", id: editing.order_id, body: { box_set_version: editing.box_set_version, adjusted_material_fee: v.adjusted_material_fee ?? null, adjusted_labor_fee: v.adjusted_labor_fee ?? null, note: v.note?.trim() || null, reason: v.reason!.trim() } });
      void messages.success("已保存，修改已留记录"); setEditing(undefined);
    } catch (error) { void messages.error(error instanceof BackendRequestError && error.status === 409 ? "内容没有变化，或这张单刚被改过，请刷新" : errorText(error)); }
  };
  const exportCsv = async () => {
    setExporting(true);
    try {
      const rows: FeeRow[] = [];
      for (let page = 1; ; page += 1) {
        const result = (await listFees(filters, page, 200)).data; rows.push(...result.items);
        if (rows.length >= result.total || !result.items.length) break;
      }
      const head = ["打包单", "SKU", "品名", "店铺", "完成日期", "箱数", "件数", "系统包材费", "系统人工费", "系统合计", "审核后包材费", "审核后人工费", "审核后合计", "是否调整", "调整原因", "状态", "审核人", "审核时间", "备注"];
      const cell = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
      const body = rows.map((r) => [r.pk, r.sku, r.product_name, r.store_name, r.completed_date, r.boxes, r.packed_units, r.system.material_fee, r.system.labor_fee, r.system.total, r.reviewed.material_fee, r.reviewed.labor_fee, r.reviewed.total, r.adjusted ? "是" : "否", r.adjust_reason, feeStateLabel[r.state], r.reviewed_by, r.reviewed_at ? dayjs(r.reviewed_at).format("YYYY-MM-DD HH:mm") : "", r.note].map(cell).join(","));
      const blob = new Blob(["﻿" + [head.map(cell).join(","), ...body].join("\r\n")], { type: "text/csv;charset=utf-8" });
      const link = document.createElement("a"); link.href = URL.createObjectURL(blob); link.download = `打包费_${filters.month}.csv`; link.click(); URL.revokeObjectURL(link.href);
    } catch (error) { void messages.error(errorText(error)); } finally { setExporting(false); }
  };

  const openEdit = (r: FeeRow) => {
    form.setFieldsValue({ adjusted_material_fee: r.adjusted_material_fee === null ? null : Number(r.adjusted_material_fee), adjusted_labor_fee: r.adjusted_labor_fee === null ? null : Number(r.adjusted_labor_fee), note: r.note ?? undefined, reason: undefined });
    setEditing(r);
  };
  const columns: ProColumns<FeeRow>[] = [
    { title: "打包单", dataIndex: "pk", fixed: "left", width: 130 },
    { title: "SKU / 品名", width: 170, render: (_, r) => <div className="domestic-packing__fee-amount"><span>{r.sku}</span><Typography.Text type="secondary" ellipsis={{ tooltip: r.product_name }}>{r.product_name ?? "—"}</Typography.Text></div> },
    { title: "店铺", width: 130, render: (_, r) => r.store_name ?? r.store_id ?? "—" },
    { title: "完成日期", dataIndex: "completed_date", width: 100 },
    { title: "箱数 / 件数", width: 100, render: (_, r) => `${r.boxes} 箱 / ${r.packed_units} 件` },
    { title: "人工单价", width: 120, render: (_, r) => r.labor_unit_price === null ? <Tag color="gold">未设</Tag> : <Tooltip title={r.labor_estimated ? `${filters.month} 还没填打包单价，暂按 ${r.labor_rate_month} 的单价预估` : `${r.labor_rate_month} 实际单价`}>
      <div className="domestic-packing__fee-amount"><span>{yuan(r.labor_unit_price, 4)}/件</span>{r.labor_estimated && <Typography.Text type="warning">预估（{r.labor_rate_month}）</Typography.Text>}</div></Tooltip> },
    { title: "系统金额", width: 170, render: (_, r) => amountCell(r.system, r, false) },
    { title: "审核后金额", width: 170, render: (_, r) => <Tooltip title={r.adjusted ? `调整原因：${r.adjust_reason ?? "—"}` : "没改过，沿用系统金额"}>{amountCell(r.reviewed, r, true)}</Tooltip> },
    { title: "状态", width: 150, render: (_, r) => <div className="domestic-packing__fee-amount">
      <span><StatusTagCell label={feeStateLabel[r.state]} color={stateColor[r.state]} />{r.stale && <Tooltip title="仓库在审核或修改后改过装箱，之前的修改作废，按新装箱重新审核"><Tag color="warning">装箱已改</Tag></Tooltip>}</span>
      {r.reviewed_by && <Typography.Text type="secondary">{r.reviewed_by} · {dayjs(r.reviewed_at).format("MM-DD HH:mm")}</Typography.Text>}
    </div> },
    { title: "备注", dataIndex: "note", width: 140, ellipsis: true, render: (_, r) => r.note ?? "—" },
    { title: "操作", key: "actions", fixed: "right", width: 230, render: (_, r) => {
      return <div className="domestic-packing__fee-actions">
        <Space size={4}>
          {data?.can_review && r.state !== "approved" && <Button size="small" type="primary" disabled={!r.can_approve || api.write.isPending} onClick={() => void approve([r])}>通过</Button>}
          {data?.can_edit && r.state !== "approved" && <Button size="small" onClick={() => openEdit(r)}>修改</Button>}
          <Button size="small" type="link" onClick={() => setHistory(r)}>修改记录</Button>
        </Space>
        {data?.can_review && r.state !== "approved" && !r.can_approve && <Typography.Text type="warning" className="domestic-packing__fee-blocked">{feeBlockedShort(r.approve_blocked)}</Typography.Text>}
      </div>;
    } },
  ];
  // 版式同仓库打包：4 张可点的统计卡，点中即筛选，再点一次取消
  const cards: ManagementStatCardItem<CardKey>[] = ([
    ["pending", "待审核", summary?.pending, `${filters.month} 共 ${summary?.orders ?? "—"} 张，还没审核通过`, "normal"],
    ["approved", "已审核", summary?.approved, "金额已冻结，装箱不能再改", "success"],
    ["estimated", "单价预估", summary?.estimated_blocked, "本月打包单价未填，暂不能通过", "warning"],
    ["unpriced", "待定价", summary?.unpriced, "有耗材未设单价", "warning"],
  ] as [CardKey, string, number | undefined, string, ManagementStatTone][]).map(([k, title, value, subtitle, tone]) => ({
    key: k, title, subtitle, value: value ?? "—", unit: "张", tone, layout: "leading", icon: <span className="management-stat-card__mark">{title[0]}</span>,
  }));
  const pickCard = (picked: CardKey) => { const k = picked === activeCard(filters) ? "all" : picked; commit({ ...filters, state: ["pending", "approved"].includes(k) ? k as FeeState : undefined, flag: ["unpriced", "adjusted", "estimated"].includes(k) ? k as FeeFlag : undefined }); };

  return <section className="domestic-packing domestic-packing__fees" aria-label="打包费审核内容">{context}
    <Card size="small" className="domestic-board__toolbar-card"><div className="domestic-board__toolbar domestic-packing__toolbar" role="search" aria-label="打包费筛选">
      <label className="domestic-packing__approved-range"><Typography.Text type="secondary">打包完成月份</Typography.Text>
        <DatePicker picker="month" aria-label="打包完成月份" locale={zhCN} allowClear={false} value={dayjs(`${filters.month}-01`)} onChange={(d) => d && commit({ ...filters, month: d.format("YYYY-MM") })} /></label>
      <Select aria-label="打包费店铺" placeholder="全部店铺" allowClear showSearch optionFilterProp="label" className="domestic-board__facet" value={filters.storeId} options={storeOptions} loading={stores.isFetching} onChange={(storeId) => commit({ ...filters, storeId })} />
      <CommittedSearch key={filters.keyword} className="domestic-board__search" typeAriaLabel="打包费搜索类型" typeValue="all" typeOptions={[{ value: "all", label: "单号" }]}
        inputAriaLabel="搜索打包费" inputValue={filters.keyword} inputPlaceholder="打包单 / SKU / 品名" searchAriaLabel="搜索打包费单"
        onCommit={({ keyword }) => commit({ ...filters, keyword: keyword.trim() })} />
      <ResetButton aria-label="重置打包费筛选" onClick={() => commit(initialFilters())} />
    </div></Card>
    {api.list.error && <Alert type="error" showIcon message={errorText(api.list.error)} action={<Button onClick={() => void api.refresh()}>重试</Button>} />}
    <ManagementStatCards<CardKey> ariaLabel="打包费统计" className="domestic-board__summary" cards={cards} activeKey={activeCard(filters)} onCardClick={pickCard} />
    {!!summary?.estimated_blocked && <Alert type="warning" showIcon message={`${summary.estimated_blocked} 张单的打包单价是预估（${filters.month} 还没填打包单价，暂按上个有单价的月份算），这些单不能直接「通过」。`}
      description="二选一：维护人在「仓库打包 → 耗材清单 → 打包单价」填本月单价，填完自动可通过；或审核人点「修改」把审核后人工费改成确定金额（需写原因）。" />}
    <div className="domestic-packing__summary domestic-packing__fee-bar">
      <Typography.Text>系统金额合计 <b>{money(summary?.system_total)}</b>{"\u3000"}审核后金额合计 <b>{money(summary?.reviewed_total)}</b></Typography.Text>
      <Typography.Text type="secondary">只算打包完成在所选月份、按新格式装箱的单；系统金额实时计算，审核通过后冻结；合计不含待定价的单。</Typography.Text>
      <Space className="domestic-packing__fee-bar-actions">
        {data && !data.can_edit && !data.can_review && <Typography.Text type="secondary">只读：修改、审核打包费需要单独授权</Typography.Text>}
        <Button onClick={() => void api.refresh()}>刷新</Button>
        <Button loading={exporting} onClick={() => void exportCsv()}>导出本月明细</Button>
      </Space>
    </div>
    <div className="domestic-board__table-wrap"><ReportTableShell label="打包费表格">
      <ProTable<FeeRow> rowKey="order_id" search={false} options={false} toolBarRender={false} tableAlertRender={false} size="small" bordered columns={columns} dataSource={data?.items ?? []} loading={api.list.isFetching}
        scroll={{ x: 1610, y: "100%" }} pagination={false}
        rowSelection={data?.can_review ? { selectedRowKeys: selected.map((r) => r.order_id), onChange: (_, rows) => setSelected(rows), getCheckboxProps: (r) => ({ disabled: !r.can_approve }) } : undefined}
        expandable={{ expandedRowRender: (r) => <Table<FeeLine> className="domestic-packing__fee-lines" size="small" rowKey="line_no" pagination={false} columns={lineColumns} dataSource={r.lines} />, rowExpandable: (r) => r.lines.length > 0 }}
        footer={data?.can_review && selected.length ? () => <ReportTableSelectionBar selectedCount={selected.length} actions={[{ key: "approve", label: `批量审核通过（${selected.length}）`, disabled: api.write.isPending, onClick: () => void approve(selected) }]} /> : undefined}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个月没有打包完成的单" /> }} />
      <Pagination className="ant-table-pagination" size="small" current={pagination.page} pageSize={pagination.pageSize} total={data?.total ?? 0} showSizeChanger showQuickJumper pageSizeOptions={[20, 50, 100, 200]} showTotal={(n) => `共 ${n} 条`}
        onChange={(page, pageSize) => setPagination({ page: pageSize !== pagination.pageSize ? 1 : page, pageSize })} />
    </ReportTableShell></div>
    <Modal open={!!editing} title={`修改打包费：${editing?.pk ?? ""}`} okText="保存" cancelText="取消" confirmLoading={api.write.isPending} onCancel={() => setEditing(undefined)} onOk={() => { void saveEdit().catch(() => undefined); }} destroyOnHidden>
      {editing && <>
        <Descriptions size="small" column={1} items={[
          { key: "s", label: "系统金额", children: <>包材 {yuan(editing.system.material_fee)} · 人工 {yuan(editing.system.labor_fee)}（{editing.packed_units} 件 × {yuan(editing.labor_unit_price, 4)}）· 合计 {editing.system.total === null ? "待定价" : yuan(editing.system.total)}</> },
          ...(editing.missing.includes("MATERIAL_PRICE_MISSING") ? [{ key: "m", label: "提示", children: "有耗材还没设单价，系统包材费不全" }] : []),
        ]} />
        <Alert type="info" showIcon message="只改这张单最后收多少钱。装箱数据不对的，让仓库在「仓库打包」里直接改装箱（没通过前都能改，费用自动重算）；单价去耗材清单改。留空表示沿用系统金额。" style={{ margin: "8px 0" }} />
        <Form form={form} layout="vertical">
          <Space wrap>
            <Form.Item name="adjusted_material_fee" label="审核后包材费（元）"><InputNumber min={0} max={10000000} precision={2} placeholder="沿用系统" /></Form.Item>
            <Form.Item name="adjusted_labor_fee" label="审核后人工费（元）"><InputNumber min={0} max={10000000} precision={2} placeholder="沿用系统" /></Form.Item>
          </Space>
          <Form.Item name="note" label="备注"><Input.TextArea rows={2} maxLength={500} /></Form.Item>
          <Form.Item name="reason" label="修改原因" rules={[{ required: true, whitespace: true, min: 2, max: 500, message: "请填写修改原因（至少 2 个字）" }]}><Input.TextArea rows={2} maxLength={500} placeholder="如：纸箱按供应商实际结算价" /></Form.Item>
        </Form>
      </>}
    </Modal>
    {history && <PackingFeeHistory row={history} onClose={() => setHistory(undefined)} />}
  </section>;
}
