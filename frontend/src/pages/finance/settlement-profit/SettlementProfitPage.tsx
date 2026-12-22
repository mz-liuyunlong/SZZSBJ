/**
 * 财务 · 结算利润（SP-1 只读版，方案 v0.8 §6）：店铺 × ItemID × 账单月的结算利润，店铺合计单列项，每店每期对平。
 * - 没数据的列显示「待数据」，不是 0；货本不全的行标黄、纯利旁标「货本不全」；没有 ItemID 的行标「未匹配 ItemID」。
 * - 公司级费用、纯利这一版为空（第二层在 SP-3）；审核、待指定处理、结账在后续 PR。
 * - 「重算」：有重算权限才显示，一次一个店铺 × 月；店铺选项来自店铺维表（和这个月算没算过无关，终审 P1-01）。
 * - 右上角「？帮助」（同订单审核）。
 * - SP-2：店铺级审核区、待指定处理、调整记录（StoreItemsSection）。
 * 全部读 /api/finance/settlement-profit，前端不做加减。
 */
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Input, Modal, Select, Space, Spin, Table, Tag, Tooltip, Typography, message } from "antd";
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
  STORE_COLUMN_TEXT, hasAdGaps, isGap, isReadDenied, monthOf, previousMonth, recalcStoreMonth, reconcileText, spErrorText, storeOptionLabel, useReconcile, useSpRefresh, useStores, useSummary,
  type ApiProfitRow, type ApiReconcileRow,
} from "./settlementProfitApi";
import StoreItemsSection from "./StoreItemsSection";
import "./settlement-profit.css";

const PAGE_SIZE = 100;
const RECALC_PERMISSION = "action:finance:settlement-profit:recalc";
const ADJUST_PERMISSION = "action:finance:settlement-profit:adjust";
const REVIEW1_PERMISSION = "action:finance:settlement-profit:review1";
const REVIEW2_PERMISSION = "action:finance:settlement-profit:review2";
const num = (value: string | null | undefined) => (value == null || value === "" ? null : Number(value));
const pendingReason: Record<string, string> = {
  no_periods: "暂无账单",
  periods: "账期不齐或有变化，请按店核对并重算",
  snapshot: "旧月报缺少实扣结果，请核对月结状态",
  bill_lines: "账单明细不齐",
  payable: "平台应付缺失或与账单不符",
  reconcile: "请核对账单类型、币种和对平结果",
  fx: "结算汇率缺失",
  cost: "订单货本不全",
  orders: "订单组数与账单不符",
};
const HELP: HelpSection[] = [
  { title: "这页看什么", body: "店铺结算利润按沃尔玛账单实际收支扣除订单成本。仓储未分配也计入，头程已含的入仓费不重复扣，公司专属收支另列。商品小计按筛选后的商品和广告日报计算。日报与实扣差额只供核查，正数表示日报更高。搜索商品或翻页不改变店铺总额。" },
  { title: "数据从哪来", body: "订单行来自订单审核算好的结果；账单期和账单明细来自沃尔玛回款账单同步；仓储费、调拨费、其他 WFS 服务费来自 WFS 费用明细；评价加速器按每周快照的新增评论数和当天售价分摊；站内 SEM 来自沃尔玛扣费记录和效果报表，站外 SP、SV、SB 来自领星已发布日报；汇率按每期账单日所在月的汇率。账单月按设置里的分界日把期归到月。" },
  { title: "广告怎么归期", body: "站外广告按沃尔玛广告扣款行的计费日期核对。多日从起日次日算至截止日，单日取当天。领星日报收齐且金额对平后才计入商品，未匹配消耗按原账期在下方单列，不能直接认定为欠款。站内 SEM 发票仅倒置一天且结算扣款、发票和截止日日报唯一对平时按截止日匹配，在下方对平表标记。已发布的零花费显示为 0。" },
  { title: "货本不全", body: "订单行的货本为空时不当 0 加进来，这一行标黄、写「货本不全 N 行」，结算利润旁也标「货本不全」。去订单审核把成本补上，再回来重算。" },
  { title: "待数据", body: "某商品缺少广告记录时，对应列显示「待数据」。明确上报的零花费显示为 0。出现「广告数据不全」时，商品行只扣除了已确认的花费，店铺仍按账单实扣。包装费待补时显示「等发货单」。公司级费用和纯利在下一版。账单里出现非美元的行时不换算、不计入金额，这个月标出来，对平显示「有非美元账单行，不能对平」。" },
  { title: "未匹配 ItemID", body: "订单行对不上 Listing 的商品，按 MSKU 单独一行显示「未匹配 ItemID」。补好 Listing 映射后重算，金额会回到对应的商品上。" },
  { title: "怎么重算", body: "有重算权限的人点「重算」，选一家店（店铺维表里的全部店铺，这个月没算过的店也能选），一次算一家店的一个月，最长 60 秒，算完自动刷新。这个月这家店没有账单期时提示「不用算」。别人正在算同一家店同一个月时请稍后再试。" },
  { title: "审核与待指定", body: "「店铺级费用：审核与待指定」里，评价加速器、WFS 费用返还、调拨费、没有订单号的多渠道配送费要初审、终审（同一人不能两道都审，退回要写原因）；仓储费、其他 WFS 服务费显示「不审」。分不出的仓储费 / 调拨费 / 评价加速器是「待指定」：有调整权限的人点「指定商品」，选本店本月已有的 ItemID，写原因，确定后立刻重算；缺售价的评价加速器还可以「改按销售额分」。调整记录也要初审、终审，被驳回或撤销后这笔回到待指定，可以重新指定。没见过的账单类型不能指定，要先补账单类型对照表。" },
  { title: "为什么现在一个月都结不了", body: "结账要求这个月的每一期回款对账都已终审、订单审核没有待审、店铺级项目都终审、没有待指定、对平、汇率齐、没有待数据的列。现在回款对账还没有终审通过的期，所以一个月都结不了，这是对的；结账在后续版本上线。" },
];

function Money({ row, column, cur = "USD" }: { row: ApiProfitRow; column: keyof ApiProfitRow; cur?: "USD" | "CNY" }) {
  if (isGap(row, column as string)) return <Typography.Text type="secondary">待数据</Typography.Text>;
  return <FinMoney value={num(row[column] as string | null)} cur={cur} />;
}

function SettlementProfitPage({ page }: { page: NavigationPage }) {
  const [month, setMonth] = useState(previousMonth());
  const [stores, setStores] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [current, setCurrent] = useState(1);
  const [recalcOpen, setRecalcOpen] = useState(false);
  const [recalcStore, setRecalcStore] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [messageApi, holder] = message.useMessage();
  const refresh = useSpRefresh();
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 5 * 60 * 1000 });
  const canRead = me.isSuccess && hasPermission(me.data?.permissions, getPagePermissionKey(page));
  const canRecalc = hasPermission(me.data?.permissions, RECALC_PERMISSION);
  const canAdjust = hasPermission(me.data?.permissions, ADJUST_PERMISSION);
  const canReview1 = hasPermission(me.data?.permissions, REVIEW1_PERMISSION);
  const canReview2 = hasPermission(me.data?.permissions, REVIEW2_PERMISSION);
  const storeParam = stores.length ? stores.join(",") : undefined;
  const summary = useSummary({ bill_month: month, store_id: storeParam, q: q || undefined, page: current, page_size: PAGE_SIZE }, canRead);
  const reconcile = useReconcile({ bill_month: month, store_id: storeParam }, canRead);
  const recalcStores = useStores(month, canRead && recalcOpen);
  const recalcOptions = useMemo(
    () => (recalcStores.data ?? []).map((o) => ({ value: o.store_id, label: storeOptionLabel(o) })),
    [recalcStores.data],
  );
  const storeOptions = useMemo(() => {
    const seen = new Map<string, string>();
    for (const r of reconcile.data ?? []) seen.set(r.store_id, r.store_name ?? r.store_id);
    for (const r of summary.data?.items ?? []) seen.set(r.store_id, r.store_name ?? r.store_id);
    return Array.from(seen.entries()).map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label));
  }, [reconcile.data, summary.data]);
  const monthOptions = useMemo(() => {
    const months = new Set([month, ...(summary.data?.months ?? [])]);
    return Array.from(months).sort().reverse().map((value) => ({ value, label: monthOf(value) }));
  }, [month, summary.data]);

  // 两个读取接口独立返回。授权失败时连同合计、店铺费用和缓存结果一起隐藏。
  const denied = [summary.error, reconcile.error].some(isReadDenied);
  const waitingForRead = [summary, reconcile].some(
    (query) => query.isPending || (query.isFetching && !query.isFetchedAfterMount),
  );
  if (me.isPending || (canRead && !denied && waitingForRead)) {
    return <PageShell page={page}><Spin aria-label="正在加载结算利润" /></PageShell>;
  }
  if (!canRead || denied) {
    return <PageShell page={page}><Alert type="error" showIcon message="无法查看结算利润，请确认登录状态和数据权限。" /></PageShell>;
  }

  const runRecalc = async () => {
    if (!recalcStore) return;
    setBusy(true);
    try {
      const result = await recalcStoreMonth(recalcStore, month);
      if (result.status === "no_period") void messageApi.info("这个月这家店没有账单期，不用算");
      else void messageApi.success(`已重算（${result.status === "unchanged" ? "数据没变" : `写了 ${result.items_written} 行`}，${(result.elapsed_ms / 1000).toFixed(1)} 秒）`);
      setRecalcOpen(false);
      void refresh();
    } catch (error) {
      void messageApi.error(spErrorText(error));
    } finally {
      setBusy(false);
    }
  };

  const columns: ProColumns<ApiProfitRow>[] = [
    { key: "store", title: "店铺", width: 110, fixed: "left", render: (_, r) => r.store_name ?? r.store_id },
    { key: "item", title: "ItemID", width: 140, fixed: "left", render: (_, r) => (r.item_id ?? <Tooltip title="Listing 没对上，补映射后重算会回到商品上"><Tag color="orange" bordered={false}>未匹配 ItemID · {r.msku}</Tag></Tooltip>) },
    { key: "sku", title: "SKU", width: 120, ellipsis: true, render: (_, r) => r.sku ?? "—" },
    { key: "quantity", title: "件数", width: 70, align: "right", render: (_, r) => Number(r.quantity).toLocaleString() },
    { key: "sales", title: "销售", width: 110, align: "right", render: (_, r) => <Money row={r} column="sales_usd" /> },
    { key: "refund", title: "退款", width: 100, align: "right", render: (_, r) => <Money row={r} column="refund_usd" /> },
    { key: "commission", title: "佣金", width: 100, align: "right", render: (_, r) => <Money row={r} column="commission_usd" /> },
    { key: "wfs_fee", title: "WFS 配送费", width: 110, align: "right", render: (_, r) => <Money row={r} column="wfs_fulfillment_fee_usd" /> },
    { key: "storage", title: "仓储费", width: 100, align: "right", render: (_, r) => <Money row={r} column="storage_fee_usd" /> },
    { key: "transfer", title: "调拨费", width: 100, align: "right", render: (_, r) => <Money row={r} column="transfer_fee_usd" /> },
    { key: "review", title: "评价加速器", width: 110, align: "right", render: (_, r) => <Money row={r} column="review_accelerator_usd" /> },
    { key: "other_wfs", title: "其他 WFS 服务费", width: 120, align: "right", render: (_, r) => <Money row={r} column="other_wfs_service_usd" /> },
    { key: "disposal", title: "弃置损耗（操作费）", width: 130, align: "right", render: (_, r) => <Money row={r} column="disposal_loss_usd" /> },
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
    { key: "profit_usd", title: "结算利润（美元）", width: 130, align: "right", render: (_, r) => (
      <span><FinMoney value={num(r.settlement_profit_usd)} cur="USD" />{r.cost_incomplete_lines ? <Tag color="gold" bordered={false} className="fin-sp__tag">货本不全</Tag> : null}</span>
    ) },
    { key: "profit_cny", title: "结算利润（人民币）", width: 140, align: "right", render: (_, r) => (r.settlement_profit_cny == null ? <Tooltip title={r.fx_status === "missing" ? "缺汇率" : undefined}><Typography.Text type="secondary">—</Typography.Text></Tooltip> : <FinMoney value={num(r.settlement_profit_cny)} cur="CNY" />) },
    // 利润率：后端给小数，这里只换成百分数显示（纯格式化，不参与任何金额加减）
    { key: "margin", title: "利润率", width: 80, align: "right", render: (_, r) => (r.profit_margin == null ? "—" : `${(Number(r.profit_margin) * 100).toFixed(1)}%`) },
    { key: "net_profit", title: "纯利", width: 100, align: "right", render: () => <Tooltip title="公司级费用分摊在下一版（SP-3）"><Typography.Text type="secondary">暂算中</Typography.Text></Tooltip> },
    { key: "fx", title: "汇率", width: 90, render: (_, r) => (r.fx_status === "mixed" ? <Tooltip title="这个月几期汇率不同，人民币按各期汇率折后相加">多个</Tooltip> : r.fx_status === "missing" ? <Typography.Text type="danger">缺</Typography.Text> : r.fx_rate) },
  ];

  const reconcileColumns = [
    { title: "店铺", width: 110, render: (_: unknown, r: ApiReconcileRow) => r.store_name ?? r.store_id },
    { title: "期", dataIndex: "period_key", width: 110 },
    { title: "账单明细合计", width: 120, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => <FinMoney value={num(r.bill_total_usd)} cur="USD" /> },
    { title: "订单行", width: 110, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => <FinMoney value={num(r.order_lines_usd)} cur="USD" /> },
    { title: "分摊到商品", width: 110, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => <FinMoney value={num(r.item_allocated_usd)} cur="USD" /> },
    { title: "店铺合计单列", width: 110, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => <FinMoney value={num(r.store_columns_usd)} cur="USD" /> },
    { title: "待指定", width: 100, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => <FinMoney value={num(r.pending_usd)} cur="USD" /> },
    { title: "差额", width: 90, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => <FinMoney value={num(r.diff_usd)} cur="USD" /> },
    { title: "状态", width: 100, render: (_: unknown, r: ApiReconcileRow) => <Tag color={r.status === "ok" ? "green" : r.status === "reconcile_failed" ? "red" : "orange"} bordered={false}>{reconcileText(r)}</Tag> },
    { title: "广告核对", width: 215, render: (_: unknown, r: ApiReconcileRow) => {
      const detail = r.detail ?? {};
      const adjusted = detail.sem_corrected_dates;
      const pending = detail.sem_pending_charges;
      const disputed = detail.ad_ambiguous_usd;
      const missing = detail.ad_period_coverage_gaps;
      const notes: string[] = [];
      if (Array.isArray(adjusted) && adjusted.length) notes.push(`SEM 日期倒置，已按截止日 ${adjusted.join("、")} 核对`);
      if (Array.isArray(pending) && pending.length) notes.push(`SEM 待核 ${pending.length} 笔`);
      if (disputed && typeof disputed === "object" && Object.keys(disputed).length) notes.push("站外跨期待核");
      if (Array.isArray(missing) && missing.length) notes.push(`${missing.join("、").toUpperCase()} 待核对`);
      if (detail.ad_store_only_usd) notes.push("有费用仅归店");
      const cycles = detail.offsite_matched_cycles;
      if (Array.isArray(cycles)) {
        for (const cycle of cycles) {
          notes.push(`站外已核 ${cycle.start} 至 ${cycle.end}，$${Number(cycle.usd).toFixed(2)}`);
        }
      }
      if (Number(detail.offsite_pending_debits) > 0) notes.push(`站外扣款待核 ${detail.offsite_pending_debits} 笔`);
      const unmatched = detail.offsite_unmatched_usd;
      if (unmatched && typeof unmatched === "object" && Object.keys(unmatched).length) {
        const lines = Object.entries(unmatched).map(([k, v]) => `${k.toUpperCase()} $${Number(v).toFixed(2)}`);
        notes.push(`本期未匹配消耗（未扣商品）${lines.join("、")}`);
      }
      return notes.length ? notes.join("，") : "—";
    } },
    { title: "沃尔玛实际打款", width: 120, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => (r.walmart_payable_usd == null ? "—" : <FinMoney value={num(r.walmart_payable_usd)} cur="USD" />) },
  ];

  const toolbar = (
    <>
      <Select aria-label="账单月" style={{ width: 120 }} value={month} options={monthOptions} onChange={(value) => { setMonth(value); setCurrent(1); }} />
      <Select aria-label="店铺" mode="multiple" allowClear placeholder="店铺" style={{ minWidth: 200 }} value={stores} options={storeOptions} onChange={(value) => { setStores(value); setCurrent(1); }} />
      <Input.Search allowClear defaultValue={q} placeholder="ItemID / SKU / MSKU（精确）" style={{ width: 240 }} onSearch={(value) => { setQ(value.trim()); setCurrent(1); }} />
      <Space className="finance-board__toolbar-actions" size={8}>
        {canRecalc && <Button onClick={() => { setRecalcStore(stores.length === 1 ? stores[0] : undefined); setRecalcOpen(true); }}>重算</Button>}
      </Space>
    </>
  );
  const data = summary.data;
  const paid = data?.store_profit;
  const subtitle = data ? `${monthOf(month)} 账单月 · ${data.total.toLocaleString()} 行 · 商品利润小计 $${data.totals.settlement_profit_usd ?? "—"}` : "";
  const failed = (reconcile.data ?? []).filter((r) => r.status !== "ok");
  // 用对平数据判断（对平接口不分页、覆盖筛选范围的全部店铺；当前页没有商品行也能看出来，审核 P3-3）
  const nonUsd = (reconcile.data ?? []).some((r) => Boolean(r.detail?.non_usd_rows));
  // 指定商品弹窗的候选：本页表里出现过的 ItemID（按店铺）；后端仍校验「本店本月已有」
  const itemOptions: Record<string, string[]> = {};
  for (const r of data?.items ?? []) if (r.item_id) (itemOptions[r.store_id] ??= []).push(r.item_id);

  return (
    <PageShell page={page} headerActions={<HelpButton title="结算利润" sections={HELP} />}>
      {holder}
      <FinanceBoardFrame title="结算利润" subtitle={subtitle} preview={false} loading={summary.isFetching} toolbar={toolbar}
        summary={<>
          {data && <Alert type="info" showIcon className="fin-sp__note" message={paid ? (
            <Space wrap size="middle">
              <strong>店铺结算利润（{paid.period_count} 期） <FinMoney value={num(paid.profit_usd)} cur="USD" /> / <FinMoney value={num(paid.profit_cny)} cur="CNY" /></strong>
              <span>广告实扣 <FinMoney value={num(paid.ads_charged_usd)} cur="USD" /></span>
              <span>已计日报减实扣 <FinMoney value={num(paid.ads_difference_usd)} cur="USD" /></span>
              <span>已含待分配净额 <FinMoney value={num(paid.pending_bill_usd)} cur="USD" /></span>
            </Space>
          ) : `店铺结算利润 · ${pendingReason[data.store_profit_pending ?? ""] ?? "待重算"}`} />}
          {hasAdGaps(data?.items ?? [], reconcile.data ?? []) && (
            <Alert type="warning" showIcon className="fin-sp__note" message="广告数据不全，商品利润仅扣除已确认的广告花费。店铺按账单实扣，日报差额不重复扣款。" />
          )}
          {nonUsd && <Alert type="error" showIcon className="fin-sp__note" message="这个月账单里有非美元的行：没有换算、没有计入金额，这个月不能结账；请找管理员核对账单币种。" />}
          {failed.length > 0 && <Alert type="warning" showIcon className="fin-sp__note" message={`有 ${failed.length} 期没对平或有待指定，见页面下方「对平」`} />}
          {(data?.store_columns ?? []).length > 0 && (
            <Table size="small" bordered pagination={false} className="fin-sp__store-columns" rowKey={(c) => `${c.store_id}|${c.kind}|${c.period_key}`} dataSource={data?.store_columns}
              columns={[
                { title: "店铺合计单列", width: 220, render: (_, c) => STORE_COLUMN_TEXT[c.kind] ?? c.kind },
                { title: "店铺", width: 120, render: (_, c) => storeOptions.find((o) => o.value === c.store_id)?.label ?? c.store_id },
                { title: "期", dataIndex: "period_key", width: 110 },
                { title: "金额", width: 110, align: "right", render: (_, c) => <FinMoney value={num(c.amount_usd)} cur="USD" /> },
                { title: "说明", render: (_, c) => c.notes.join("；") || "—" },
              ]} />
          )}
        </>}>
        {summary.error ? <Alert type="error" showIcon message={spErrorText(summary.error)} /> : (
          <BoardTable<ApiProfitRow> label="结算利润表格" rowKey={(r) => `${r.store_id}|${r.item_id ?? `msku:${r.msku}`}`} rows={data?.items ?? []} columns={columns} resizeKey="finance-settlement-profit" pageSize={PAGE_SIZE}
            serverPage={{ current, pageSize: PAGE_SIZE, total: data?.total ?? 0, onChange: (p) => setCurrent(p) }}
            emptyTitle="当前筛选下没有商品利润明细" emptyText={data?.store_columns.length ? "本月有店铺单列费用，详见上方「店铺合计单列」。" : q || stores.length ? "请调整店铺或商品筛选条件。" : "请切换账单月或核对本月重算结果。"} />
        )}
        <StoreItemsSection month={month} storeParam={storeParam} canReview1={canReview1} canReview2={canReview2} canAdjust={canAdjust} itemOptions={itemOptions} />
        <Typography.Title level={5} className="fin-sp__section">对平（每店每期）</Typography.Title>
        {reconcile.error ? <Alert type="error" showIcon message={spErrorText(reconcile.error)} /> : (
          <Table<ApiReconcileRow> size="small" bordered pagination={false} rowKey={(r) => `${r.store_id}|${r.period_key}`} dataSource={reconcile.data ?? []} columns={reconcileColumns} scroll={{ x: 1100 }} />
        )}
      </FinanceBoardFrame>
      <Modal open={recalcOpen} title={`重算 ${monthOf(month)} 账单月`} okText="开始重算" cancelText="取消" confirmLoading={busy} okButtonProps={{ disabled: !recalcStore }}
        onOk={() => void runRecalc()} onCancel={() => setRecalcOpen(false)} destroyOnHidden>
        <Space direction="vertical" style={{ width: "100%" }}>
          <Typography.Text type="secondary">一次算一家店的一个月，最长 60 秒；算完自动刷新。</Typography.Text>
          <Select aria-label="重算的店铺" placeholder="选一家店" style={{ width: "100%" }} value={recalcStore} options={recalcOptions} loading={recalcStores.isPending} onChange={setRecalcStore} showSearch optionFilterProp="label" />
          {recalcStores.error ? <Alert type="error" showIcon message={spErrorText(recalcStores.error)} /> : null}
        </Space>
      </Modal>
    </PageShell>
  );
}

export default SettlementProfitPage;
