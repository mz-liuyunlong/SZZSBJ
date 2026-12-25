/**
 * WFS · 待创建货件（Rocky 2026-12-08：第一期 = 国内仓 + 这一页）。
 * 国内仓打包完成的打包单在这里等着建 WFS 货件；一行 = 一个打包单 × 一个货件。
 * 右上角「WFS 店铺设置」跳到 PMC 设置页；打包完成满 3 天还有箱子没建货件的标红。
 * 建货件：勾选同一店铺的待创建行 → 「创建 WFS 货件」→ 弹窗里选箱数、分票 → 确认创建（C2b）。
 * 开关（服务器变量 WFS_CREATION_MODE）关着时按钮置灰并写明原因。页面不放帮助按钮。
 */
import { SettingOutlined } from "@ant-design/icons";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, DatePicker, Select, Space, Tooltip, Typography, message } from "antd";
import type { Dayjs } from "dayjs";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import CommittedSearch from "@/components/report-table/CommittedSearch";
import ManagementStatCards from "@/components/report-table/ManagementStatCards";
import ResetButton from "@/components/report-table/ResetButton";
import PageShell from "@/components/page/PageShell";
import RequestLoadingOverlay from "@/components/page/RequestLoadingOverlay";
import type { NavigationPage } from "@/config/navigation";
import CreationDialog from "./CreationDialog";
import CreationRecords from "./CreationRecords";
import { canViewBoard } from "./shipmentBoardApi";
import PendingCreationTable from "./PendingCreationTable";
import { ROW_STATUSES, listBoardRows, pendingError, pendingOptions, statusText, type BoardFilters, type RowStatus } from "./pendingCreationApi";
import "./PendingCreationPage.css";

export const STORE_SETTINGS_PATH = "/pmc/settings/wfs/stores";
type CardKey = RowStatus | "overdue";
const initialFilters = (): BoardFilters => ({ keyword: "", only_test: false, statuses: [], only_overdue: false });
const cardTone: Record<CardKey, "normal" | "success" | "warning" | "danger"> = {
  pending: "normal", overdue: "danger", submitting: "normal", failed: "danger", created: "warning", shipped: "success",
};
const cardIcon: Record<CardKey, string> = { pending: "待", overdue: "超", submitting: "提", failed: "败", created: "建", shipped: "发" };
const CARDS: CardKey[] = ["pending", "overdue", "submitting", "failed", "created", "shipped"];

export default function PendingCreationPage({ page, scope = "anonymous", permissions = [] }: { page: NavigationPage; scope?: string; permissions?: readonly string[] }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [filters, setFilters] = useState(initialFilters);
  const [pagination, setPagination] = useState({ page: 1, size: 50 });
  const [selected, setSelected] = useState<string[]>([]);
  const [dialog, setDialog] = useState(false);
  const [records, setRecords] = useState<string>();
  const [messages, messageHolder] = message.useMessage();
  const base = ["wfs-pending-creation", scope];
  const list = useQuery({ queryKey: [...base, "rows", filters, pagination], queryFn: ({ signal }) => listBoardRows(filters, pagination.page, pagination.size, signal), retry: false, refetchInterval: 60000 });
  const options = useQuery({ queryKey: [...base, "options"], queryFn: ({ signal }) => pendingOptions(signal), retry: false });
  const meta = list.data?.meta ?? options.data?.meta;
  const overdueDays = options.data?.data.overdue_days ?? 3;
  const rows = list.data?.data.items ?? [];
  const counts = list.data?.data.counts;
  const commit = (next: BoardFilters) => { setFilters(next); setPagination((p) => ({ ...p, page: 1 })); setSelected([]); };
  const refresh = () => { setSelected([]); return client.invalidateQueries({ queryKey: base }); };
  const picked = rows.filter((r) => r.pending && selected.includes(r.order_id));
  const pickedBoxes = picked.reduce((n, r) => n + (r.pending?.available_boxes ?? 0), 0);
  const may = (action: string) => permissions.includes("*") || permissions.includes("action:pmc:wfs-pending-packing:" + action);
  const mayPreview = !!meta?.can_create || may("preview");
  const createHint = !meta?.creation_enabled ? meta?.creation_reason : selected.length ? undefined : "先在表格左边勾选要建货件的打包单（同一家店铺）";
  const pickedRows = picked.flatMap((r) => (r.pending ? [r.pending] : []));
  const loadError = list.error ? pendingError(list.error) : undefined;
  const active: CardKey | "" = filters.only_overdue ? "overdue" : filters.statuses.length === 1 ? filters.statuses[0] : "";
  const clickCard = (key: CardKey) => commit(active === key
    ? { ...filters, statuses: [], only_overdue: false }
    : key === "overdue" ? { ...filters, statuses: ["pending"], only_overdue: true } : { ...filters, statuses: [key], only_overdue: false });
  const hint: Record<CardKey, string> = {
    pending: "打包完成、还有箱子没建货件",
    overdue: `打包完成满 ${overdueDays} 天还没建货件`,
    submitting: "已确认创建，在等 Walmart 结果",
    failed: "Walmart 拒绝或查询超时",
    created: "包括待同步、未发货、部分发货和待核实货件",
    shipped: "关联的领星发货单均已发货",
  };
  return <PageShell page={page}>
    {messageHolder}
    <div className="wfs-create">
      <Card size="small" className="wfs-create__page-card">
        <RequestLoadingOverlay spinning={list.isFetching && !list.data} label="正在加载待创建货件，请稍候" />
        <div className="wfs-create__title-row">
          <div>
            <h1>待创建货件</h1>
            <Typography.Text type="secondary">国内仓打包完成 → 选择发货箱数 → 确认创建（直接提交 Walmart）→ 领星同步确认发货。{meta?.pending_from ? ` 只列 ${meta.pending_from} 及以后打包完成的单。` : ""}</Typography.Text>
          </div>
          <Space size={8} wrap>
            <Button disabled={list.isFetching} onClick={() => void refresh()}>刷新</Button>
            {meta?.can_view_store_settings && <Button icon={<SettingOutlined />} onClick={() => navigate(STORE_SETTINGS_PATH)}>WFS 店铺设置</Button>}
          </Space>
        </div>
        <Card size="small" className="wfs-create__toolbar-card">
          <div className="wfs-create__toolbar" role="search" aria-label="待创建货件筛选">
            <Select allowClear showSearch aria-label="店铺" placeholder="全部店铺" className="wfs-create__store" value={filters.store_id} options={options.data?.data.stores} loading={options.isFetching} optionFilterProp="label" onChange={(v?: string) => commit({ ...filters, store_id: v })} />
            <Select mode="multiple" aria-label="状态" placeholder="全部状态" className="wfs-create__status" maxTagCount="responsive" value={filters.statuses}
              options={ROW_STATUSES.map((s) => ({ value: s, label: statusText[s] }))} onChange={(v: RowStatus[]) => commit({ ...filters, statuses: v })} />
            <DatePicker.RangePicker aria-label="打包完成日期" allowEmpty={[true, true]} onChange={(values: [Dayjs | null, Dayjs | null] | null) => {
              const [from, to] = values ?? [null, null];
              commit({ ...filters, completed_from: from?.format("YYYY-MM-DD"), completed_to: to?.format("YYYY-MM-DD") });
            }} />
            <CommittedSearch key={filters.keyword} className="wfs-create__search" typeAriaLabel="待创建货件搜索类型" typeValue="all" typeOptions={[{ value: "all", label: "全部" }]} inputAriaLabel="搜索待创建货件" inputValue={filters.keyword} inputPlaceholder="PK / SKU / ItemID / GTIN / 单号 / 货件号 / SP / 运单" searchAriaLabel="搜索待创建货件" onCommit={({ keyword }) => commit({ ...filters, keyword })} />
            <Checkbox checked={filters.only_test} onChange={(e) => commit({ ...filters, only_test: e.target.checked })}>只看测试单</Checkbox>
            <ResetButton aria-label="重置待创建货件筛选" onClick={() => commit(initialFilters())} />
            <span className="wfs-create__toolbar-actions">
              {meta && mayPreview && <Space size={8}>
                {selected.length > 0 && <Typography.Text>已选 {selected.length} 单 · {picked[0]?.store_name ?? picked[0]?.store_id ?? ""} · 可建 {pickedBoxes} 箱</Typography.Text>}
                {selected.length > 0 && <Button type="link" size="small" onClick={() => setSelected([])}>清空</Button>}
                <Tooltip title={createHint}>
                  <span><Button type="primary" disabled={!meta.creation_enabled || !selected.length || list.isFetching} onClick={() => setDialog(true)}>创建 WFS 货件</Button></span>
                </Tooltip>
              </Space>}
            </span>
          </div>
        </Card>
        <ManagementStatCards<CardKey> ariaLabel="待创建货件统计" className="wfs-create__cards" cards={CARDS.map((key) => ({
          key, title: key === "overdue" ? `超 ${overdueDays} 天未建` : statusText[key], value: counts?.[key] ?? "—", unit: "行",
          tone: cardTone[key], icon: <span>{cardIcon[key]}</span>, subtitle: hint[key],
        }))} activeKey={active as CardKey} onCardClick={clickCard} />
        {loadError && <Alert className="wfs-create__error" type="error" showIcon message={loadError} action={<Button size="small" onClick={() => void refresh()}>重试</Button>} />}
        <div className="wfs-create__table-wrap">
          <PendingCreationTable rows={rows} total={list.data?.data.total ?? 0} loading={list.isFetching && !!list.data}
            page={pagination.page} size={pagination.size} error={loadError}
            canRetry={may("retry")} canPrint={may("print")} canSelect={mayPreview} selected={selected} onSelect={setSelected}
            onPageChange={(next, size) => { setPagination({ page: next, size }); setSelected([]); }}
            onOpenRecords={setRecords} onChanged={refresh}
            onMessage={(kind, text) => void messages[kind](text)} />
        </div>
      </Card>
    </div>
    {dialog && pickedRows.length > 0 && <CreationDialog canSubmit={!!meta?.can_create} canBatch={may("batch")} rows={pickedRows} scope={scope} enabled={!!meta?.creation_enabled} reason={meta?.creation_reason}
      onCancel={() => setDialog(false)}
      onCreated={(op) => { setDialog(false); void messages.success("已确认创建，正在提交 Walmart"); setRecords(op.order_id); void refresh(); }} />}
    {records && <CreationRecords orderId={records} storeId={rows.find((r) => r.order_id === records)?.store_id ?? undefined} scope={scope} canRecover={may} canViewBoard={canViewBoard(permissions)} onClose={() => setRecords(undefined)} onRefresh={refresh} />}
  </PageShell>;
}
