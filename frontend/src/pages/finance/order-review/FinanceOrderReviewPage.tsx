/**
 * 财务 · 订单审核（结算利润 V3 PR-OR，PRP §7A）：
 * - 粒度：期（= 回款对账的期）× 店铺 × 订单行；只显示已出账单的期，2026-10-01 起。
 * - 审产品成本三项：采购价、头程、尾程（WFS 订单尾程 = 结算单配送费，只展示不入货本）。
 * - 录成本（PR-B）：采购价 / 头程 / 尾程格直接改，按订单录；批量 / 导入每行按订单录；初审 → 终审，退回要原因，系统超管可依次完成两级审核，普通用户须由不同人初审和终审。
 * 全部读写 /api/finance/order-review，没有本地预览数据。
 */
import { DownloadOutlined, EyeInvisibleOutlined, EyeOutlined, ReloadOutlined, SettingOutlined } from "@ant-design/icons";
import type { ProColumns } from "@ant-design/pro-components";
import { Alert, Button, Dropdown, Input, Modal, Select, Space, Tag, Tooltip, Typography, message } from "antd";
import { useQuery } from "@tanstack/react-query";
import { useMemo, useState, type ReactNode } from "react";
import { MoneyCell } from "@/components/report-table/cells";
import ManagementStatCards, { type ManagementStatCardItem } from "@/components/report-table/ManagementStatCards";
import ResetButton from "@/components/report-table/ResetButton";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import FinanceBoardFrame from "@/pages/finance/FinanceBoardFrame";
import { hasPermission } from "@/shared/permissions/mockAccess";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import ReportFacetSelect from "@/shared/report-filters";
import { BatchCostModal, ImportCostDrawer } from "./CostEntryBatch";
import CostCell from "./CostCell";
import RecalcControl from "./RecalcControl";
import {
  BATCH_CONFIRM_THRESHOLD, CHANGED_AFTER_REVIEW, EXPORT_MAX, ReviewRequestKey, DEFAULT_FILTERS, FULFILLMENT_TEXT, HAS_SOURCE_TEXT, KIND_TEXT, LAST_LEG_NOTE_TEXT, PAGE_SIZE_OPTIONS, PERMISSIONS, REASON_FILTER, REASON_TEXT,
  SEARCH_FIELD_TEXT, SEARCH_MAX, SOURCE_FILTER_TEXT, STATUS_TEXT, errorText, exportLines, n, parsePeriod, periodValue, postRecalc, postReview, reviewSignature, splitSearch,
  useLines, useOrderReviewRefresh, usePeriods, useTransactionTypes,
  type AverageField, type ApiLine, type ApiMoney, type ApiPeriod, type FulfillmentType, type LineFilters, type LineKind, type Reason, type ReviewDecision, type ReviewStage, type ReviewStatus, type SearchField, type SourceKind,
} from "./orderReviewApi";
import { OR_COLUMN_GROUPS, OR_DEFAULT_KEYS, OR_FIXED_KEYS, OR_SORT_FIELDS, readOrderReviewColumns, writeOrderReviewColumns } from "./orderReviewColumns";
import { actionText, collapsePeriodValues, expandPeriodValues, localTime, periodPickerOptions, revertStage, sourceKindText, sourceParts, storeLabel } from "./orderReviewView";
import "@/pages/finance/payout-recon/payout-recon.css";
import "./order-review.css";

const HELP: HelpSection[] = [
  { title: "这页做什么", body: "按期（= 回款对账的期，一期一个账单日）审每一笔订单行的产品成本：采购价、头程、尾程。收入、佣金、WFS 配送费等从沃尔玛账单带出来只展示，不审。只显示已出账单的期，2026-10-01 起。" },
  { title: "筛选和搜索", body: "期 = 回款日 · 店铺，默认最新回款日的全部店铺；下拉里每个回款日先有一行「回款日（N 家店）」，勾它就选这天全部店铺，下面也可以逐期单独勾。来源类型只写类型（发货单、最近签收……），不写件数，多种用顿号隔开。每页 20 / 50 / 100 / 200 条，默认 200。发货类型按沃尔玛账单的履约方式（WFS / 自发货）。成本来源类型：任一段命中就算。有源单 = 每段成本都来自发货单或已录入；无源单 = 有一段是固定值、最近签收或无来源。搜索先选字段（订单号 / ItemID / MSKU / SKU / 单据号）：输入一个值按包含查，多个值（空格、逗号隔开，或点「批量」一行一个粘贴）按完全相同查，一次最多 1000 个。点表头可以排序（店铺按店铺名排）。上方统计卡片按所选期、店铺统计各审核状态，点卡片按状态筛选，「隐藏统计」可以收起。" },
  { title: "货本怎么来", body: "订单行按订单号 + GTIN 查领星成本计价流水，每段成本都取流水：采购价 = 采购成本 ÷ 件数，头程 = (头程成本 + 其他成本) ÷ 件数。「无源单配置-固定值」的流水成本不采用，待审时按同店、同 MSKU、同履约方式的前三个完整自然月已通过销售行按件加权建议，点铅笔核实单价后保存。无样本需手录，混合来源只提示固定段。佣金和 WFS 配送费下方的均值仅供核对；最近签收照取流水成本，但要人工审。WFS 订单的尾程 = 结算单配送费，只展示、不计入货本；自发货订单的尾程 = 销售出库单物流费用，计入货本。" },
  { title: "自动通过", body: "每段都是发货单来源、采购价和头程都大于 0、件数都有来源、没有别的待审原因 → 自动通过，不用人审。人工录过成本的行不自动通过，要初审、终审。" },
  { title: "待审原因", body: "采购价 / 头程为 0（需补录）、固定值需人工录成本、最近签收成本、没有成本来源、人工录成本待审、自发货（采购价 / 头程 / 尾程）、同期卖出又取消。一行可以有多个原因。退款行成本一律按 0（不冲回原销售行），自动通过。商品没有负责人时负责人留空，不影响审核。采购价或头程为 0、没有成本、固定值还没录的行不能审核通过，先录成本。" },
  { title: "录成本", body: "鼠标移到采购价 / 头程 / 尾程格上出现铅笔，点开填数字，点「确定」保存；一次改一项，其余两项不动（没录过的那几项照用原来的值）。按订单录：同一订单同一 MSKU 的行（含跨期）一起生效。待审、自动通过、退回的行都能直接改；初审、终审通过的行先退回再改；尾程只有自发货行能录。不用填原因，改了又改直接改，系统不回写领星。保存后格子马上显示新值和「录」标记，鼠标停在「录」上看谁、什么时候改的、原来是多少；这一行变成待审，货本合计、利润等后台重算完（通常几十秒）再变，重算完之前这一行不能审核通过。" },
  { title: "审核", body: "初审、终审分开授权；系统超管可依次完成两级审核，普通用户须由不同人初审和终审；退回要写原因，通过和撤销可以写备注（不写也行），「审核备注」列显示每行最近一次审核的备注，鼠标停留看是谁、什么时候、哪一步。终审通过后要先撤销终审才能改：行上点「撤销终审」/「撤销初审」，也可以勾选后在「批量审核」里撤销。自动通过的行不用审。" },
  { title: "无来源预填", body: "原来源全部为无来源的 WFS 销售行，待审或退回时点空白采购价或头程的铅笔。系统先查本单历史流水，无可用记录再查领星订单商品明细。显示的是每件参考价，可能为预估值，请核对单据后修改或确认。取消不会保存，查不到可手录。已填项保留。" },
  { title: "批量 / 导入录成本", body: "批量：勾选要录的行（可以是不同本地 SKU），点「批量录成本」，弹窗按本地 SKU 分组（没有本地 SKU 的按 MSKU），每组填自己的采购价 / 头程 / 尾程，每一单各录一条（店铺 × MSKU × 订单号）；采购价、头程必填，组里有自发货订单再填尾程；只改一项用成本格上的铅笔。导入：点「导入录成本」下载模板，一行一条（店铺、MSKU、订单号必填，客户订单号或采购订单号都行；采购价 / 头程 / 尾程至少填一项；原因可不填），上传后先预览，标绿的行才录入，一次最多 500 行；失败的行在表格里改好重新上传再预览提交。这一单录过的再录会替换掉上次的（只替换这次填了的项）；这一单有已审核的行要先退回。系统不回写领星；录入后进待审，不自动通过。" },
  { title: "两个单号", body: "沃尔玛一个订单两个号：「采购订单号」是沃尔玛 PO 号，固定在最左、不能取消；「客户订单号」是账单（结算明细）上的订单号，默认显示，可在列设置里取消。两列都可以复制，订单号搜索两个号都认。极少数账单行没有客户订单号时，客户订单号列显示的是采购订单号（账单只给了这一个）。" },
  { title: "订单时间", body: "「订单时间」= 领星订单明细里的下单日期（北京时间的日期；按店铺 + 订单号对上，一单多行取最早），「结算时间」是账单交易日期。订单明细由每日销售同步顺带拉回，目前只有 2026-10-18 起的订单，更早的行先是空的，回填后会补上。" },
  { title: "导出", body: "「导出」按当前的筛选、搜索、排序和列设置里选中的列导出全部行（不只当前页），列的顺序和页面一致；「状态」列带初审 / 终审人和时间，「审核备注」列带最近一次审核和备注人。一次最多 5 万行，超过请先缩小筛选。Excel 里订单号、ItemID 按文字保存，金额是数字可以直接求和；时间按北京时间。" },
  { title: "重算", body: "账单、发货单、出库单同步后会自动重算受影响的期；也可以点「重算」。内容没变不写新版本；已初审 / 终审的行计算值变了不自动改状态，版本号 +1 并红字提示「审核后数据有变」，请撤销后重审。已结账的月不重算。" },
];

const EMPTY = "—";

/** 统计卡片：全部 + 各审核状态；图标用线条 SVG（公共卡片按 stroke 画图标，同 WFS 费用页） */
type StatKey = "all" | ReviewStatus;
const statIcon = (paths: string[]) => <svg viewBox="0 0 24 24" aria-hidden="true">{paths.map((d) => <path key={d} d={d} />)}</svg>;
const CIRCLE = "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z";
const STAT_ICON: Record<StatKey, ReactNode> = {
  all: statIcon(["M4 6h16", "M4 12h16", "M4 18h10"]),
  pending: statIcon([CIRCLE, "M12 7.5v5l3 2"]),
  auto: statIcon([CIRCLE, "m8 12.5 2.7 2.7L16.5 9.5"]),
  first_passed: statIcon([CIRCLE, "M10 8.5h2.5v7", "M10 15.5h5"]),
  final_passed: statIcon([CIRCLE, "M7.5 12.5 10 15l6.5-6.5", "M12.5 15l1 1 4-4"]),
  rejected: statIcon([CIRCLE, "m9 9 6 6", "m15 9-6 6"]),
};
const usd = (v: ApiMoney | null) => <MoneyCell value={n(v)} />;
function AverageHint({ line, field }: { line: ApiLine; field: AverageField }) {
  const suggestion = line.fixed_value_suggestion;
  const item = suggestion?.amounts[field];
  if (!suggestion || !item) return null;
  const symbol = item.unit?.currency_code === "USD" ? "$" : "¥";
  const range = `${suggestion.start} 至 ${suggestion.end}`;
  const details = item.unit
    ? `${range}，样本 ${Number(item.sample_quantity)} 件，均价 ${symbol}${Number(item.unit.amount).toFixed(2)}/件 × ${Number(item.applicable_quantity)} 件`
    : range;
  return (
    <Tooltip title={`同店 MSKU · ${details}。${item.reason ?? (item.can_prefill ? "点铅笔核实并保存单价" : "仅供核对，保留账单实额")}`}>
      <span className="fin-or__average">
        {item.total ? <><span>{symbol}{Number(item.total.amount).toFixed(2)}</span>
          <small>{item.reason ? "固定段·请核实" : "近三月均值·待审"}</small></> : <small>{item.reason}</small>}
      </span>
    </Tooltip>
  );
}

const cny = (v: ApiMoney | null) => <MoneyCell value={n(v)} currency="¥" />;

function statusTag(line: ApiLine): ReactNode {
  const meta = STATUS_TEXT[line.review_status];
  const who = (name: string | null | undefined, id: string | null) => name || id || "";
  const title = [
    line.first_reviewed_at ? `初审 ${who(line.first_reviewed_by_name, line.first_reviewed_by)} ${localTime(line.first_reviewed_at)}` : null,
    line.final_reviewed_at ? `终审 ${who(line.final_reviewed_by_name, line.final_reviewed_by)} ${localTime(line.final_reviewed_at)}` : null,
  ].filter(Boolean).join(" · ");
  return <Tooltip title={title || undefined}><Tag color={meta.color} bordered={false}>{meta.text}</Tag></Tooltip>;
}

/** 成本来源拆两列：来源类型（只列类型、不带件数，多种用顿号连）/ 单据号 */
function sourceKindCell(line: ApiLine): ReactNode {
  return sourceKindText(line.cost_sources) || EMPTY;
}
function sourceDocCell(line: ApiLine): ReactNode {
  const parts = sourceParts(line.cost_sources).filter((p) => p.ref);
  if (!parts.length) return EMPTY;
  return <span className="fin-or__stack">{parts.map((p) => <Typography.Text key={`${p.kind}|${p.ref}`} copyable={{ text: p.ref }}>{p.ref}</Typography.Text>)}</span>;
}

/** 自发货尾程格的悬停：出库单号、状态、算没算进去（原来在录成本抽屉里，PR-B 抽屉去掉后挪到这里） */
function lastLegSource(line: ApiLine): ReactNode {
  const outbound = line.cost_sources.flatMap((s) => s.outbound_order_nos ?? []);
  const notes = Array.from(new Set(line.cost_sources.map((s) => s.last_leg_note).filter((x): x is string => !!x)));
  if (!outbound.length && !notes.length) return undefined;
  return (
    <span className="fin-or__stack">
      {outbound.map((o) => <span key={o.no}>出库单 {o.no}（{o.status ?? "状态未知"}）{o.counted ? "" : "，未计入"}</span>)}
      {notes.map((note) => <span key={note}>{LAST_LEG_NOTE_TEXT[note] ?? note}</span>)}
    </span>
  );
}

/** 审核备注列：最近一次审核的备注；鼠标停留看哪一步、谁、什么时候 */
function noteCell(line: ApiLine): ReactNode {
  const last = line.last_action;
  if (!last) return EMPTY;
  const meta = `${actionText(last.stage, last.decision)} · ${last.actor_name || last.actor_id} · ${localTime(last.acted_at)}`;
  return (
    <Tooltip title={meta}>
      {last.comment ? <Typography.Text ellipsis className="fin-or__note">{last.comment}</Typography.Text> : <Typography.Text type="secondary">{actionText(last.stage, last.decision)}</Typography.Text>}
    </Tooltip>
  );
}

/** 审核弹窗：批量（勾选的行）或单行（行上的撤销）；退回原因必填，通过 / 撤销的备注可不填 */
interface ReviewDialog { stage: ReviewStage; decision: ReviewDecision; ids: string[]; single: boolean }

function Workbench({ periods }: { periods: ApiPeriod[] }) {
  const refresh = useOrderReviewRefresh();
  const [messageApi, holder] = message.useMessage();
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 5 * 60 * 1000 });
  const can = useMemo(() => ({
    costEntry: hasPermission(me.data?.permissions, PERMISSIONS.costEntry),
    review1: hasPermission(me.data?.permissions, PERMISSIONS.review1),
    review2: hasPermission(me.data?.permissions, PERMISSIONS.review2),
    recalc: hasPermission(me.data?.permissions, PERMISSIONS.recalc),
  }), [me.data?.permissions]);
  // 默认：最新回款日的全部店铺（Rocky 2026-12-02：期 = 回款日 + 店铺）
  const latestDate = periods[0]?.report_date;
  const latestKeys = useMemo(() => periods.filter((p) => p.report_date === latestDate).map((p) => periodValue(p.store_id, p.period_key)), [periods, latestDate]);
  const [filters, setFilters] = useState<LineFilters>({ ...DEFAULT_FILTERS, periods: latestKeys });
  const lines = useLines(filters);
  const types = useTransactionTypes();
  const [columnKeys, setColumnKeys] = useState<string[]>(readOrderReviewColumns);
  const [columnOpen, setColumnOpen] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [searchText, setSearchText] = useState("");
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchText, setBatchText] = useState("");
  const [dialog, setDialog] = useState<ReviewDialog>();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [batchCostOpen, setBatchCostOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [statisticsVisible, setStatisticsVisible] = useState(true);
  const [reviewKey] = useState(() => new ReviewRequestKey());

  const set = (patch: Partial<LineFilters>) => { setFilters((f) => ({ ...f, ...patch, page: 1 })); setSelected([]); };
  const rows = lines.data?.items ?? [];
  const selectedRows = rows.filter((r) => selected.includes(r.review_id));
  const storeNames = useMemo(() => new Map(periods.map((p) => [p.store_id, storeLabel(p)])), [periods]);
  const stores = useMemo(() => Array.from(storeNames).sort((a, b) => a[1].localeCompare(b[1], "zh-CN")), [storeNames]);
  /** 导入表格里的店铺：店铺名（期列表里的）或店铺编号都认 */
  const storeIdOf = (nameOrId: string): string | null => {
    const value = nameOrId.trim();
    if (storeNames.has(value)) return value;
    for (const [id, name] of storeNames) if (name === value || name.replace(/（店铺维表无此店）$/, "") === value) return id;
    return null;
  };
  const reportDates = useMemo(() => new Map(periods.map((p) => [`${p.store_id}|${p.period_key}`, p.report_date])), [periods]);
  // 期的下拉：每个结算日一行可一次选全部店铺，下面逐期可单独勾（Rocky 2026-12-08）
  const periodOptions = useMemo(() => periodPickerOptions(periods, filters.storeIds, latestDate), [periods, filters.storeIds, latestDate]);
  const periodPicked = useMemo(() => collapsePeriodValues(filters.periods, periods, filters.storeIds), [filters.periods, periods, filters.storeIds]);
  /** 换店铺时，已选的期只留这些店的（期 = 回款日 + 店铺），免得「已选 N 期」里混着看不到的店 */
  const pickStores = (storeIds: string[]) => {
    set({ storeIds, periods: filters.periods.filter((value) => !storeIds.length || storeIds.includes(parsePeriod(value).store_id)) });
  };
  const applySearch = (values: string[]) => {
    if (values.length > SEARCH_MAX) {
      void messageApi.warning(`一次最多搜 ${SEARCH_MAX} 个，已取前 ${SEARCH_MAX} 个`);
      values = values.slice(0, SEARCH_MAX);
    }
    set({ searchValues: values });
  };
  // 统计卡片和查询用同一组 (店铺, 期编号)
  const totals = useMemo(() => periods.filter((p) => (!filters.periods.length || filters.periods.includes(periodValue(p.store_id, p.period_key))) && (!filters.storeIds.length || filters.storeIds.includes(p.store_id))).reduce((acc, p) => ({
    pending: acc.pending + p.pending_count, auto: acc.auto + p.auto_count, first: acc.first + p.first_passed_count, final: acc.final + p.final_passed_count, rejected: acc.rejected + p.rejected_count,
  }), { pending: 0, auto: 0, first: 0, final: 0, rejected: 0 }), [periods, filters.periods, filters.storeIds]);

  const statCards: ManagementStatCardItem<StatKey>[] = [
    { key: "all", title: "全部", subtitle: "所选期、店铺的订单行", value: totals.pending + totals.auto + totals.first + totals.final + totals.rejected, unit: "行", tone: "normal", icon: STAT_ICON.all },
    { key: "pending", title: STATUS_TEXT.pending.text, subtitle: "要录成本或审核", value: totals.pending, unit: "行", tone: totals.pending ? "warning" : "success", icon: STAT_ICON.pending },
    { key: "auto", title: STATUS_TEXT.auto.text, subtitle: "不用人审", value: totals.auto, unit: "行", tone: "success", icon: STAT_ICON.auto },
    { key: "first_passed", title: STATUS_TEXT.first_passed.text, subtitle: "等终审", value: totals.first, unit: "行", tone: "normal", icon: STAT_ICON.first_passed },
    { key: "final_passed", title: STATUS_TEXT.final_passed.text, subtitle: "已完成", value: totals.final, unit: "行", tone: "success", icon: STAT_ICON.final_passed },
    { key: "rejected", title: STATUS_TEXT.rejected.text, subtitle: "要重新处理", value: totals.rejected, unit: "行", tone: totals.rejected ? "danger" : "normal", icon: STAT_ICON.rejected },
  ];
  const activeStat: StatKey = filters.statuses.length === 1 ? filters.statuses[0] : "all";
  /** 点卡片按审核状态筛选；再点一次同一张、或点「全部」取消 */
  const pickStat = (key: StatKey) => set({ statuses: key === "all" || key === activeStat ? [] : [key] });

  const act = async (work: () => Promise<unknown>, done: (result: unknown) => string) => {
    setBusy(true);
    try {
      const result = await work();
      void messageApi.success(done(result));
      setSelected([]);
      await refresh();
    } catch (error) {
      void messageApi.error(errorText(error));
    } finally {
      setBusy(false);
    }
  };
  const reviewNow = (ids: string[], stage: ReviewStage, decision: ReviewDecision, comment: string | undefined, confirmed: boolean) =>
    act(async () => {
      // 失败 / 超时后再点，内容没变就复用同一个请求编号；成功后才换（刘云龙 11-28 P2）
      const key = reviewKey.take(reviewSignature(ids, stage, decision, comment));
      const result = await postReview(ids, stage, decision, comment, confirmed, key);
      reviewKey.done();
      return result;
    }, (result) => {
      const r = result as { succeeded: number; failed: number; items: { message: string | null }[] };
      const firstError = r.items.find((i) => i.message)?.message;
      return `${actionText(stage, decision)} ${r.succeeded} 行${r.failed ? `，${r.failed} 行未成功${firstError ? `（${firstError}）` : ""}` : ""}`;
    });
  /** 批量审核 / 行上撤销都先弹窗填备注；弹窗里写明行数，≥ 20 行时这一步就是 PRP §5 的二次确认 */
  const openDialog = (stage: ReviewStage, decision: ReviewDecision, ids: string[], single = false) => { setNote(""); setDialog({ stage, decision, ids, single }); };
  const submitDialog = () => {
    if (!dialog) return;
    const comment = note.trim() || undefined;
    setDialog(undefined);
    setNote("");
    void reviewNow(dialog.ids, dialog.stage, dialog.decision, comment, dialog.ids.length >= BATCH_CONFIRM_THRESHOLD);
  };
  /** 导出：按当前筛选和排序，后端生成 Excel；超过 5 万行先提示缩小筛选 */
  const total = lines.data?.total ?? 0;
  const doExport = async () => {
    if (total > EXPORT_MAX) {
      void messageApi.warning(`符合条件的有 ${total} 行，超过 5 万行，请先缩小筛选再导出`);
      return;
    }
    setExporting(true);
    try {
      await exportLines(filters, columnKeys);
      void messageApi.success(`已导出 ${total} 行`);
    } catch (error) {
      void messageApi.error(errorText(error));
    } finally {
      setExporting(false);
    }
  };
  // 重算接口按店铺 × 期编号取交集：店铺取所选期的店铺（没选期时用所选店铺）
  const recalc = () => act(() => {
    const picked = filters.periods.map(parsePeriod);
    const storeIds = picked.length ? Array.from(new Set(picked.map((p) => p.store_id))) : filters.storeIds;
    return postRecalc(storeIds, Array.from(new Set(picked.map((p) => p.period_key))));
  }, (result) => {
    const r = result as { periods_total: number; items: { status: string }[] };
    const skipped = r.items.filter((i) => i.status === "skipped_closed").length;
    // 自动重算正在算的期这次没算（和自动重算互斥，重算修复 P0），稍后再点
    const busy = r.items.filter((i) => i.status === "skipped_busy").length;
    const notes = [skipped ? `${skipped} 期已结账跳过` : "", busy ? `${busy} 期自动重算正在算，稍后再试` : ""].filter(Boolean);
    return `已重算 ${r.periods_total - busy} 期${notes.length ? `（${notes.join("；")}）` : ""}`;
  });

  const all: Record<string, ProColumns<ApiLine>> = {
    order: { key: "order", title: "客户订单号", width: 170, render: (_, r) => <Typography.Text copyable={{ text: r.platform_order_no }}>{r.platform_order_no}</Typography.Text> },
    purchaseOrder: { key: "purchaseOrder", title: "采购订单号", width: 170, fixed: "left", render: (_, r) => (r.purchase_order_no ? <Typography.Text copyable={{ text: r.purchase_order_no }}>{r.purchase_order_no}</Typography.Text> : EMPTY) },
    orderLine: { key: "orderLine", title: "订单行号", width: 80, render: (_, r) => r.order_line_no },
    store: { key: "store", title: "店铺", width: 150, render: (_, r) => storeNames.get(r.store_id) ?? r.store_id },
    period: { key: "period", title: "回款日", width: 100, render: (_, r) => reportDates.get(`${r.store_id}|${r.period_key}`) ?? EMPTY },
    item: { key: "item", title: "ItemID", width: 120, render: (_, r) => r.item_id ?? EMPTY },
    msku: { key: "msku", title: "MSKU", width: 130, render: (_, r) => r.msku ?? EMPTY },
    sku: { key: "sku", title: "SKU", width: 110, render: (_, r) => r.sku ?? EMPTY },
    gtin: { key: "gtin", title: "GTIN", width: 130, render: (_, r) => r.gtin ?? EMPTY },
    owner: { key: "owner", title: "负责人", width: 90, render: (_, r) => r.owner_id ?? EMPTY },
    kind: { key: "kind", title: "类型", width: 70, render: (_, r) => KIND_TEXT[r.line_kind] },
    fulfillment: { key: "fulfillment", title: "发货类型", width: 80, render: (_, r) => FULFILLMENT_TEXT[r.fulfillment_type] },
    qty: { key: "qty", title: "件数", width: 60, align: "right", render: (_, r) => Number(r.quantity) },
    orderTime: { key: "orderTime", title: "订单时间", width: 100, render: (_, r) => r.order_date ?? EMPTY },
    posted: { key: "posted", title: "结算时间", width: 100, render: (_, r) => r.posted_date ?? EMPTY },
    types: { key: "types", title: "交易类型", width: 220, render: (_, r) => r.transaction_types.map((t) => types.data?.find((x) => x.code === t)?.name_zh ?? t).join("；") },
    sales: { key: "sales", title: "销售", width: 90, align: "right", render: (_, r) => usd(r.sales) },
    refund: { key: "refund", title: "退款", width: 90, align: "right", render: (_, r) => usd(r.refund) },
    promotion: { key: "promotion", title: "促销折扣", width: 90, align: "right", render: (_, r) => usd(r.promotion) },
    commission: { key: "commission", title: "佣金", width: 90, align: "right", render: (_, r) => usd(r.commission) },
    returnFee: { key: "returnFee", title: "退货处理费", width: 90, align: "right", render: (_, r) => usd(r.return_fee) },
    tax: { key: "tax", title: "税费代收代缴", width: 100, align: "right", render: (_, r) => usd(r.tax_withheld) },
    wfsFee: { key: "wfsFee", title: "WFS 配送费", width: 100, align: "right", render: (_, r) => <Tooltip title="WFS 订单尾程：只展示，不计入货本"><span>{usd(r.wfs_fulfillment_fee)}</span></Tooltip> },
    mcfFee: { key: "mcfFee", title: "MCF 费", width: 90, align: "right", render: (_, r) => usd(r.mcf_fee) },
    settlement: { key: "settlement", title: "结算净额", width: 100, align: "right", render: (_, r) => usd(r.settlement_amount) },
    purchase: { key: "purchase", title: "采购价 ¥", width: 120, align: "right", render: (_, r) => <CostCell line={r} field="purchase" canEdit={can.costEntry} value={r.purchase ? cny(r.purchase) : r.fixed_value_suggestion?.amounts.purchase ? <AverageHint line={r} field="purchase" /> : EMPTY} onSaved={() => void refresh()} /> },
    head: { key: "head", title: "头程 ¥", width: 120, align: "right", render: (_, r) => <CostCell line={r} field="head" canEdit={can.costEntry} value={r.head ? cny(r.head) : r.fixed_value_suggestion?.amounts.head ? <AverageHint line={r} field="head" /> : EMPTY} onSaved={() => void refresh()} /> },
    lastLeg: { key: "lastLeg", title: "尾程 ¥", width: 120, align: "right", render: (_, r) => (r.fulfillment_type === "wfs" ? <Tooltip title="WFS 订单尾程见「WFS 配送费」列"><span>{EMPTY}</span></Tooltip> : (
      <Tooltip title={lastLegSource(r)}><span><CostCell line={r} field="last_leg" canEdit={can.costEntry} value={r.last_leg ? cny(r.last_leg) : r.fixed_value_suggestion?.amounts.last_leg ? <AverageHint line={r} field="last_leg" /> : EMPTY} onSaved={() => void refresh()} /></span></Tooltip>
    )) },
    sourceKind: { key: "sourceKind", title: "来源类型", width: 110, render: (_, r) => sourceKindCell(r) },
    sourceDoc: { key: "sourceDoc", title: "单据号", width: 190, render: (_, r) => sourceDocCell(r) },
    costTotal: { key: "costTotal", title: "货本合计 ¥", width: 100, align: "right", render: (_, r) => (r.cost_total ? <Typography.Text strong>{cny(r.cost_total)}</Typography.Text> : EMPTY) },
    costUsd: { key: "costUsd", title: "货本 $", width: 90, align: "right", render: (_, r) => (r.fx_status === "missing" ? <Tag color="gold" bordered={false}>汇率缺失</Tag> : r.cost_total_usd ? usd(r.cost_total_usd) : EMPTY) },
    fx: { key: "fx", title: "汇率", width: 80, render: (_, r) => r.fx_rate ?? EMPTY },
    profit: { key: "profit", title: "利润 $", width: 90, align: "right", render: (_, r) => (r.profit_usd ? <MoneyCell value={n(r.profit_usd)} tone="profit" /> : EMPTY) },
    reasons: { key: "reasons", title: "待审原因", width: 220, render: (_, r) => (
      <>
        {r.pending_entry ? <Tooltip title="这一行录过成本、还没按它重算完；格子里先显示录入的值，货本合计、利润稍后更新。重算完之前不能审核通过"><Tag color="blue" bordered={false}>录入待重算</Tag></Tooltip>
          : r.recalc_pending && <Tooltip title="这一期在等后台重算（录成本或同步之后），成本可能还是旧的；算完再审，免得审完又被标「审核后数据有变」"><Tag color="blue" bordered={false}>重算中</Tag></Tooltip>}
        {r.review_reasons.includes(CHANGED_AFTER_REVIEW) && <Tooltip title="审核后计算值有变，请撤销后重审"><Tag color="red" bordered={false}>审核后数据有变</Tag></Tooltip>}
        {Array.from(new Set(r.cost_sources.map((s) => s.last_leg_note).filter((x): x is string => !!x))).map((leg) => <Tooltip key={leg} title="自发货尾程没法自动算，请核实出库单后在「录成本」里手填"><Tag color="gold" bordered={false}>{LAST_LEG_NOTE_TEXT[leg] ?? leg}</Tag></Tooltip>)}
        {r.reasons.length ? r.reasons.map((x) => <Tag key={x} color="orange" bordered={false}>{REASON_TEXT[x] ?? x}</Tag>) : r.auto_passed ? <Tag color="green" bordered={false}>自动通过</Tag> : r.review_reasons.length ? null : EMPTY}
      </>
    ) },
    costEntry: { key: "costEntry", title: "成本录入人 / 时间", width: 160, render: (_, r) => (r.cost_entry ? `${r.cost_entry.actor_name || r.cost_entry.actor_id} · ${localTime(r.cost_entry.created_at)}` : EMPTY) },
    note: { key: "note", title: "审核备注", width: 180, render: (_, r) => noteCell(r) },
    version: { key: "version", title: "版本", width: 70, render: (_, r) => `${r.version} / 算 ${r.calc_version}` },
    status: { key: "status", title: "状态", width: 210, fixed: "right", render: (_, r) => {
      const undo = revertStage(r.review_status, can);
      return (
        <Space size={4}>
          {statusTag(r)}
          {undo && <Button size="small" type="link" onClick={(e) => { e.stopPropagation(); openDialog(undo, "revert", [r.review_id], true); }}>{actionText(undo, "revert")}</Button>}
        </Space>
      );
    } },
  };
  // 点表头排序（后端排序）：只有能在后端排序的列才可点
  const sortOf = (key: string) => OR_SORT_FIELDS[key];
  const shown = columnKeys.flatMap((key) => {
    const column = all[key];
    if (!column) return [];
    const field = sortOf(key);
    if (!field) return [column];
    const order = filters.sortBy === field ? (filters.sortOrder === "asc" ? "ascend" : "descend") : null;
    return [{ ...column, sorter: true, sortOrder: order, sortDirections: ["descend", "ascend"] } as ProColumns<ApiLine>];
  });
  const onSort = (key: string, order: "ascend" | "descend" | null) => {
    const field = sortOf(key);
    if (!field || !order) set({ sortBy: DEFAULT_FILTERS.sortBy, sortOrder: DEFAULT_FILTERS.sortOrder });
    else set({ sortBy: field, sortOrder: order === "ascend" ? "asc" : "desc" });
  };

  // PRP §7A：无 action 权限的按钮不显示（后端仍按权限 403）
  const selectedIds = selectedRows.map((r) => r.review_id);
  const batch = [
    ...(can.review1 ? [
      { key: "first_pass", label: "批量初审通过", onClick: () => openDialog("first", "pass", selectedIds) },
      { key: "first_reject", label: "退回（初审）", danger: true, onClick: () => openDialog("first", "reject", selectedIds) },
      { key: "first_revert", label: "撤销初审", onClick: () => openDialog("first", "revert", selectedIds) },
    ] : []),
    ...(can.review2 ? [
      { key: "final_pass", label: "批量终审通过", onClick: () => openDialog("final", "pass", selectedIds) },
      { key: "final_reject", label: "退回（终审）", danger: true, onClick: () => openDialog("final", "reject", selectedIds) },
      { key: "final_revert", label: "撤销终审", onClick: () => openDialog("final", "revert", selectedIds) },
    ] : []),
  ];
  const noteRequired = dialog?.decision === "reject";
  const pendingInDialog = dialog ? rows.filter((r) => r.recalc_pending && !r.pending_entry && dialog.ids.includes(r.review_id)).length : 0;
  // 录过成本还没重算的行，通过会被后端拦（RECALC_PENDING），先在确认框里说清楚
  const entryPendingInDialog = dialog?.decision === "pass" ? rows.filter((r) => r.pending_entry && dialog.ids.includes(r.review_id)).length : 0;
  const missingTranslation = (types.data ?? []).filter((t) => !t.translated);

  return (
    <>
      {holder}
      {missingTranslation.length > 0 && <Alert className="fin-or__alert" type="warning" showIcon message={`有 ${missingTranslation.length} 种交易类型还没有中文名（${missingTranslation.map((t) => t.name_en).join("、")}），请通知代码维护补翻译`} />}
      {lines.error && <Alert className="fin-or__alert" type="error" showIcon message={errorText(lines.error)} action={<Button size="small" onClick={() => void lines.refetch()}>重新加载订单</Button>} />}
      <FinanceBoardFrame
        title="订单审核"
        preview={false}
        loading={lines.isPending}
        subtitle={statisticsVisible ? undefined : `待审 ${totals.pending} · 自动通过 ${totals.auto} · 初审通过 ${totals.first} · 终审通过 ${totals.final} · 退回 ${totals.rejected}`}
        summary={statisticsVisible ? <ManagementStatCards<StatKey> ariaLabel="订单审核统计" className="fin-or__cards" cards={statCards} activeKey={activeStat} onCardClick={pickStat} /> : undefined}
        toolbar={<>
          <ReportFacetSelect mode="multiple" ariaLabel="期" placeholder="全部期" unit="项" value={periodPicked} popupWidth={320}
            options={periodOptions} onChange={(v) => set({ periods: expandPeriodValues((v as string[] | undefined) ?? [], periods, filters.storeIds) })} />
          <ReportFacetSelect mode="multiple" ariaLabel="店铺" placeholder="店铺" unit="家" value={filters.storeIds} popupWidth={260}
            options={stores.map(([value, label]) => ({ value, label }))} onChange={(v) => pickStores((v as string[] | undefined) ?? [])} />
          <ReportFacetSelect mode="multiple" ariaLabel="发货类型" placeholder="发货类型" unit="种" value={filters.fulfillmentTypes} showSearch={false}
            options={(Object.keys(FULFILLMENT_TEXT) as FulfillmentType[]).map((value) => ({ value, label: FULFILLMENT_TEXT[value] }))} onChange={(v) => set({ fulfillmentTypes: (v as FulfillmentType[] | undefined) ?? [] })} />
          <ReportFacetSelect mode="multiple" ariaLabel="状态" placeholder="状态" unit="项" value={filters.statuses} showSearch={false}
            options={(Object.keys(STATUS_TEXT) as ReviewStatus[]).map((value) => ({ value, label: STATUS_TEXT[value].text }))} onChange={(v) => set({ statuses: (v as ReviewStatus[] | undefined) ?? [] })} />
          <ReportFacetSelect mode="multiple" ariaLabel="待审原因" placeholder="待审原因" unit="项" value={filters.reasons} popupWidth={280}
            options={[...REASON_FILTER.map((value) => ({ value: value as string, label: REASON_TEXT[value] })), { value: CHANGED_AFTER_REVIEW, label: "审核后数据有变" }]} onChange={(v) => set({ reasons: (v as Reason[] | undefined) ?? [] })} />
          <ReportFacetSelect mode="multiple" ariaLabel="成本来源类型" placeholder="成本来源类型" unit="种" value={filters.sourceKinds} showSearch={false}
            options={(Object.keys(SOURCE_FILTER_TEXT) as SourceKind[]).map((value) => ({ value, label: SOURCE_FILTER_TEXT[value] }))} onChange={(v) => set({ sourceKinds: (v as SourceKind[] | undefined) ?? [] })} />
          <ReportFacetSelect ariaLabel="有无源单" placeholder="有无源单" value={filters.hasSource} showSearch={false}
            options={(["yes", "no"] as const).map((value) => ({ value, label: HAS_SOURCE_TEXT[value] }))} onChange={(v) => set({ hasSource: v === "yes" || v === "no" ? v : undefined })} />
          <ReportFacetSelect mode="multiple" ariaLabel="销售 / 退款 / MCF" placeholder="销售 / 退款 / MCF" unit="项" value={filters.lineKinds} showSearch={false}
            options={(Object.keys(KIND_TEXT) as LineKind[]).map((value) => ({ value, label: KIND_TEXT[value] }))} onChange={(v) => set({ lineKinds: (v as LineKind[] | undefined) ?? [] })} />
          <ReportFacetSelect mode="multiple" ariaLabel="交易类型" placeholder="交易类型" unit="种" value={filters.transactionTypes} popupWidth={320}
            options={(types.data ?? []).map((t) => ({ value: t.code, label: `${t.name_zh ?? "（未翻译）"}（${t.name_en}）` }))} onChange={(v) => set({ transactionTypes: (v as string[] | undefined) ?? [] })} />
          <Space.Compact>
            <Select aria-label="搜索字段" className="fin-or__search-field" value={filters.searchField} popupMatchSelectWidth={false}
              options={(Object.keys(SEARCH_FIELD_TEXT) as SearchField[]).map((value) => ({ value, label: SEARCH_FIELD_TEXT[value] }))}
              onChange={(field: SearchField) => { setSearchText(""); set({ searchField: field, searchValues: [] }); }} />
            <Input.Search allowClear aria-label="搜索内容" className="fin-or__search" placeholder={filters.searchValues.length > 1 ? `已批量输入 ${filters.searchValues.length} 个` : "搜索内容；多个用空格或逗号隔开"}
              value={searchText} onChange={(e) => setSearchText(e.target.value)} onSearch={(text) => applySearch(splitSearch(text))} />
            <Button onClick={() => { setBatchText(filters.searchValues.join("\n")); setBatchOpen(true); }}>批量</Button>
          </Space.Compact>
          <ResetButton onClick={() => { setFilters({ ...DEFAULT_FILTERS, periods: latestKeys }); setSearchText(""); setSelected([]); }} />
          <Space className="finance-board__toolbar-actions" size={8}>
            <Button icon={statisticsVisible ? <EyeInvisibleOutlined aria-hidden="true" /> : <EyeOutlined aria-hidden="true" />} onClick={() => setStatisticsVisible((visible) => !visible)}>
              {statisticsVisible ? "隐藏统计" : "显示统计"}
            </Button>
            <Tooltip title={`按当前筛选、排序和所选列导出全部行（最多 ${EXPORT_MAX / 10000} 万行）`}>
              <Button icon={<DownloadOutlined aria-hidden="true" />} loading={exporting} disabled={!total} onClick={() => void doExport()}>导出</Button>
            </Tooltip>
            {can.costEntry && <Tooltip title="勾选的行按本地 SKU 分组，每组填自己的价格（一律按修正，原因可不填）"><Button disabled={!selectedRows.length} loading={busy} onClick={() => setBatchCostOpen(true)}>批量录成本（{selectedRows.length}）</Button></Tooltip>}
            {can.costEntry && <Button onClick={() => setImportOpen(true)}>导入录成本</Button>}
            <RecalcControl canChange={can.recalc} />
            {can.recalc && <Tooltip title="按当前选的期 / 店铺重算（已结账的月跳过）"><Button icon={<ReloadOutlined aria-hidden="true" />} loading={busy} onClick={() => void recalc()}>重算</Button></Tooltip>}
            {batch.length > 0 && <Dropdown menu={{ items: batch }} disabled={!selectedRows.length}><Button loading={busy}>批量审核（{selectedRows.length}）</Button></Dropdown>}
            <Button aria-label="列配置" icon={<SettingOutlined aria-hidden="true" />} onClick={() => setColumnOpen(true)} />
          </Space>
        </>}
      >
        <BoardTable<ApiLine>
          label="订单审核" resizeKey="finance-order-review:lines" rowKey="review_id" rows={rows} columns={shown}
          emptyTitle={lines.isPending ? "正在加载" : "没有符合条件的订单行"} emptyText={lines.isPending ? "正在按当前筛选取数，请稍候" : "换个筛选条件试试；某期没有数据时，先同步沃尔玛账单并重算"}
          onSort={onSort}
          rowSelection={{ selectedRowKeys: selected, onChange: (keys) => setSelected(keys as string[]) }}
          serverPage={{ current: filters.page, pageSize: filters.pageSize, total, pageSizeOptions: PAGE_SIZE_OPTIONS, onChange: (p, size) => setFilters((f) => ({ ...f, page: p, pageSize: size })) }}
        />
      </FinanceBoardFrame>
      <RuntimeColumnConfigDrawer open={columnOpen} groups={OR_COLUMN_GROUPS} fixedKeys={OR_FIXED_KEYS} defaultKeys={OR_DEFAULT_KEYS} appliedKeys={columnKeys}
        onApply={(keys) => { setColumnKeys(keys); writeOrderReviewColumns(keys); }} onClose={() => setColumnOpen(false)} onSaveTemplate={() => void messageApi.info("列配置只记在本浏览器")} />
      <BatchCostModal rows={selectedRows} open={batchCostOpen} onClose={() => setBatchCostOpen(false)} onDone={() => { setSelected([]); void refresh(); }} />
      <ImportCostDrawer open={importOpen} storeIdOf={storeIdOf} onClose={() => setImportOpen(false)} onDone={() => void refresh()} />
      <Modal open={batchOpen} title={`批量搜索 · ${SEARCH_FIELD_TEXT[filters.searchField]}`} okText="搜索" onCancel={() => setBatchOpen(false)}
        onOk={() => { const values = splitSearch(batchText); setSearchText(values.length === 1 ? values[0] : ""); applySearch(values); setBatchOpen(false); }}>
        <Input.TextArea rows={10} value={batchText} onChange={(e) => setBatchText(e.target.value)}
          placeholder={`一行一个${SEARCH_FIELD_TEXT[filters.searchField]}，也可以用空格或逗号隔开；一次最多 ${SEARCH_MAX} 个，多个时按完全相同匹配`} />
        <Typography.Text type="secondary">已输入 {splitSearch(batchText).length} 个</Typography.Text>
      </Modal>
      <Modal open={!!dialog} title={dialog ? `${dialog.single ? "" : "批量"}${actionText(dialog.stage, dialog.decision)} · 将处理 ${dialog.ids.length} 行` : ""}
        okText={dialog ? actionText(dialog.stage, dialog.decision) : "确定"} okButtonProps={{ danger: noteRequired, disabled: noteRequired && !note.trim() }}
        onOk={submitDialog} onCancel={() => { setDialog(undefined); setNote(""); }}>
        {dialog && dialog.ids.length >= BATCH_CONFIRM_THRESHOLD && <Alert className="fin-or__alert" type="warning" showIcon message={`一次操作 ${dialog.ids.length} 行（≥ ${BATCH_CONFIRM_THRESHOLD} 行），确认后提交`} />}
        {pendingInDialog > 0 && <Alert className="fin-or__alert" type="warning" showIcon message={`其中 ${pendingInDialog} 行还在重算中，成本可能是旧的；现在审，算完可能被标「审核后数据有变」，建议等重算完再审`} />}
        {entryPendingInDialog > 0 && <Alert className="fin-or__alert" type="warning" showIcon message={`其中 ${entryPendingInDialog} 行刚录过成本、还没重算完，这几行这次不会通过；等「录入待重算」消失后再审`} />}
        <Input.TextArea aria-label={noteRequired ? "退回原因" : "审核备注"} rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)}
          placeholder={noteRequired ? "退回原因（必填，写到每一行）" : "审核备注（可不填，写到每一行）"} />
      </Modal>
    </>
  );
}

function FinanceOrderReviewPage({ page }: { page: NavigationPage }) {
  const periods = usePeriods();
  return (
    <PageShell page={page} headerActions={<HelpButton title="订单审核" sections={HELP} />}>
      {periods.data ? <Workbench periods={periods.data} /> : (
        <FinanceBoardFrame title="订单审核" preview={false} loading={periods.isPending && !periods.error} subtitle="">
          <Alert type={periods.error ? "error" : "info"} showIcon message={periods.error ? errorText(periods.error) : "正在读取期列表"}
            action={periods.error && <Button size="small" onClick={() => void periods.refetch()}>重新加载账期</Button>} />
        </FinanceBoardFrame>
      )}
    </PageShell>
  );
}

export default FinanceOrderReviewPage;
