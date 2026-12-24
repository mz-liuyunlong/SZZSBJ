import { ITS_FEE_NAME } from "../walmartFeeNames";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, DatePicker, Input, Modal, Select, Space, Spin, Tag, Tooltip, Typography, message } from "antd";
import dayjs from "dayjs";
import type { ProColumns } from "@ant-design/pro-components";
import { useMemo, useState } from "react";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import FinanceBoardFrame, { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import { getPagePermissionKey, hasPermission } from "@/shared/permissions/mockAccess";
import {
  isGap, isReadDenied, monthOf, previousMonth, recalcStoreMonth, spErrorText, storeOptionLabel, useSpRefresh, useStores, useSummary,
  type ApiProfitRow,
} from "./settlementProfitApi";

import "./settlement-profit.css";

const PAGE_SIZE = 100;
const RECALC_PERMISSION = "action:finance:settlement-profit:recalc";
const num = (value: string | null | undefined) => (value == null || value === "" ? null : Number(value));
const HELP: HelpSection[] = [
  { title: "按账期查看", body: "默认汇总整个账单月。选择账期后只显示该期商品，费用沿用整月计算时的归属。重算可选单个账期或全部账期。单期只更新该期并重新汇总整月。其他期缺少快照或跨期归属变化时，需先重算全部账期。" },
  { title: "费用口径", body: "退货中心弃置费和已包含在头程中的入库运输费只用于核账。普通库存弃置订单费、退货处理费保留。广告只计已确认的商品花费，待数据不等于零。" },
  { title: "货本不全", body: "请去订单审核把成本补上，再重算整月。商品利润仅包含分到商品的金额。" },
];

function Money({ row, column, cur = "USD" }: { row: ApiProfitRow; column: keyof ApiProfitRow; cur?: "USD" | "CNY" }) {
  if (isGap(row, column as string)) return <Typography.Text type="secondary">待数据</Typography.Text>;
  return <FinMoney value={num(row[column] as string | null)} cur={cur} />;
}

function SettlementProfitPage({ page }: { page: NavigationPage }) {
  const [month, setMonth] = useState(previousMonth());
  const [stores, setStores] = useState<string[]>([]);
  const [period, setPeriod] = useState("");
  const [keyword, setKeyword] = useState("");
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
  const canRecalc = hasPermission(me.data?.permissions, RECALC_PERMISSION);
  const storeParam = stores.length ? stores.join(",") : undefined;
  const summary = useSummary({ period: period || undefined, bill_month: month, store_id: storeParam, q: q || undefined, page: current, page_size: pageSize }, canRead);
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
  const denied = [summary.error, recalcStores.error].some(isReadDenied);
  const waitingForRead = [summary, recalcStores].some(
    (query) => query.isPending || (query.isFetching && !query.isFetchedAfterMount),
  );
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
  const columns: ProColumns<ApiProfitRow>[] = [
    { key: "store", title: "店铺", width: 190, fixed: "left", ellipsis: true, render: (_, r) => <span title={r.store_name ?? r.store_id}>{r.store_name ?? r.store_id}</span> },
    { key: "item", title: "ItemID", width: 140, fixed: "left", render: (_, r) => (r.item_id ?? <Tooltip title="Listing 没对上，补映射后重算会回到商品上"><Tag color="orange" bordered={false}>未匹配 ItemID · {r.msku}</Tag></Tooltip>) },
    { key: "sku", title: "SKU", fixed: "left", width: 130, ellipsis: true, render: (_, r) => r.sku ?? "—" },
    { key: "quantity", title: "件数", width: 70, align: "right", render: (_, r) => Number(r.quantity).toLocaleString() },
    { key: "sales", title: "销售收入", width: 110, align: "right", render: (_, r) => <Money row={r} column="sales_usd" /> },
    { key: "refund", title: "退款", width: 100, align: "right", render: (_, r) => <Money row={r} column="refund_usd" /> },
    { key: "promotion", title: "促销折扣", width: 100, align: "right", render: (_, r) => <Money row={r} column="promotion_usd" /> },
    { key: "commission", title: "佣金", width: 100, align: "right", render: (_, r) => <Money row={r} column="commission_usd" /> },
    { key: "wfs_fee", title: "WFS 配送费", width: 110, align: "right", render: (_, r) => <Money row={r} column="wfs_fulfillment_fee_usd" /> },
    { key: "return_fee", title: "退货费用", width: 100, align: "right", render: (_, r) => <Money row={r} column="return_fee_usd" /> },
    { key: "tax", title: "代扣税", width: 100, align: "right", render: (_, r) => <Money row={r} column="tax_withheld_usd" /> },
    { key: "mcf", title: "多渠道配送费", width: 120, align: "right", render: (_, r) => <Money row={r} column="mcf_fee_usd" /> },
    { key: "storage", title: "仓储费", width: 100, align: "right", render: (_, r) => <Money row={r} column="storage_fee_usd" /> },
    { key: "transfer", title: ITS_FEE_NAME, width: 100, align: "right", render: (_, r) => <Money row={r} column="transfer_fee_usd" /> },
    { key: "review", title: "评价加速器", width: 110, align: "right", render: (_, r) => <Money row={r} column="review_accelerator_usd" /> },
    { key: "other_wfs", title: "其他 WFS 服务费", width: 120, align: "right", render: (_, r) => <Money row={r} column="other_wfs_service_usd" /> },
    { key: "disposal", title: "库存弃置订单费", width: 130, align: "right", render: (_, r) => <Money row={r} column="disposal_loss_usd" /> },
    { key: "ad_sp", title: "站外 SP", width: 100, align: "right", render: (_, r) => <Money row={r} column="ad_sp_usd" /> },
    { key: "ad_sb", title: "站外 SB", width: 100, align: "right", render: (_, r) => <Money row={r} column="ad_sb_usd" /> },
    { key: "ad_sv", title: "站外 SV", width: 100, align: "right", render: (_, r) => <Money row={r} column="ad_sv_usd" /> },
    { key: "sem", title: "站内 SEM", width: 100, align: "right", render: (_, r) => <Money row={r} column="sem_usd" /> },
    { key: "packing", title: "包装费", width: 100, align: "right", render: (_, r) => (isGap(r, "packing_fee_usd") ? <Typography.Text type="secondary">等发货单</Typography.Text> : <Money row={r} column="packing_fee_usd" cur="CNY" />) },
    { key: "cost_usd", title: "货本（美元）", width: 120, align: "right", render: (_, r) => (
      <span className={r.cost_incomplete_lines ? "fin-sp__incomplete" : undefined}>
        <FinMoney value={num(r.cost_total_usd)} cur="USD" />
        {r.cost_incomplete_lines ? <><br /><Typography.Text type="warning" className="fin-sp__sub">货本不全 {r.cost_incomplete_lines} 行</Typography.Text></> : null}
      </span>
    ) },
    { key: "profit_usd", fixed: "right", onCell: (r) => profitCell(r.settlement_profit_usd), title: "结算利润 ($)", width: 130, align: "right", render: (_, r) => (
      <span><FinMoney value={num(r.settlement_profit_usd)} cur="USD" />{r.cost_incomplete_lines ? <Tag color="gold" bordered={false} className="fin-sp__tag">货本不全</Tag> : null}</span>
    ) },
    { key: "profit_cny", fixed: "right", onCell: (r) => profitCell(r.settlement_profit_cny), title: "结算利润 (¥)", width: 140, align: "right", render: (_, r) => (r.settlement_profit_cny == null ? <Tooltip title={r.fx_status === "missing" ? "缺汇率" : undefined}><Typography.Text type="secondary">—</Typography.Text></Tooltip> : <FinMoney value={num(r.settlement_profit_cny)} cur="CNY" />) },
    // 利润率：后端给小数，这里只换成百分数显示（纯格式化，不参与任何金额加减）
    { key: "margin", fixed: "right", onCell: (r) => profitCell(r.profit_margin), title: "利润率", width: 80, align: "right", render: (_, r) => (r.profit_margin == null ? "—" : `${(Number(r.profit_margin) * 100).toFixed(1)}%`) },
    { key: "fx", title: "汇率", width: 90, render: (_, r) => (r.fx_status === "mixed" ? <Tooltip title="这个月几期汇率不同，人民币按各期汇率折后相加">多个</Tooltip> : r.fx_status === "missing" ? <Typography.Text type="danger">缺</Typography.Text> : r.fx_rate) },
  ];

  const toolbar = (
    <>
      <Space>账单月<Select aria-label="账单月" style={{ width: 120 }} value={month} options={monthOptions} onChange={(value) => { setMonth(value); setPeriod(""); setCurrent(1); }} /></Space>
      <Space>账期<Select aria-label="账期" style={{ width: 232 }} value={period}
        options={[{ value: "", label: "全部账期" }, ...(summary.data?.periods ?? [])]}
        onChange={(value) => { setPeriod(value); setCurrent(1); }} /></Space>
      <Space>店铺<Select aria-label="店铺" mode="multiple" allowClear maxTagCount={1} placeholder="全部店铺" style={{ minWidth: 180, maxWidth: 310 }} value={stores} options={storeOptions}
        onChange={(value) => { setStores(value); setPeriod(""); setCurrent(1); }} /></Space>
      <Input.Search allowClear value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="ItemID / SKU / MSKU" style={{ width: 220 }} onSearch={(value) => { setQ(value.trim()); setCurrent(1); }} />
      <Button onClick={() => { setPeriod(""); setStores([]); setQ(""); setKeyword(""); setCurrent(1); }}>重置</Button>
      <Space className="finance-board__toolbar-actions" size={8}>
        {canRecalc && <Button type="primary" onClick={openRecalc}>重算</Button>}
      </Space>
    </>
  );
  const data = summary.data;
  const pending = data?.period_pending ?? [];
  return (
    <PageShell page={page} headerActions={<HelpButton title="结算利润" sections={HELP} />}>
      {holder}
      <FinanceBoardFrame title="结算利润" preview={false} loading={summary.isFetching} toolbar={toolbar}>
        {summary.error || recalcStores.error ? <Alert type="error" showIcon message={spErrorText(summary.error ?? recalcStores.error)} /> : (
          <BoardTable<ApiProfitRow> label="结算利润表格" rowKey={(r) => `${r.store_id}|${r.item_id ?? `msku:${r.msku}`}`} rows={summary.isPlaceholderData ? [] : data?.items ?? []} columns={columns} resizeKey="finance-settlement-profit" pageSize={pageSize}
            serverPage={{ current, pageSize, total: data?.total ?? 0, onChange: (p, size) => { setPageSize(size); setCurrent(size === pageSize ? p : 1); } }}
            emptyTitle={pending.length ? "该账期缺少商品明细" : "当前筛选下没有商品利润明细"}
            emptyText={pending.length ? `${pending.join("、")} 请核对月结状态，未结账时可重算整月。` : "请调整账期、店铺或商品筛选条件。"} />
        )}
      </FinanceBoardFrame>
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
