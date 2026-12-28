/**
 * WFS · 待创建货件（Rocky 2026-12-08：第一期 = 国内仓 + 这一页）。
 * 国内仓打包完成的打包单在这里等着建 WFS 货件；待创建按装箱行展示。
 * 右上角「WFS 店铺设置」跳到 PMC 设置页；打包完成满 3 天还有箱子没建货件的标红。
 * 建货件：勾选同一店铺的待创建行 → 「创建 WFS 货件」→ 弹窗里选箱数、分票 → 确认创建（C2b）。
 * WM-SSH-02：写入口只认 meta.capabilities（create/reconcile/labels）；旧开关字段仅兼容展示。
 * 帮助入口复用导航顶栏（navigation.ts 的 help 配置），页面内不另放帮助按钮。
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
import { boxRows, pickedOrders } from "./pendingBoxRows";
import BoxDialog from "./BoxDialog";
import CreationDialog from "./CreationDialog";
import CreationRecords from "./CreationRecords";
import { canViewBoard } from "./shipmentBoardApi";
import PendingCreationTable from "./PendingCreationTable";
import {
  ROW_STATUSES, listBoardRows, pendingError, pendingOptions, statusText, type BoardRow, type BoardFilters, type RowStatus,
} from "./pendingCreationApi";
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
  const [splits, setSplits] = useState<Record<string, { key: string; byLine: Record<string, number> }>>({});
  const [box, setBox] = useState<{ key: string; action: "edit" | "split" }>();
  const keyFor = (r: BoardRow) => JSON.stringify([r.order_id, r.pending?.order.version, r.pending?.order.box_set?.version, Object.entries(r.pending?.available_by_line ?? {}).sort()]);
  const rows = (list.data?.data.items ?? []).map((r) => {
    const split = splits[r.order_id];
    const byLine = split?.key === keyFor(r) ? split.byLine : undefined;
    const count = byLine && Object.values(byLine).reduce((sum, n) => sum + n, 0);
    return r.pending && count ? { ...r, pending: { ...r.pending, selected_boxes: count, selected_by_line: byLine } } : r;
  });
  const current = rows.find((r) => keyFor(r) === box?.key)?.pending;
  const counts = list.data?.data.counts;
  const commit = (next: BoardFilters) => { setBox(undefined); setSplits({}); setFilters(next); setPagination((p) => ({ ...p, page: 1 })); setSelected([]); };
  const refresh = () => { setSplits({}); setBox(undefined); setSelected([]); return client.invalidateQueries({ queryKey: base }); };
  const displayRows = rows.flatMap(boxRows);
  const checked = displayRows.filter(r => r.pending && selected.includes(r.key));
  const picked = pickedOrders(rows, checked);
  const stale = checked.length !== selected.length || picked.some(r => {
    const split = splits[r.order_id];
    return split && Object.keys(split.byLine).length > 0 && split.key !== keyFor(r);
  });
  const pickedBoxes = picked.reduce((n, r) => n + (r.pending?.selected_boxes ?? r.pending?.available_boxes ?? 0), 0);
  const hasPermission = (key: string) => permissions.includes("*") || permissions.includes(key);
  const may = (action: string) => hasPermission("action:pmc:wfs-pending-packing:" + action);
  /** 勾选 / 默认值 / 分票预览 / 打开创建弹窗：view +（preview 或 create）；写能力由弹窗按 defaults meta 判定。 */
  const mayPreview = may("preview") || may("create");
  const previewOnlyReason = !may("create") ? "仅可预览：提交货件需要创建权限" : undefined;
  const selectionHint = selected.length ? undefined : "请先在表格左边勾选要建货件的打包单（同一家店铺）";
  const createHint = previewOnlyReason ?? selectionHint;
  const canViewSettings = list.data?.meta?.can_view_store_settings === true
    || options.data?.meta?.can_view_store_settings === true
    || hasPermission("page:pmc:wfs-store-settings:view");
  const pickedRows = picked.flatMap((r) => (r.pending ? [r.pending] : []));
  const dialogKey = pickedRows.map((r) => `${r.order.id}:${r.order.version}:${r.order.box_set?.version}:${JSON.stringify(r.selected_by_line)}:${r.order.source_account_ref}:${r.order.store_id ?? ""}`).join("|");
  const loadError = list.error ? pendingError(list.error) : undefined;
  const rowsFresh = list.status === "success" && !list.isPending && !list.isFetching && !list.isError;
  const active: CardKey | "" = filters.only_overdue ? "overdue" : filters.statuses.length === 1 ? filters.statuses[0] : "";
  const clickCard = (key: CardKey) => commit(active === key
    ? { ...filters, statuses: [], only_overdue: false }
    : key === "overdue" ? { ...filters, statuses: ["pending"], only_overdue: true } : { ...filters, statuses: [key], only_overdue: false });
  const hint: Record<CardKey, string> = {
    pending: "打包完成、还有箱子没建货件",
    overdue: `打包完成满 ${overdueDays} 天还没建货件`,
    submitting: "已确认创建，在等 Walmart 结果",
    failed: "创建失败（原因与能否重试以创建记录为准）",
    created: "包括待同步、未发货、部分发货和待核实货件",
    shipped: "关联的领星发货单均已发货",
  };
  return <PageShell page={page}>
    {messageHolder}
    <style>{`
      .wfs-create__toolbar .report-table-connected-search.wfs-create__search {
        min-width: 0;
        flex: 1 1 240px;
        max-width: min(420px, 100%);
      }
    `}</style>
    <div className="wfs-create">
      <Card size="small" className="wfs-create__page-card">
        <RequestLoadingOverlay spinning={list.isFetching && !list.data} label="正在加载待创建货件，请稍候" />
        <div className="wfs-create__title-row">
          <div>
            <h1>待创建货件</h1>
            <Typography.Text type="secondary">国内仓打包完成 → 选择发货箱数 → 确认创建（直接提交 Walmart）→ 领星同步确认发货。{(list.data?.meta?.pending_from ?? options.data?.meta?.pending_from) ? ` 只列 ${list.data?.meta?.pending_from ?? options.data?.meta?.pending_from} 及以后打包完成的单。` : ""}</Typography.Text>
          </div>
          <Space size={8} wrap>
            <Button disabled={list.isFetching} onClick={() => void refresh()}>刷新</Button>
            {canViewSettings && <Button icon={<SettingOutlined />} onClick={() => navigate(STORE_SETTINGS_PATH)}>WFS 店铺设置</Button>}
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
                {stale && <Typography.Text type="danger">装箱数据或可用箱数已变化，请清空后重新选箱。</Typography.Text>}
                {!stale && selected.length > 0 && <Typography.Text>已选 {picked.length} 单 · {picked[0]?.store_name ?? picked[0]?.store_id ?? ""} · 可建 {pickedBoxes} 箱</Typography.Text>}
                {selected.length > 0 && <Button type="link" size="small" onClick={() => { setDialog(false); setSelected([]); setSplits({}); }}>清空</Button>}
                <Tooltip title={createHint}>
                  <span><Button type="primary" disabled={stale || !selected.length || list.isFetching} onClick={() => setDialog(true)}>创建 WFS 货件</Button></span>
                </Tooltip>
                {previewOnlyReason && <Typography.Text type="warning" className="wfs-create__reason">{previewOnlyReason}</Typography.Text>}
                {selectionHint && <Typography.Text type="secondary" className="wfs-create__reason">{selectionHint}</Typography.Text>}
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
          <PendingCreationTable canEdit={hasPermission("action:pmc:domestic-warehouse-board:packing-rebox")}
            onBox={(row, action) => setBox({ key: keyFor(row), action })} rows={displayRows} total={list.data?.data.total ?? 0} loading={list.isFetching && !!list.data}
            page={pagination.page} size={pagination.size} error={loadError}
            canDownload={may("download")} canPrint={may("print")} canSelect={mayPreview} selected={selected} onSelect={setSelected}
            onPageChange={(next, size) => { setPagination({ page: next, size }); setSelected([]); }}
            onOpenRecords={setRecords} onChanged={refresh}
            onMessage={(kind, text) => void messages[kind](text)} />
        </div>
      </Card>
    </div>
    {box && current && <BoxDialog key={box.key} row={current} action={box.action} close={() => setBox(undefined)}
      save={(byLine) => {
        const id = current.order.id;
        setSplits({ ...splits, [id]: { key: box.key, byLine } });
        if (Object.keys(byLine).length && checked.some(r => r.order_id === id && r.portion)) {
          setSelected(displayRows.filter(r => r.order_id === id
            ? r.portion && byLine[r.portion.lineId] : selected.includes(r.key)).map(r => r.key));
        }
        setBox(undefined);
      }}
      updated={() => { void messages.success("已同步修正仓库打包单"); void refresh(); }} />}
    {dialog && !stale && pickedRows.length > 0 && <CreationDialog key={dialogKey} canSubmit={may("create")} canBatch={may("batch")} rows={pickedRows} scope={scope}
      onCancel={() => setDialog(false)}
      onCreated={(op) => { setDialog(false); void messages.success("已确认创建，正在提交 Walmart"); setRecords(op.order_id); void refresh(); }} />}
    {records && <CreationRecords orderId={records} storeId={rows.find((r) => r.order_id === records)?.store_id ?? undefined} rows={rows} rowsFresh={rowsFresh} rowsError={list.isError} scope={scope} permissions={permissions} canRecover={may} canViewBoard={canViewBoard(permissions)} onClose={() => setRecords(undefined)} onRefresh={refresh} />}
  </PageShell>;
}
