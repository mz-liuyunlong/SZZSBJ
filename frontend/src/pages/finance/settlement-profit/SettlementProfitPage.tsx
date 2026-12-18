/**
 * 财务 · 结算利润（方案 v0.8 §6）：店铺 × ItemID × 账单月的结算利润，店铺合计单列项，每店每期对平。
 * - 没数据的列显示「待数据」，不是 0；货本不全：货本格标黄并写「货本不全 N 行」，结算利润旁有「货本不全」标签；没有 ItemID 的行标「未匹配 ItemID」。
 * - SP-3a：公司级费用、纯利两列有数；顶部显示本月公司级费用总额、暂算原因，「重算公司级费用」（重算权限）。结账在后续 PR。
 * - 「重算」：有重算权限才显示，一次一个店铺 × 月；店铺选项来自店铺维表（和这个月算没算过无关，终审 P1-01）。
 * - 右上角「？帮助」（同订单审核）。
 * - SP-2：店铺级审核区、待指定处理、调整记录（StoreItemsSection）。
 * 全部读 /api/finance/settlement-profit，前端不做加减。
 */
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Input, Modal, Select, Space, Table, Tag, Tooltip, Typography, message } from "antd";
import type { ProColumns } from "@ant-design/pro-components";
import { useMemo, useState } from "react";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import FinanceBoardFrame, { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import { hasPermission } from "@/shared/permissions/mockAccess";
import {
  COMPANY_GAPS, COMPANY_REASON_TEXT, STORE_COLUMN_TEXT, isGap, monthOf, previousMonth, recalcCompanyCost, recalcStoreMonth, reconcileText, spErrorText, storeOptionLabel,
  useCompanyCost, useReconcile, useSpRefresh, useStores, useSummary,
  type ApiCompanyCost, type ApiProfitRow, type ApiReconcileRow,
} from "./settlementProfitApi";
import StoreItemsSection from "./StoreItemsSection";
import "./settlement-profit.css";

const PAGE_SIZE = 100;
const RECALC_PERMISSION = "action:finance:settlement-profit:recalc";
const ADJUST_PERMISSION = "action:finance:settlement-profit:adjust";
const REVIEW1_PERMISSION = "action:finance:settlement-profit:review1";
const REVIEW2_PERMISSION = "action:finance:settlement-profit:review2";
const num = (value: string | null | undefined) => (value == null || value === "" ? null : Number(value));
const HELP: HelpSection[] = [
  { title: "这页看什么", body: "按「店铺 × ItemID × 账单月」看结算利润：订单行（销售、退款、佣金、WFS 配送费等）加上分到商品的店铺级费用（仓储费、调拨费、评价加速器），减去广告、SEM 和货本。纯利 = 结算利润（人民币）− 分到这个商品的公司级费用。下方「对平」逐期核对：账单明细合计 = 订单行 + 分到商品的费用 + 店铺合计单列（WFS 费用返还等）+ 待指定。店铺级费用的审核和待指定在页面下方；结账在后续版本。" },
  { title: "数据从哪来", body: "订单行来自订单审核算好的结果；账单期和账单明细来自沃尔玛回款账单同步；仓储费、调拨费、其他 WFS 服务费来自 WFS 费用明细；评价加速器按每周快照的新增评论数和当天售价分摊；SEM 来自 SEM 同步；汇率按每期账单日所在月的汇率。账单月按设置里的分界日把期归到月。" },
  { title: "货本不全", body: "订单行的货本为空时不当 0 加进来，这一行标黄、写「货本不全 N 行」，结算利润旁也标「货本不全」。去订单审核把成本补上，再回来重算。" },
  { title: "待数据", body: "还没有数据源的列显示「待数据」，不是 0：广告 SP / SV、广告 SB、弃置货值、包装费（显示「等发货单」）。账单里出现非美元的行时不换算、不计入金额，这个月标出来，对平显示「有非美元账单行，不能对平」。" },
  { title: "公司级费用与纯利", body: "公司级费用 = 日记账里管理费用、财务费用（含税费）二审通过的流水，按天归到账单月（和账单期同一个分界日）。分法：每个负责人先拿一份固定额，剩下的按负责人当月销售额占比分，再按他负责的商品销售额分到商品；剔除名单里的人和没有负责人的商品不分。纯利 = 结算利润（人民币）− 分到的公司级费用，汇率缺失时不算。日记账还有流水没二审、或用到的月份还没过完时显示「暂算」，数会变；补齐后点「重算公司级费用」。某一行显示「暂算中」表示这一行刚重算过、公司级费用还没补上，几分钟内会自动补。" },
  { title: "未匹配 ItemID", body: "订单行对不上 Listing 的商品，按 MSKU 单独一行显示「未匹配 ItemID」。补好 Listing 映射后重算，金额会回到对应的商品上。" },
  { title: "怎么重算", body: "有重算权限的人点「重算」，选一家店（店铺维表里的全部店铺，这个月没算过的店也能选），一次算一家店的一个月，最长 60 秒，算完自动刷新。这个月这家店没有账单期时提示「不用算」。别人正在算同一家店同一个月时请稍后再试。" },
  { title: "审核与待指定", body: "「店铺级费用：审核与待指定」里，评价加速器、WFS 费用返还、调拨费、没有订单号的多渠道配送费要初审、终审（同一人不能两道都审，退回要写原因）；仓储费、其他 WFS 服务费显示「不审」。分不出的仓储费 / 调拨费 / 评价加速器是「待指定」：有调整权限的人点「指定商品」，选本店本月已有的 ItemID，写原因，确定后立刻重算；缺售价的评价加速器还可以「改按销售额分」。调整记录也要初审、终审，被驳回或撤销后这笔回到待指定，可以重新指定。没见过的账单类型不能指定，要先补账单类型对照表。" },
  { title: "为什么现在一个月都结不了", body: "结账要求这个月的每一期回款对账都已终审、订单审核没有待审、店铺级项目都终审、没有待指定、对平、汇率齐、没有待数据的列。现在回款对账还没有终审通过的期，所以一个月都结不了，这是对的；结账在后续版本上线。" },
];

function Money({ row, column, cur = "USD" }: { row: ApiProfitRow; column: keyof ApiProfitRow; cur?: "USD" | "CNY" }) {
  if (isGap(row, column as string)) return <Typography.Text type="secondary">待数据</Typography.Text>;
  return <FinMoney value={num(row[column] as string | null)} cur={cur} />;
}

/** 公司级费用 / 纯利一格：这一行层二还没补上 → 暂算中；没配设置等 → 待设置；汇率缺失的纯利 → — */
function CompanyCell({ row, column }: { row: ApiProfitRow; column: "company_cost_cny" | "net_profit_cny" }) {
  if (row.data_gaps.includes("pending_layer2")) return <Tooltip title="这一行刚重算过，公司级费用几分钟内自动补上"><Typography.Text type="secondary">暂算中</Typography.Text></Tooltip>;
  const gap = row.data_gaps.find((g) => COMPANY_GAPS.includes(g));
  if (gap) return <Tooltip title={COMPANY_REASON_TEXT[gap]}><Typography.Text type="secondary">待设置</Typography.Text></Tooltip>;
  const value = row[column];
  if (value == null) return <Tooltip title={row.fx_status === "missing" ? "缺汇率，不算纯利" : undefined}><Typography.Text type="secondary">—</Typography.Text></Tooltip>;
  return <FinMoney value={num(value)} cur="CNY" />;
}

/** 顶部：本月公司级费用总额、暂算 / 终版、原因 */
function CompanyCostNote({ data }: { data: ApiCompanyCost | undefined }) {
  if (!data) return null;
  if (!data.calculated) return <Alert type="info" showIcon className="fin-sp__note" message="这个月的公司级费用还没算（有重算权限的人可以点「重算公司级费用」）" />;
  if (data.gaps.length) return <Alert type="warning" showIcon className="fin-sp__note" message={`公司级费用没有分摊：${data.gaps.map((g) => COMPANY_REASON_TEXT[g] ?? g).join("；")}`} />;
  const provisional = data.status !== "final";
  const reasons = data.provisional_reasons.map((r) => (r === "journal_not_final" ? `${COMPANY_REASON_TEXT[r]}（${data.journal_not_final} 条）` : r === "journal_cny_missing" ? `${COMPANY_REASON_TEXT[r]}（${data.journal_cny_missing} 条）` : COMPANY_REASON_TEXT[r] ?? r));
  return (
    <Alert type={provisional ? "warning" : "success"} showIcon className="fin-sp__note"
      message={<span>本月公司级费用 <FinMoney value={num(data.total_cny)} cur="CNY" />（{provisional ? "暂算" : "终版"}，{data.owner_count} 位负责人参与分摊）</span>}
      description={provisional && reasons.length ? `暂算原因：${reasons.join("；")}。补齐后点「重算公司级费用」。` : undefined} />
  );
}

function SettlementProfitPage({ page }: { page: NavigationPage }) {
  const [month, setMonth] = useState(previousMonth());
  const [stores, setStores] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [current, setCurrent] = useState(1);
  const [recalcOpen, setRecalcOpen] = useState(false);
  const [recalcStore, setRecalcStore] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [companyBusy, setCompanyBusy] = useState(false);
  const [messageApi, holder] = message.useMessage();
  const refresh = useSpRefresh();
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 5 * 60 * 1000 });
  const canRecalc = hasPermission(me.data?.permissions, RECALC_PERMISSION);
  const canAdjust = hasPermission(me.data?.permissions, ADJUST_PERMISSION);
  const canReview1 = hasPermission(me.data?.permissions, REVIEW1_PERMISSION);
  const canReview2 = hasPermission(me.data?.permissions, REVIEW2_PERMISSION);
  const storeParam = stores.length ? stores.join(",") : undefined;
  const summary = useSummary({ bill_month: month, store_id: storeParam, q: q || undefined, page: current, page_size: PAGE_SIZE });
  const reconcile = useReconcile({ bill_month: month, store_id: storeParam });
  const company = useCompanyCost(month);
  const recalcStores = useStores(month, recalcOpen);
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

  const runCompanyRecalc = async () => {
    setCompanyBusy(true);
    try {
      const result = await recalcCompanyCost(month);
      const skipped = result.stores_skipped.length ? `，${result.stores_skipped.length} 家店正在重算、稍后自动补` : "";
      void messageApi.success(`公司级费用已重算（${result.status === "unchanged" ? "数据没变" : `写了 ${result.rows_written} 行`}${skipped}）`);
      void refresh();
    } catch (error) {
      void messageApi.error(spErrorText(error));
    } finally {
      setCompanyBusy(false);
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
    { key: "ad_sp", title: "广告 SP", width: 100, align: "right", render: (_, r) => <Money row={r} column="ad_sp_usd" /> },
    { key: "ad_sv", title: "广告 SV", width: 100, align: "right", render: (_, r) => <Money row={r} column="ad_sv_usd" /> },
    { key: "sem", title: "SEM", width: 100, align: "right", render: (_, r) => <Money row={r} column="sem_usd" /> },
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
    { key: "company_cost", title: "公司级费用（人民币）", width: 130, align: "right", render: (_, r) => <CompanyCell row={r} column="company_cost_cny" /> },
    { key: "net_profit", title: "纯利（人民币）", width: 120, align: "right", render: (_, r) => <CompanyCell row={r} column="net_profit_cny" /> },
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
    { title: "沃尔玛实际打款", width: 120, align: "right" as const, render: (_: unknown, r: ApiReconcileRow) => (r.walmart_payable_usd == null ? "—" : <FinMoney value={num(r.walmart_payable_usd)} cur="USD" />) },
  ];

  const toolbar = (
    <>
      <Select aria-label="账单月" style={{ width: 120 }} value={month} options={monthOptions} onChange={(value) => { setMonth(value); setCurrent(1); }} />
      <Select aria-label="店铺" mode="multiple" allowClear placeholder="店铺" style={{ minWidth: 200 }} value={stores} options={storeOptions} onChange={(value) => { setStores(value); setCurrent(1); }} />
      <Input.Search allowClear placeholder="ItemID / SKU / MSKU（精确）" style={{ width: 240 }} onSearch={(value) => { setQ(value.trim()); setCurrent(1); }} />
      <Space className="finance-board__toolbar-actions" size={8}>
        {canRecalc && <Button onClick={() => { setRecalcStore(stores.length === 1 ? stores[0] : undefined); setRecalcOpen(true); }}>重算</Button>}
        {canRecalc && <Button loading={companyBusy} onClick={() => void runCompanyRecalc()}>重算公司级费用</Button>}
      </Space>
    </>
  );
  const data = summary.data;
  const subtitle = data ? `${monthOf(month)} 账单月 · ${data.total.toLocaleString()} 行 · 结算利润合计 $${data.totals.settlement_profit_usd ?? "—"}` : "";
  const failed = (reconcile.data ?? []).filter((r) => r.status !== "ok");
  // 用对平数据判断（对平接口不分页、覆盖筛选范围的全部店铺；当前页没有商品行也能看出来，审核 P3-3）
  const nonUsd = (reconcile.data ?? []).some((r) => Boolean(r.detail?.non_usd_rows));
  // 指定商品弹窗的候选：本页表里出现过的 ItemID（按店铺）；后端仍校验「本店本月已有」
  const itemOptions: Record<string, string[]> = {};
  for (const r of data?.items ?? []) if (r.item_id) (itemOptions[r.store_id] ??= []).push(r.item_id);

  return (
    <PageShell page={page} headerActions={<HelpButton title="结算利润" sections={HELP} />}>
      {holder}
      <FinanceBoardFrame title="结算利润" subtitle={subtitle} preview={false} loading={summary.isPending} toolbar={toolbar}
        summary={<>
          <CompanyCostNote data={company.data} />
          <Alert type="info" showIcon className="fin-sp__note" message="广告 SP / SV 等待数据的列显示「待数据」。店铺级费用的审核和待指定在页面下方。结账在后续版本。" />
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
            emptyTitle="没有结算利润" emptyText="这个账单月还没有算过；有重算权限的人可以点「重算」" />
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
