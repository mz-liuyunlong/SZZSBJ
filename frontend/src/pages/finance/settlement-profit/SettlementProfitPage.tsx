import SampleFees from "./SampleFees";
import { backendDownload } from "@/api/backendApi";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import { useAccountTableViews } from "@/components/report-table/useAccountTableViews";
import { ITS_FEE_NAME } from "../walmartFeeNames";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Checkbox, DatePicker, Input, Modal, Segmented, Select, Space, Spin, Tag, Tooltip, Typography, message } from "antd";
import dayjs from "dayjs";
import type { ProColumns } from "@ant-design/pro-components";
import { useMemo, useState } from "react";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import FinanceBoardFrame, { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import { getPagePermissionKey, hasPermission } from "@/shared/permissions/mockAccess";
import {
  isGap, isReadDenied, monthOf, previousMonth, recalcStoreMonth, spErrorText, storeOptionLabel, useSpRefresh, useStores, useSummary, useProfitSnapshot,
  type ApiProfitRow,
} from "./settlementProfitApi";

import { PlatformFees, PlatformWarnings } from "./PlatformFees";
import { CostDetails, FeeDetails, OffsiteSpend, ProfitDetails } from "./ProfitBreakdown";
import { headerHints } from "./ProfitHints";
import { ProfitReason } from "./ProfitReason";
import { DetailScope } from "./detailContext";
import { LazyFee } from "./LazyFee";
import { type ProfitSort } from "./profitSort";
import profitTotals from "./ProfitTotals";
import ProfitCheckNote from "./ProfitCheckNote";
import "./settlement-profit.css";

const PAGE_SIZE = 100;
const RECALC_PERMISSION = "action:finance:settlement-profit:recalc";
const num = (value: string | null | undefined) => (value == null || value === "" ? null : Number(value));
function Money({ row, column, cur = "USD" }: { row: ApiProfitRow; column: keyof ApiProfitRow; cur?: "USD" | "CNY" }) {
  if (isGap(row, column as string)) return <ProfitReason kind="gap" />;
  if (row[column] == null) return <ProfitReason kind={column === "sales_revenue_usd" || column === "other_income_usd" ? "income" : column === "platform_subsidy_usd" ? "subsidy" : "missing"} />;
  const amount = column === "sample_fee_usd" ? num(cur === "CNY" ? row.sample_fee_cny : row.sample_fee_usd)
    : row.display ? num(row.display.values[column]) : cur === "USD" ? num(row[column] as string | null) : null;
  if (amount == null) return <ProfitReason kind={row.income_status === "legacy" ? "legacy" : "fx"} />;
  const money = <FinMoney value={amount} cur={cur} />;
  const title = column === "tax_withheld_usd" ? "代扣税构成" : column === "sales_revenue_usd" ? "销售收益构成" : column === "other_income_usd" ? "其他收入构成" : "费用明细";
  if (row.display?.fields.includes(column) && !row.fee_parts) {
    return <LazyFee row={row} render={loaded => <Money row={loaded} column={column} cur={cur} />}>{money}</LazyFee>;
  }
  const parts = row.fee_parts?.[column];
  return parts && Object.keys(parts).length ? <FeeDetails field={column} cur={cur} row={row} title={title}>{money}</FeeDetails> : money;
}

const defaultKeys = ["store", "item", "sku", "quantity", "sales", "revenue", "income", "refund", "promotion", "subsidy", "commission", "wfs_fee", "return_fee", "tax", "mcf", "storage", "transfer", "review", "other_wfs", "disposal", "offsite", "sem", "platform", "cost_usd", "company", "net", "net_margin", "profit_usd", "margin"];
const fixedKeys = defaultKeys.slice(0, 3);

function SettlementProfitPage({ page }: { page: NavigationPage }) {
  const [cur, setCur] = useState<"USD" | "CNY">("USD");
  const [month, setMonth] = useState(previousMonth());
  const [stores, setStores] = useState<string[]>([]);
  const [hideZero, setHideZero] = useState(true);
  const [period, setPeriod] = useState("");
  const [searchKey, resetSearch] = useState(0);
  const [q, setQ] = useState("");
  const [pageSize, setPageSize] = useState(PAGE_SIZE);
  const [current, setCurrent] = useState(1);
  const [recalcOpen, setRecalcOpen] = useState(false);
  const [recalcStore, setRecalcStore] = useState<string>();
  const [recalcMonth, setRecalcMonth] = useState(month);
  const [recalcKey, setRecalcKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [messageApi, holder] = message.useMessage();
  const refresh = useSpRefresh();
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 5 * 60 * 1000 });
  const canRead = me.isSuccess && hasPermission(me.data?.permissions, getPagePermissionKey(page));
  const canExport = hasPermission(me.data?.permissions, "action:finance:settlement-profit:export");
  const [configOpen, setConfigOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const views = useAccountTableViews("/api/finance/settlement-profit/table-views", defaultKeys,
    text => void messageApi.error(text), canRead ? String(me.data?.id ?? "current") : null);
  const canRecalc = hasPermission(me.data?.permissions, RECALC_PERMISSION);
  const storeParam = stores.length ? stores.join(",") : undefined;
  const [sort, setSort] = useState<ProfitSort>(null);
  const filter = { hide_zero: hideZero, period: period || undefined, bill_month: month, store_id: storeParam, q: q || undefined };
  const request = { ...filter, platform_view: true, income_view: true, split_fees: true, currency: cur,
    sort_key: sort?.key, sort_order: sort?.order, page: current, page_size: pageSize };
  const summary = useSummary(request, canRead, me.data?.id);
  const loadingDetails = !summary.data && !isReadDenied(summary.error) && !sort;
  const snapshot = useProfitSnapshot({ ...filter, page: current, page_size: pageSize }, canRead && loadingDetails, me.data?.id);
  const quickPage = loadingDetails && snapshot.isFetchedAfterMount && snapshot.isSuccess && snapshot.data.items.length
    ? snapshot.data : undefined;

  const recalcStores = useStores(month, canRead);
  const modalStores = useStores(recalcMonth, canRead && canRecalc && recalcOpen);
  const recalcOptions = (modalStores.data ?? []).map(o => ({ value: o.store_id, label: storeOptionLabel(o) }));
  const selectedStore = modalStores.data?.find(o => o.store_id === recalcStore);
  const periods = selectedStore?.periods ?? [];
  const recalcPeriod = periods.find(p => p.period_key === recalcKey);
  const validScope = !!selectedStore && periods.length > 0 && (!recalcKey || !!recalcPeriod)
    && !modalStores.isFetching && !modalStores.error;
  const openRecalc = () => {
    const id = stores.length === 1 ? stores[0] : undefined;
    const matches = recalcStores.data?.find(o => o.store_id === id)?.periods?.filter(p => p.value === period);
    setRecalcStore(id);
    setRecalcMonth(month);
    setRecalcKey(matches?.length === 1 ? matches[0].period_key : "");
    setRecalcOpen(true);
  };
  const storeOptions = (recalcStores.data ?? []).filter(o => o.has_periods).map(o => ({
    value: o.store_id, label: o.store_name ?? o.store_id,
  }));
  const monthOptions = useMemo(() => {
    const months = new Set([month, ...(summary.data?.months ?? [])]);
    return Array.from(months).sort().reverse().map((value) => ({ value, label: monthOf(value) }));
  }, [month, summary.data]);

  // 两个读取接口独立返回。授权失败时连同合计、店铺费用和缓存结果一起隐藏。
  const denied = [summary.error, recalcStores.error, snapshot.error].some(isReadDenied);
  const waitingForRead = recalcStores.isPending || (recalcStores.isFetching && !recalcStores.isFetchedAfterMount)
    || (!!summary.data && summary.isFetching && !summary.isFetchedAfterMount);
  if (me.isPending || (canRead && !denied && waitingForRead)) {
    return <PageShell page={page}><Spin aria-label="正在加载结算利润" /></PageShell>;
  }
  if (!canRead || denied) {
    return <PageShell page={page}><Alert type="error" showIcon message="无法查看结算利润，请确认登录状态和数据权限。" /></PageShell>;
  }

  const runRecalc = async () => {
    if (busy || !recalcStore || !validScope) return;
    setBusy(true);
    try {
      const result = await recalcStoreMonth(recalcStore, recalcMonth, recalcKey || undefined);
      if (result.status === "skipped_closed") void messageApi.info("该月已结账，历史结果保持不变");
      else if (result.status === "no_period") void messageApi.info("这个月这家店没有账单期，不用算");
      else void messageApi.success(`已重算（${result.status === "unchanged" ? "数据没变" : `写了 ${result.items_written} 行`}，${(result.elapsed_ms / 1000).toFixed(1)} 秒）`);
      if (result.status === "calculated" || result.status === "unchanged") {
        setStores([recalcStore]);
        setMonth(recalcMonth);
        setPeriod(recalcPeriod?.value ?? "");
        setCurrent(1);
      }
      setRecalcOpen(false);
      void refresh();
    } catch (error) {
      void messageApi.error(spErrorText(error));
    } finally {
      setBusy(false);
    }
  };

  const profitCell = (amount: string | null) => ({
    className: amount == null ? "" : Number(amount) < 0 ? "fin-sp__loss" : "fin-sp__profit",
  });
  const percent = (v?: string | null) => v == null ? "—" : (Number(v) * 100).toFixed(2) + "%";
  const allColumns: ProColumns<ApiProfitRow>[] = [
    { key: "store", title: "店铺", width: 190, fixed: "left", ellipsis: true, render: (_, r) => <span title={r.store_name ?? r.store_id}>{r.store_name ?? r.store_id}</span> },
    { key: "item", title: "ItemID", width: 140, fixed: "left", render: (_, r) => (r.item_id ?? <Tooltip title="Listing 没对上，补映射后重算会回到商品上"><Tag color="orange" bordered={false}>未匹配 ItemID · {r.msku}</Tag></Tooltip>) },
    { key: "sku", title: "SKU", fixed: "left", width: 130, ellipsis: true, render: (_, r) => r.sku ?? "—" },
    { key: "quantity", title: "件数", width: 70, align: "right", render: (_, r) => Number(r.quantity).toLocaleString() },
    { key: "sales", title: "销售额", width: 110, align: "right", render: (_, r) => <Money cur={cur} row={r} column="sales_usd" /> },
    { key: "revenue", title: "销售收益", width: 115, align: "right", render: (_, r) => <Money cur={cur} row={r} column="sales_revenue_usd" /> },
    { key: "income", title: "其他收入", width: 110, align: "right", render: (_, r) => <Money cur={cur} row={r} column="other_income_usd" /> },
    { key: "refund", title: "退款", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="refund_usd" /> },
    { key: "promotion", title: "促销折扣", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="promotion_usd" /> },
    { key: "subsidy", title: "平台补贴", width: 110, align: "right", render: (_, r) => !(r.display?.split ?? (r.fee_parts != null))
      ? <ProfitReason kind="subsidy" />
      : <Money cur={cur} row={r} column="platform_subsidy_usd" /> },
    { key: "commission", title: "佣金", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="commission_usd" /> },
    { key: "wfs_fee", title: "WFS 配送费", width: 110, align: "right", render: (_, r) => <Money cur={cur} row={r} column="wfs_fulfillment_fee_usd" /> },
    { key: "return_fee", title: "退货费用", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="return_fee_usd" /> },
    { key: "tax", title: "代扣税", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="tax_withheld_usd" /> },
    { key: "mcf", title: "多渠道配送费", width: 120, align: "right", render: (_, r) => <Money cur={cur} row={r} column="mcf_fee_usd" /> },
    { key: "storage", title: "仓储费", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="storage_fee_usd" /> },
    { key: "transfer", title: ITS_FEE_NAME, width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="transfer_fee_usd" /> },
    { key: "sample", title: "样品费", width: 105, align: "right", render: (_, r) => <Money cur={cur} row={r} column="sample_fee_usd" /> },
    { key: "review", title: "评价加速器", width: 110, align: "right", render: (_, r) => <Money cur={cur} row={r} column="review_accelerator_usd" /> },
    { key: "other_wfs", title: "其他 WFS 服务费", width: 120, align: "right", render: (_, r) => <Money cur={cur} row={r} column="other_wfs_service_usd" /> },
    { key: "disposal", title: "弃置/移除费用", width: 130, align: "right", render: (_, r) => <Money cur={cur} row={r} column="disposal_loss_usd" /> },
    { key: "offsite", title: "站外广告", width: 140, align: "right", render: (_, r) => <OffsiteSpend cur={cur} row={r} /> },
    { key: "sem", title: "站内 SEM", width: 100, align: "right", render: (_, r) => <Money cur={cur} row={r} column="sem_usd" /> },
    { key: "platform", title: "其他平台费用", width: 145, align: "right", render: (_, r) => <PlatformFees row={r} cur={cur} /> },
    { key: "cost_usd", title: "货本", width: 120, align: "right", render: (_, r) => (
      <span className={r.cost_incomplete_lines ? "fin-sp__incomplete" : undefined}>
        <CostDetails row={r} cur={cur}>{(cur === "CNY" ? r.cost_total_cny : r.cost_total_usd) == null ? <ProfitReason kind="cost" /> : <FinMoney value={num(cur === "CNY" ? r.cost_total_cny : r.cost_total_usd)} cur={cur} />}</CostDetails>
        {r.cost_incomplete_lines ? <><br /><Typography.Text type="warning" className="fin-sp__sub">货本不全 {r.cost_incomplete_lines} 行</Typography.Text></> : null}
      </span>
    ) },
    { key: "company", title: "公司分摊费用", width: 124, align: "right", render: (_, r) => <FinMoney value={num(cur === "CNY" ? r.company_cost_cny : r.company_cost_usd)} cur={cur} /> },
    { key: "net", title: "纯利", width: 110, align: "right", render: (_, r) => <ProfitDetails row={r} cur={cur} net /> },
    { key: "net_margin", title: "纯利率", width: 98, align: "right", render: (_, r) => r.sales_revenue_usd == null ? <ProfitReason kind="margin" /> : percent(r.net_profit_margin) },
    { key: "profit_usd", fixed: "right", onCell: (r) => profitCell(r.settlement_profit_usd), title: "结算利润", width: 130, align: "right", render: (_, r) => (
      <span><ProfitDetails row={r} cur={cur} />
        {!!r.cost_incomplete_lines && <Tag color="gold" bordered={false} className="fin-sp__tag">货本不全</Tag>}</span>
    ) },
    { key: "margin", fixed: "right", onCell: (r) => profitCell(r.profit_margin), title: "结算利润率", width: 110, align: "right", render: (_, r) => r.sales_revenue_usd == null ? <ProfitReason kind="margin" /> : percent(r.profit_margin) },
  ];

  const byKey = new Map(allColumns.map(c => [String(c.key), c]));
  const columns = views.applied.map((key, index) => {
    const c = byKey.get(key)!;
    if (c.fixed === "right" && views.applied.slice(index + 1).some(k => byKey.get(k)?.fixed !== "right")) {
      return { ...c, fixed: undefined };
    }
    return c;
  });
  const fields = allColumns.map(c => ({ key: String(c.key), title: String(c.title) }));
  const canDownload = !exporting && !busy && !views.saving && !views.loading && !views.failed &&
    !summary.isFetching && !summary.isPlaceholderData && !summary.error && !!summary.data?.total;
  const download = async () => {
    if (!canDownload) return;
    setExporting(true);
    try {
      await backendDownload("/api/finance/settlement-profit/export", "结算利润.xlsx", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...filter, currency: cur, sort_key: sort?.key, sort_order: sort?.order, columns: views.applied }),
      });
    } catch (error) {
      void messageApi.error(spErrorText(error));
    } finally {
      setExporting(false);
    }
  };

  // 只先显示与正式列表口径相同的字段。旧快照的利润率分母不同，不可短暂展示。
  const fx = summary.error ? undefined : summary.data;
  const initialKeys = new Set(["store", "item", "sku", "quantity", "cost_usd", "profit_usd"]);
  if (cur === "USD") initialKeys.add("sales");
  const fxPath = "财务 > 财务设置 > 资金汇率";
  const toolbar = (
    <>
      <Space>账单月<Select aria-label="账单月" style={{ width: 120 }} value={month} options={monthOptions} onChange={(value) => { setMonth(value); setPeriod(""); setCurrent(1); }} /></Space>
      <Space>
        <Segmented<"USD" | "CNY"> options={[{ label: "美元", value: "USD" }, { label: "人民币", value: "CNY" }]} value={cur} onChange={v => { setCur(v); if (sort) setCurrent(1); }} />
        {fx?.bill_fx_rate && <span>1 USD = {Number(fx.bill_fx_rate)} CNY</span>}
        {fx?.bill_fx_status === "mixed" && <Typography.Text type="warning">各店月汇率不一致，请核对</Typography.Text>}
      </Space>
      <Space>账期<Select aria-label="账期" style={{ width: 232 }} value={period}
        options={[{ value: "", label: "全部账期" }, ...(summary.data?.periods ?? quickPage?.periods ?? [])]}
        onChange={(value) => { setPeriod(value); setCurrent(1); }} /></Space>
      <Space>店铺<Select aria-label="店铺" mode="multiple" allowClear maxTagCount={1} placeholder="全部店铺" style={{ minWidth: 180, maxWidth: 310 }} value={stores} options={storeOptions}
        onChange={(value) => { setStores(value); setPeriod(""); setCurrent(1); }} /></Space>
      <Input.Search allowClear key={searchKey} placeholder="ItemID / SKU / MSKU" style={{ width: 220 }} onSearch={(value) => { setQ(value.trim()); setCurrent(1); }} />
      <Checkbox checked={hideZero} onChange={e => { setHideZero(e.target.checked); setCurrent(1); }}>隐藏全零行</Checkbox>
      <Button onClick={() => { setSort(null); setCur("USD"); setHideZero(true); setPeriod(""); setStores([]); setQ(""); resetSearch(k => k + 1); setCurrent(1); }}>重置</Button>
      <Space className="finance-board__toolbar-actions" size={8}>
        <SampleFees key={month} month={month} options={storeOptions} initialStore={stores.length === 1 ? stores[0] : undefined}
          userId={me.data?.id} editable={canRecalc && hasPermission(me.data?.permissions, "action:finance:settlement-profit:adjust")} />
        {canExport && <Tooltip title="按当前筛选和列配置导出全部页，最多 5 万行">
          <Button loading={exporting} disabled={!canDownload} onClick={download}>导出 Excel</Button>
        </Tooltip>}
        {canRecalc && <Button type="primary" onClick={openRecalc}>重算</Button>}
        <Button loading={views.loading} onClick={() => views.failed ? views.retry() : setConfigOpen(true)}>
          {views.failed ? "重试列配置" : "列配置"}
        </Button>
      </Space>
    </>
  );
  const data = summary.data;
  const pending = data?.period_pending ?? [];
  return (
    <PageShell page={page} headerActions={<Button href="/help/settlement-profit.html" target="_blank" rel="noopener noreferrer">？帮助</Button>}>
      {holder}
      <FinanceBoardFrame title="结算利润" preview={false} loading={summary.isFetching && !quickPage} toolbar={toolbar}
        summary={(!summary.error || quickPage) && !recalcStores.error && recalcStores.data &&
          <>
          {quickPage && !summary.error && <div role="status" className="sp-visibility"><Spin size="small" />
            已显示第 {quickPage.page} 页入账数据，正在加载费用明细、利润率和完整合计。加载完成后可全表排序。
          </div>}
          {quickPage && summary.error && <Alert type="warning" showIcon message={`仅显示入账数据。${spErrorText(summary.error)}`}
            action={<Button onClick={() => void summary.refetch()}>重试明细</Button>} />}
          {fx?.bill_fx_status === "missing" && <Alert type="warning" showIcon message={<>
            {month.slice(0, 7)} 缺资金汇率，无法换算的金额显示「缺汇率」。请财务到
            {hasPermission(me.data?.permissions, "page:finance:fx-rates:view") ? <a href="#/finance/fund-settings/fx-rates">{fxPath}</a> : fxPath} 补齐后刷新。
          </>} />}
          <div className="sp-visibility">
            <PlatformWarnings issues={fx?.platform_fee_issues} />
            <span>已分摊样品费计入结算利润。站外推广费和打包费仅供核对。</span>
            {(fx?.stats?.missing?.sample || fx?.store_profit_pending === "sample_fee_pending") ?
              <Typography.Text type="warning">样品费待分摊，当前利润未扣全。请查看样品费记录。</Typography.Text> : null}
            {!!fx?.income_pending_rows && <span>{fx.income_pending_rows} 笔收入未分配，暂未计入商品</span>}
            {!!fx?.income_legacy_rows && <span>{fx.income_legacy_rows} 行缺可用收入明细，无法拆分销售收益和其他收入</span>}
          </div>
          <ProfitCheckNote month={month} stores={stores} period={period} options={recalcStores.data}
            permissions={me.data?.permissions} userId={me.data?.id} />
          {!summary.isPlaceholderData && data && (!!data.hidden_zero_rows || !!data.unsplit_rows) &&
            <div className="sp-visibility">
              {!!data.hidden_zero_rows && <span>已隐藏 {data.hidden_zero_rows} 行已取金额全零的商品{data.hidden_gap_rows ? "，其中 " + data.hidden_gap_rows + " 行有待补数据" : ""}
                <Button type="link" size="small" onClick={() => { setHideZero(false); setCurrent(1); }}>显示全部</Button></span>}
              {!!data.unsplit_rows && <span>{data.unsplit_rows} 行缺可用费用明细，平台补贴未拆出</span>}
            </div>}
          </>}>
        {(summary.error && !quickPage) || recalcStores.error ? <Alert type="error" showIcon message={spErrorText(summary.error ?? recalcStores.error)}
          action={<Button onClick={() => void (recalcStores.error ? recalcStores.refetch() : summary.refetch())}>重新加载</Button>} /> : summary.isPending && !quickPage ? <Spin aria-label="正在加载结算利润" /> : (
          <DetailScope.Provider value={{ request, userId: me.data?.id }}>
          <BoardTable<ApiProfitRow> virtual={!!(quickPage?.items.length || data?.items.length)} label="结算利润表格" rowKey={(r) => `${r.store_id}|${r.item_id ?? `msku:${r.msku}`}`}
            rows={quickPage?.items ?? data?.items ?? []}
            columns={quickPage ? columns.map(c => initialKeys.has(String(c.key)) ? c : {
              ...c, onCell: undefined, render: () => <span aria-label="加载中">…</span>,
            }) : columns.map(c => ({ ...c, sorter: true, sortOrder: sort && sort.key === c.key ? sort.order : null }))}
            onSort={(key, order) => { setSort(order ? { key, order } : null); setCurrent(1); }}
            headerHints={headerHints} resizeKey="finance-settlement-profit" pageSize={pageSize}
            totals={fx && profitTotals(fx, cur)}
            serverPage={{ current: quickPage?.page ?? data?.page ?? current, pageSize, total: quickPage?.total ?? data?.total ?? 0, onChange: (p, size) => { setPageSize(size); setCurrent(size === pageSize ? p : 1); } }}
            emptyTitle={pending.length ? "该账期缺少商品明细" : "当前筛选下没有商品利润明细"}
            emptyText={pending.length ? `${pending.join("、")} 请核对月结状态，未结账时可重算整月。` : "请调整账期、店铺或商品筛选条件。"} />
          </DetailScope.Provider>
        )}
      </FinanceBoardFrame>
      {configOpen && <RuntimeColumnConfigDrawer open views={views} fixedKeys={fixedKeys}
        defaultKeys={defaultKeys} appliedKeys={views.applied} onClose={() => setConfigOpen(false)}
        groups={[
          { title: "商品", fields: fields.slice(0, 4) },
          { title: "收入与退款", fields: fields.slice(4, 10) },
          { title: "费用与成本", fields: fields.slice(10, 25) },
          { title: "利润", fields: fields.slice(25) },
        ]} />}
      <Modal open={recalcOpen} title="重算结算利润" okText="确认重算" cancelText="取消"
        confirmLoading={busy} okButtonProps={{ disabled: !validScope }} cancelButtonProps={{ disabled: busy }}
        onOk={() => void runRecalc()} onCancel={() => { if (!busy) setRecalcOpen(false); }} destroyOnHidden>
        <div className="fin-sp__recalc">
          <span>店铺</span>
          <Select aria-label="重算的店铺" placeholder="选择店铺" value={recalcStore} options={recalcOptions}
            loading={modalStores.isFetching} disabled={busy} showSearch optionFilterProp="label"
            onChange={(id) => { setRecalcStore(id); setRecalcKey(""); }} />
          <span>账单月</span>
          <DatePicker aria-label="重算的账单月" picker="month" value={dayjs(recalcMonth)} allowClear={false}
            disabled={busy} onChange={(date) => { setRecalcMonth(date.startOf("month").format("YYYY-MM-DD")); setRecalcKey(""); }} />
          <span>账期</span>
          <Select aria-label="重算的账期" value={recalcKey} disabled={!periods.length || busy || modalStores.isFetching}
            onChange={setRecalcKey} options={[
              { value: "", label: "全部账期" },
              ...periods.map(p => ({ value: p.period_key, label: periods.filter(other => other.label === p.label).length > 1 ? p.label + " · " + p.period_key : p.label })),
            ]} />
        </div>
        {modalStores.error ? <Alert type="error" showIcon message={spErrorText(modalStores.error)} /> :
          <Typography.Text type="secondary" role="status">
            {modalStores.isFetching ? "正在获取账期…" : !selectedStore ? "请选择店铺和账单月" :
              !periods.length ? "这个月这家店没有账单期，不用算" :
              recalcKey && !recalcPeriod ? "账期已变化，请重新选择" :
              recalcPeriod ? "本次涉及 1 个账期，同步更新月度汇总，其他账期保持不变。" :
              "本次涉及 " + periods.length + " 个账期，将重算该店整月并更新汇总。"}
          </Typography.Text>}
      </Modal>
    </PageShell>
  );
}

export default SettlementProfitPage;
