import { ITS_FEE_NAME, walmartFeeName } from "../walmartFeeNames";
/**
 * 财务 · WFS 费用明细（Rocky 2026-11-12）：一个 tab、一张表、一列费用类型。
 * - 展示已经归属到商品的全部 WFS 费用：结算报表里的服务费各类 + 退货处理费、仓储费、入库运费；配送费不进。
 * - 顶部「导入」上传入库运输报告（所有店铺都可以）；「立即拉取」一键拉所有能拉的店今天该有的报表（WF-2，不选店不选期，今天拉过的跳过）、「拉取记录」看每份报表拉到哪一步；「导出」当前页。
 * - 拉取提示条：店铺公共网关未就绪、近 7 天拉取失败、最近一次运行失败。
 * - 表格上方提示条：和领星账单按 店铺 × 账单期 × 费用类型 核对不一致的；财务看过可以标「已核实」。
 * - 行内「调整」：无 GTIN 的费用改分摊 / 记公司，必填原因，留痕。
 * 全部读写 /api/finance/wfs-fees，没有本地预览数据。
 */
import { Alert, Button, Input, Space, Tag, Tooltip, Typography, message } from "antd";
import type { ProColumns } from "@ant-design/pro-components";
import { EyeInvisibleOutlined, EyeOutlined, SettingOutlined } from "@ant-design/icons";
import ManagementStatCards, { type ManagementStatCardItem } from "@/components/report-table/ManagementStatCards";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import PageShell from "@/components/page/PageShell";
import { REPORT_TABLE_DEFAULT_PAGE_SIZE } from "@/components/report-table/pagination";
import ResetButton from "@/components/report-table/ResetButton";
import ReportFacetSelect from "@/shared/report-filters";
import type { NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import { hasPermission } from "@/shared/permissions/mockAccess";
import FinanceBoardFrame, { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import { useSearchParams } from "react-router-dom";
import BackfillButton from "./BackfillButton";
import { periodRange } from "./periodPicker";
import { PeriodDetail, PeriodList } from "./PeriodBoard";
import AmountDialog from "./AmountDialog";
import AdjustModal from "./AdjustModal";
import ChecksBar from "./ChecksBar";
import ImportDrawer from "./ImportDrawer";
import { PullAlerts, PullButton, PullRecordsDrawer } from "./ReportSync";
import { WFS_COLUMN_GROUPS, WFS_DEFAULT_KEYS, WFS_FIXED_KEYS, readWfsColumns, writeWfsColumns } from "./wfsColumns";
import { exportLines } from "./wfsExport";
import {
  ATTRIBUTION_GROUP, ATTRIBUTION_GROUP_CODES, ATTRIBUTION_GROUP_TEXT, ATTRIBUTION_TEXT, SOURCE_TEXT, SPLIT_TEXT, attributionParam, detailText, num, reasonText, useBillPeriods, useFeeTypes, useLines, useReportSync, useSummary, useWfsRefresh, wfsErrorText,
  type ApiLine, type AttributionGroup, type FeeSource, type JobStatus, type LineFilter,
} from "./wfsFeesApi";
import "./wfs-fees.css";

const HELP: HelpSection[] = [
  { title: "岗位与范围", body: "需页面、金额、primary 和店铺权限。金额编辑、差异确认、标核实分别授权。普通账号经办不能自审，初终审不能同人。撤销金额和两级撤审分别授权。" },
  { title: "账期对账", body: "选结算日可查看同日多店。点详情查看整期明细，点分类差异查看各项金额。整期差额按账单减报表计算，绝对差小于 0.015 美元认定总额一致。总额一致仍可有分类差异。缺报表需先补齐。核实只记原因，不修改金额。" },
  { title: "这页做什么", body: "沃尔玛 WFS 收的各项费用，按店铺、账单期、费用类型落到每个商品（ITEM ID）上，给结算利润、订单审核取数。一张表，「费用类型」一列区分。" },
  { title: "费用范围", body: `结算报表里的服务费（费用返还、丢失赔付、${ITS_FEE_NAME}、移除、弃置、找回冲回、新卖家补贴返还、仓内损坏赔付、退货中心弃置、预处理、多渠道履约、其他扣费）+ 退货处理费；仓储费（仓储费报表，按 GTIN）；入库运输费（入库运输报告，按货件分到商品）。配送费不进这张表。` },
  { title: "金额", body: "我方视角，美元：正数 = Walmart 付给我们（赔付 / 返还），负数 = 扣费。" },
  { title: "归属", body: "三档：已到商品（GTIN 对上商品，或按规则分摊到了商品）、待处理（GTIN 对不上、等货件明细还没分摊、分摊基数对不上待核）、记公司（不分到商品，比如仓储费争议退款）。细分原因在「依据」列。分摊规则：入库运费按货件商品实发数量分（没有实发按申报），入库运费多收退款按该货件的比例分，新卖家补贴按明细期间（配送费 = 无逐行折扣原价 × 10%，仓储费 = 各 SKU 仓储费原价 × 10%）。" },
  { title: "两个单号", body: "沃尔玛一个订单两个号。费用报表只给采购订单号（PO 号），「客户订单号」是系统按 店铺 + PO 号 从账单明细（没有再从领星订单明细）反查来的；入库运费那类填的是货件号，不是订单，客户订单号为空。" },
  { title: "分摊行", body: "一笔费用分到多个商品时，表里按分到的商品一行一行列（店铺、日期、类型、货件号同原行，商品和金额是各自的），「分摊」列标 第几份/共几份，几份合计 = 原金额。导出也是这样。" },
  { title: "账单期", body: "每笔费用按扣费周（周五）归到领星沃尔玛账单的那一期；按天出账的退货类按交易日；仓储按正式账单覆盖的日期匹配，入库按账期止日。归期依据在明细列里。" },
  { title: "核对", body: "表格上方列出和领星账单对不上的 店铺 × 账单期 × 费用类型。常见原因：期末一天时区差（两期合计相等）、报表漏行、领星没有的新类型。财务核实后点「已核实」写原因，下次金额变了会重新标出。" },
  { title: "自动拉取", body: "系统每天自动向沃尔玛要报表（经 Walmart 公共网关 V3）：结算报表每天拉最近 45 天，仓储费按洛杉矶时间检查最近 45 天内结束的完整周（周六至周五），逐店补齐未覆盖日期，正式账单到达后自动对账；生成好后自动导入这张表，导入按 Reference 去重，重拉不会多出行。点「立即拉取」= 现在就拉一次，不用选店、选期：拉所有能拉的店（已启用公共网关且获授权的店铺）今天该有的报表，今天已经拉过的跳过；确认框里写着几家店、哪几类。沃尔玛生成报表要一段时间，系统会接着看，不用一直点。「拉取记录」看每份报表拉到哪一步、失败原因。线路未就绪或拉取失败会在表格上方提示。开关在任务中心「沃尔玛 WFS 费用报表自动拉取」。" },
  { title: "导入", body: "上传卖家后台下载的入库运输报告（CSV 或 ZIP）。系统从报告读取账期，认不出店铺时可选店重传。同店同账期重传会覆盖原明细，账期部分重叠会拒收。" },
  { title: "调整", body: "无 GTIN 的费用，点「调整」改分摊（分到哪些商品、各多少，合计要等于原金额）或记公司，必填原因，留痕；调整过的行不会被重新导入覆盖。" },
];

/** 中文在上、原始英文在下（小字浅色）——页面上所有报表原文都这样显示（Rocky 11-13） */
const Bi = ({ zh, en }: { zh: string; en?: string }) => (
  <span className="fin-wfs__bi">{zh}{en && en !== zh ? <><br /><Typography.Text type="secondary" className="fin-wfs__sub">{en}</Typography.Text></> : null}</span>
);

const GROUP_COLOR: Record<AttributionGroup, string> = { done: "green", todo: "orange", company: "default" };
const PAGE_SIZE = REPORT_TABLE_DEFAULT_PAGE_SIZE;
type StatKey = "all" | AttributionGroup;
// 卡片图标用线条 SVG（公共卡片样式按 stroke 画图标，antd 实心图标会显示成空白），同 Listing 管理
const statIcon = (paths: string[]) => <svg viewBox="0 0 24 24" aria-hidden="true">{paths.map((d) => <path key={d} d={d} />)}</svg>;
const STAT_ICON: Record<StatKey, ReactNode> = {
  all: statIcon(["M12 3v18", "M16.5 7.5c-.8-1.2-2.5-2-4.5-2-2.5 0-4.5 1.3-4.5 3.2 0 4.3 9 2.3 9 6.6 0 1.9-2 3.2-4.5 3.2-2.1 0-3.9-.8-4.7-2.1"]),
  done: statIcon(["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "m8 12.5 2.7 2.7L16.5 9.5"]),
  todo: statIcon(["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "M12 7.5v5.5", "M12 16.5h.01"]),
  company: statIcon(["M4 21h16", "M6 21V8l6-4 6 4v13", "M10 21v-5h4v5", "M9 11h.01M15 11h.01"]),
};
const usd = (value: number) => `${value < 0 ? "-" : ""}$${Math.abs(value).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

/**
 * 表格一行：原行没有分摊就是它自己；有分摊的原行不单独显示，按分摊子行展开成多行，
 * 每行带原行的店铺 / 日期 / 类型 / 货件号，商品和金额是子行自己的（合计 = 原行）；「分摊」列标 第几份/共几份。
 */
export interface Row extends Omit<ApiLine, "children"> {
  key: string; storeCode: string; typeName: string; amount: number | null;
  /** 原行 id（分摊行调整时用） */
  parentId: string; share?: string; shareBasis?: string;
}

function FinanceWfsFeesPage({page}: {page: NavigationPage}) {
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 0, refetchOnMount: "always" });
  const client = useQueryClient();
  useEffect(() => {
    if (me.isFetching || me.isError) {
      client.removeQueries({ queryKey: ["finance-wfs-fees"] });
    }
  }, [client, me.isFetching, me.isError]);
  if (me.isPending || me.isFetching) return <PageShell page={page}>正在核对权限…</PageShell>;
  if (me.isError || !me.data || !hasPermission(me.data?.permissions, "page:finance:wfs-fees:view") || !hasPermission(me.data?.permissions, "field:finance:wfs-fees:amount")) {
    return <PageShell page={page}><Alert type="warning" showIcon message="无法读取 WFS 费用" description="请联系管理员核对页面、账期金额字段和店铺范围。" /></PageShell>;
  }
  return <AuthorizedFees key={JSON.stringify([me.data.id, me.data.permissions])} page={page} />;
}

function AuthorizedFees({page}: {page: NavigationPage}) {
  const [params] = useSearchParams();
  const identity = ["view","store","key","fee"].map(k=>params.get(k));
  return <Workbench key={JSON.stringify(identity)} page={page} />;
}

function Workbench({ page }: { page: NavigationPage }) {
  const [params, navigate] = useSearchParams();
  const view = params.get("view") ?? "periods";
  const list = view === "periods";
  const scoped = !list && !!params.get("store") && params.has("key");
  const fixed = scoped ? {store_id: params.get("store")!, report_key: params.get("key") || undefined, unassigned: !params.get("key")} : {};
  const fee = params.get("fee") || undefined;
  const [filter, setFilter] = useState<LineFilter>({ ...fixed, fee_type: fee, page: 1, page_size: PAGE_SIZE });
  const [q, setQ] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [adjusting, setAdjusting] = useState<Row>();
  const [columnKeys, setColumnKeys] = useState<string[]>(readWfsColumns);
  const [columnConfigOpen, setColumnConfigOpen] = useState(false);
  const [statisticsVisible, setStatisticsVisible] = useState(!scoped);
  const applyColumns = (keys: string[]) => { setColumnKeys(keys); writeWfsColumns(keys); setColumnConfigOpen(false); };
  // 筛选都可多选（Rocky 11-13）：页面上存数组，传接口时逗号拼接
  const [picked, setPicked] = useState<{ stores: string[]; periods: string[]; types: string[]; sources: FeeSource[]; groups: AttributionGroup[]; splits: string[] }>({ stores: [], periods: [], types: fee ? [fee] : [], sources: [], groups: [], splits: [] });
  const join = (values: string[]) => (values.length ? values.join(",") : undefined);
  const [messageApi, messageHolder] = message.useMessage();
  const types = useFeeTypes();
  const periods = useBillPeriods();
  const lines = useLines(filter, view === "lines");
  const adjustingLine = adjusting ? (lines.data?.items ?? []).find((l) => l.id === adjusting.parentId) : undefined;
  const summary = useSummary(filter, view === "lines");
  const refresh = useWfsRefresh();
  const reportSync = useReportSync();
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 5 * 60 * 1000 });
  const [amountLine,setAmountLine] = useState<ApiLine>();
  const canImport = hasPermission(me.data?.permissions, "action:finance:wfs-fees:import");
  const canVerify = hasPermission(me.data?.permissions, "action:finance:wfs-fees:check-verify");
  const canRevoke = hasPermission(me.data?.permissions, "action:finance:wfs-fees:amount-revoke");
  const canEdit = hasPermission(me.data?.permissions, "action:finance:wfs-fees:amount-edit");
  const canAdjust = hasPermission(me.data?.permissions, "action:finance:wfs-fees:adjust");
  const canPull = hasPermission(me.data?.permissions, "action:finance:wfs-fees:sync");
  const detailPeriod = periods.data?.find((p) => p.store_id === params.get("store") && p.report_key === params.get("key"));
  const selectedPeriods = new Set(list ? params.getAll("period") : picked.periods);
  const selectedStores = list ? params.getAll("store_id") : picked.stores;
  const backfill = canPull && ["integrations:read", "integrations:execute", "action:data-center:task-center:execute"].every((key) => hasPermission(me.data?.permissions,key)) && (
    <BackfillButton enabled={reportSync.data?.enabled}
      stores={scoped ? [params.get("store")!] : selectedStores}
      periods={scoped ? (detailPeriod ? [detailPeriod] : []) : (periods.data ?? []).filter((p) =>
        p.report_key && selectedPeriods.has(list ? p.store_id + "|" + p.report_key : p.report_key) &&
        (!selectedStores.length || selectedStores.includes(p.store_id)))}
      onDone={() => void refresh()} />
  );
  const [records, setRecords] = useState<{ open: boolean; status?: JobStatus[] }>({ open: false });

  const storeCode = useMemo(() => new Map((periods.data ?? []).map((p) => [p.store_id, p.store_name || p.store_code])), [periods.data]);
  const typeName = useMemo(() => new Map((types.data ?? []).map((t) => [t.code, walmartFeeName(t.code, t.name)])), [types.data]);
  const stores = useMemo(() => Array.from(storeCode.entries()).sort((a, b) => a[1].localeCompare(b[1])), [storeCode]);
  const periodOptions = useMemo(() => {
    const list = (periods.data ?? []).filter((p) => !picked.stores.length || picked.stores.includes(p.store_id));
    const seen = new Map<string, string>();
    for (const p of list) if (p.report_key) seen.set(p.report_key, `${p.report_date}${picked.stores.length === 1 ? "" : ` · ${p.store_name || p.store_code}`} ｜ ${periodRange(p)}`);
    return Array.from(seen.entries()).map(([value, label]) => ({ value, label })).sort((a, b) => b.label.localeCompare(a.label));
  }, [periods.data, picked.stores]);

  const toRows = (line: ApiLine): Row[] => {
    const { children, ...parent } = line;
    const base = { ...parent, storeCode: storeCode.get(line.store_id) ?? line.store_id, typeName: walmartFeeName(line.fee_type, typeName.get(line.fee_type)), parentId: line.id };
    if (!children.length) return [{ ...base, key: line.id, amount: num(line.amount_usd) }];
    return children.map((c, i) => ({
      ...base, key: c.id, gtin: c.gtin, item_id: c.item_id, msku: c.msku, local_sku: c.local_sku, quantity: c.quantity,
      amount: num(c.amount_usd), share: `${i + 1}/${children.length}`, shareBasis: c.allocation_basis,
    }));
  };
  const rows = useMemo(() => (lines.data?.items ?? []).flatMap((line) => toRows(line)), [lines.data, storeCode, typeName]);  // eslint-disable-line react-hooks/exhaustive-deps
  const set = (patch: Partial<LineFilter>) => setFilter((current) => ({ ...current, ...patch, page: 1 }));

  const columns: ProColumns<Row>[] = [
    { key: "store", title: "店铺", width: 218, ellipsis: true, fixed: "left", render: (_, row) => row.storeCode },
    { key: "report_date", title: "账单日", width: 100, render: (_, row) => row.report_date ?? <Typography.Text type="secondary">未归期</Typography.Text> },
    { key: "date_charged", title: "扣费日期", width: 100, render: (_, row) => row.date_charged },
    { key: "transaction_date", title: "交易日期", width: 100, render: (_, row) => row.transaction_date },
    { key: "fee_type", title: "费用类型", width: 150, render: (_, row) => <Bi zh={row.typeName} en={row.fee_type} /> },
    { key: "reason_code", title: "原因", width: 170, render: (_, row) => (row.reason_code ? <Bi zh={reasonText(row.reason_code)} en={row.reason_code} /> : "—") },
    { key: "customer_order", title: "客户订单号", width: 150, ellipsis: true, render: (_, row) => row.customer_order_no || "—" },
    { key: "po", title: "采购订单号 / 货件号", width: 150, ellipsis: true, render: (_, row) => row.po_number || "—" },
    { key: "gtin", title: "商品条码", width: 140, render: (_, row) => row.gtin || "—" },
    { key: "item_id", title: "商品 ID", width: 120, render: (_, row) => row.item_id || "—" },
    { key: "msku", title: "店铺 SKU", width: 140, ellipsis: true, render: (_, row) => row.msku || "—" },
    { key: "local_sku", title: "本地 SKU", width: 110, ellipsis: true, render: (_, row) => row.local_sku || "—" },
    { key: "quantity", title: "数量", width: 70, align: "right", render: (_, row) => (row.quantity ? Number(row.quantity).toLocaleString() : "") },
    { key: "amount", title: "金额（USD）", width: 120, align: "right", render: (_, row) => <FinMoney value={row.amount} cur="USD" /> },
    { key: "share", title: "分摊", width: 80, render: (_, row) => (row.share ? <Tooltip title={row.shareBasis}>{row.share}</Tooltip> : "") },
    { key: "attribution", title: "归属", width: 100, render: (_, row) => <Tag color={GROUP_COLOR[ATTRIBUTION_GROUP[row.attribution]]} bordered={false}>{ATTRIBUTION_GROUP_TEXT[ATTRIBUTION_GROUP[row.attribution]]}{row.adjusted ? " · 人工" : ""}</Tag> },
    { key: "basis", title: "依据", width: 240, ellipsis: true, render: (_, row) => { const text = [ATTRIBUTION_TEXT[row.attribution], row.allocation_basis, row.bill_match].filter(Boolean).join(" · "); return <Tooltip title={text}>{text}</Tooltip>; } },
    { key: "source", title: "来源", width: 110, render: (_, row) => <span>{SOURCE_TEXT[row.fee_source]}{row.missing_since ? <Tag color="default" bordered={false}>重传后消失</Tag> : null}</span> },
    { key: "detail", title: "说明", width: 300, render: (_, row) => (row.detail ? <Tooltip title={row.detail}><Bi zh={detailText(row.detail)} en={row.detail} /></Tooltip> : "—") },
    { key: "actions", title: "操作", width: 158, fixed: "right", render: (_, row) => (
      <Space size={0}>
        {canAdjust && !row.edited && (row.share || !row.gtin || row.attribution==="unmatched") &&
          <Button type="link" size="small" onClick={() => setAdjusting(row)}>调整</Button>}
        {((canEdit && row.report_key) || row.edit_version>0) &&
          <Button type="link" size="small" danger={row.edit_conflict}
            onClick={()=>setAmountLine(lines.data?.items.find(item=>item.id===row.parentId))}>
            {row.edit_conflict ? "编辑待复核" : !canEdit ? "平账记录" : row.edited ? "已编辑" : row.share ? "编辑原行" : "编辑金额"}
          </Button>}
      </Space>
    ) },

  ];

  // 按列配置的顺序和显示与否取列（店铺、操作固定）
  const shownColumns = [...new Set([...columnKeys, "actions"])].map((key) => columns.find((c) => c.key === key)).filter((c): c is ProColumns<Row> => Boolean(c));
  const total = num(summary.data?.total_amount_usd);
  const pageTotal = rows.reduce((sum, row) => sum + (row.amount ?? 0), 0);
  // 数量的单位按来源不同（件数、立方英尺……），只选了一种来源时合计才有意义（复审 P3-2）
  const oneSource = picked.sources.length === 1;
  const totalQuantity = oneSource ? num(summary.data?.total_quantity) : null;
  const pageQuantity = rows.reduce((sum, row) => sum + (num(row.quantity) ?? 0), 0);
  const toolbar = (
    <>
      {!scoped && <><Button onClick={()=>navigate({})}>账期列表</Button><Button type="primary">费用明细</Button>
      <ReportFacetSelect mode="multiple" ariaLabel="店铺" placeholder="店铺" unit="家" value={picked.stores}
        options={stores.map(([value, label]) => ({ value, label }))}
        onChange={(value) => { const next = (value as string[] | undefined) ?? []; setPicked((c) => ({ ...c, stores: next, periods: [] })); set({ store_id: join(next), report_key: undefined }); }} />
      <ReportFacetSelect mode="multiple" ariaLabel="账单期" placeholder="账单期" unit="期" value={picked.periods} popupWidth={620}
        options={periodOptions}
        onChange={(value) => { const next = (value as string[] | undefined) ?? []; setPicked((c) => ({ ...c, periods: next })); set({ report_key: join(next) }); }} /></>}
      <ReportFacetSelect mode="multiple" ariaLabel="费用类型" placeholder="费用类型" unit="类" value={picked.types}
        options={(types.data ?? []).map((t) => ({ value: t.code, label: typeName.get(t.code) ?? t.name }))}
        onChange={(value) => { const next = (value as string[] | undefined) ?? []; setPicked((c) => ({ ...c, types: next })); set({ fee_type: join(next) }); }} />
      <ReportFacetSelect mode="multiple" ariaLabel="来源" placeholder="来源" unit="种" value={picked.sources} showSearch={false}
        options={(Object.keys(SOURCE_TEXT) as FeeSource[]).map((value) => ({ value, label: SOURCE_TEXT[value] }))}
        onChange={(value) => { const next = (value as FeeSource[] | undefined) ?? []; setPicked((c) => ({ ...c, sources: next })); set({ fee_source: join(next) }); }} />
      <ReportFacetSelect mode="multiple" ariaLabel="归属" placeholder="归属" unit="档" value={picked.groups} showSearch={false}
        options={(Object.keys(ATTRIBUTION_GROUP_TEXT) as AttributionGroup[]).map((value) => ({ value, label: ATTRIBUTION_GROUP_TEXT[value] }))}
        onChange={(value) => { const next = (value as AttributionGroup[] | undefined) ?? []; setPicked((c) => ({ ...c, groups: next })); set({ attribution: attributionParam(next) }); }} />
      <ReportFacetSelect mode="multiple" ariaLabel="分摊" placeholder="分摊" unit="种" value={picked.splits} showSearch={false}
        options={(Object.keys(SPLIT_TEXT) as ("yes" | "no")[]).map((value) => ({ value, label: SPLIT_TEXT[value] }))}
        onChange={(value) => { const next = (value as string[] | undefined) ?? []; setPicked((c) => ({ ...c, splits: next })); set({ split: join(next) }); }} />
      <Input.Search allowClear placeholder="商品 ID / SKU / 条码 / 货件号" style={{ width: 260 }} value={q} onChange={(e) => setQ(e.target.value)} onSearch={(value) => set({ q: value.trim() || undefined })} />
      <ResetButton onClick={() => { setQ(""); setPicked({ stores: [], periods: [], types: [], sources: [], groups: [], splits: [] }); setFilter({ ...fixed, page: 1, page_size: PAGE_SIZE }); }} />
      <Space className="finance-board__toolbar-actions" size={8}>
        <Button icon={statisticsVisible ? <EyeInvisibleOutlined aria-hidden="true" /> : <EyeOutlined aria-hidden="true" />} onClick={() => setStatisticsVisible((visible) => !visible)}>
          {statisticsVisible ? "隐藏统计" : "显示统计"}
        </Button>
        {backfill}
      {canPull && <PullButton status={reportSync.data} onDone={() => { void reportSync.refetch(); void refresh(); }} />}
        <Button onClick={() => setRecords({ open: true })}>拉取记录</Button>
        {canImport && <Button type="primary" onClick={() => setImportOpen(true)}>导入</Button>}
        <Tooltip title="导出当前这一页的行（含分摊行）；要导更多请加筛选"><Button onClick={() => exportLines(rows, typeName)} disabled={!rows.length}>导出本页</Button></Tooltip>
        <Button aria-label="列配置" icon={<SettingOutlined aria-hidden="true" />} onClick={() => setColumnConfigOpen(true)} />
      </Space>
    </>
  );
  // 统计卡片（同 Listing 管理）：按归属三档合计，点卡片 = 按这一档筛选，再点取消
  const byGroup = (group: AttributionGroup) => (summary.data?.by_attribution ?? [])
    .filter((item) => ATTRIBUTION_GROUP_CODES[group].includes(item.attribution))
    .reduce((acc, item) => ({ rows: acc.rows + item.rows, amount: acc.amount + (num(item.amount_usd) ?? 0) }), { rows: 0, amount: 0 });
  const statOf = (group: AttributionGroup) => (summary.data ? byGroup(group) : undefined);
  const statCard = (key: StatKey, title: string, stat: { rows: number; amount: number } | undefined, tone: ManagementStatCardItem<StatKey>["tone"], icon: ReactNode): ManagementStatCardItem<StatKey> => ({
    key, title, subtitle: stat ? `${stat.rows.toLocaleString()} 笔` : "", value: stat ? usd(stat.amount) : "—", tone, icon,
  });
  // 卡片不受归属筛选影响（后端 by_attribution 不带归属筛选），费用合计 = 各档相加
  const allStat = summary.data ? (summary.data.by_attribution ?? []).reduce((acc, item) => ({ rows: acc.rows + item.rows, amount: acc.amount + (num(item.amount_usd) ?? 0) }), { rows: 0, amount: 0 }) : undefined;
  const todoStat = statOf("todo");
  const statCards: ManagementStatCardItem<StatKey>[] = [
    statCard("all", "费用合计", allStat, "normal", STAT_ICON.all),
    statCard("done", ATTRIBUTION_GROUP_TEXT.done, statOf("done"), "success", STAT_ICON.done),
    statCard("todo", ATTRIBUTION_GROUP_TEXT.todo, todoStat, todoStat?.rows ? "warning" : "success", STAT_ICON.todo),
    statCard("company", ATTRIBUTION_GROUP_TEXT.company, statOf("company"), "normal", STAT_ICON.company),
  ];
  const activeStat: StatKey = picked.groups.length === 1 ? picked.groups[0] : "all";
  const pickStat = (key: StatKey) => {
    const next: AttributionGroup[] = key === "all" || key === activeStat ? [] : [key];
    setPicked((c) => ({ ...c, groups: next }));
    set({ attribution: attributionParam(next) });
  };
  const subtitle = lines.data ? `${lines.data.total.toLocaleString()} 笔 · 第 ${lines.data.page} 页${total != null ? ` · 筛选范围合计 ${total < 0 ? "-" : ""}$${Math.abs(total).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : ""}` : "";

  const lineBoard = (
      <FinanceBoardFrame title="WFS 费用明细" subtitle={subtitle} preview={false} loading={lines.isPending} toolbar={toolbar}
        summary={<>
          {statisticsVisible && <ManagementStatCards<StatKey> ariaLabel="WFS 费用统计" className="fin-wfs__cards" cards={statCards} activeKey={activeStat} onCardClick={pickStat} />}
          <PullAlerts status={reportSync.data} onOpenRecords={(status) => setRecords({ open: true, status })} />
          {!filter.unassigned && <ChecksBar canVerify={canVerify} storeId={filter.store_id} reportKey={filter.report_key} storeCode={storeCode} typeName={typeName} onChanged={() => void refresh()} />}
        </>}>
        {lines.error ? <Alert type="error" showIcon message={wfsErrorText(lines.error)} /> : (
          <BoardTable<Row> label="WFS 费用明细表格" rowKey="key" rows={rows} columns={shownColumns} resizeKey="finance-wfs-fees" pageSize={PAGE_SIZE}
            serverPage={{ current: filter.page, pageSize: filter.page_size, total: lines.data?.total ?? 0, onChange: (page, pageSize) => setFilter((c) => ({ ...c, page: pageSize === c.page_size ? page : 1, page_size: pageSize })) }}
            totals={{
              store: <Typography.Text strong>合计</Typography.Text>,
              quantity: (
                oneSource
                  ? <span>{totalQuantity == null ? "—" : totalQuantity.toLocaleString()}<br /><Typography.Text type="secondary" className="fin-wfs__sub">本页 {pageQuantity.toLocaleString()}</Typography.Text></span>
                  : <Tooltip title="各来源的数量单位不同，选一种来源后显示合计"><span>—</span></Tooltip>
              ),
              amount: (
                <Tooltip title={`全部筛选结果合计；本页 ${rows.length} 行合计 ${pageTotal.toFixed(2)}`}>
                  <span><FinMoney value={total} cur="USD" /><br /><Typography.Text type="secondary" className="fin-wfs__sub">本页 {pageTotal.toFixed(2)}</Typography.Text></span>
                </Tooltip>
              ),
            }}
            emptyTitle="没有费用" emptyText={filter.store_id || filter.report_key || filter.fee_type || filter.q ? "当前筛选下没有费用" : "还没有导入或拉取任何报表，点右上角「立即拉取」或「导入」"} />
        )}
      </FinanceBoardFrame>
  );
  return (
    <PageShell page={page} headerActions={<HelpButton title="WFS 费用明细" sections={HELP} />}>
      {messageHolder}
      {list ? <PeriodList periods={periods.data ?? []}
        actions={<Space className="finance-board__toolbar-actions">
          {backfill}
      {canPull && <PullButton status={reportSync.data} onDone={() => void refresh()} />}
          <Button onClick={() => setRecords({open:true})}>拉取记录</Button>
          {canImport && <Button type="primary" onClick={()=>setImportOpen(true)}>导入</Button>}
        </Space>}
        notice={<PullAlerts status={reportSync.data} onOpenRecords={(status)=>setRecords({open:true,status})} />} />
        : scoped ? <PeriodDetail period={detailPeriod} storeName={storeCode.get(params.get("store") ?? "")}>{lineBoard}</PeriodDetail> : lineBoard}
      {records.open && <PullRecordsDrawer open initialStatus={records.status} stores={reportSync.data?.stores ?? []} onClose={() => setRecords({ open: false })} />}
      {canImport && <ImportDrawer open={importOpen} stores={stores} onClose={() => setImportOpen(false)} onDone={() => void refresh()} />}
      <RuntimeColumnConfigDrawer open={columnConfigOpen} groups={WFS_COLUMN_GROUPS} fixedKeys={WFS_FIXED_KEYS} defaultKeys={WFS_DEFAULT_KEYS} appliedKeys={columnKeys} onApply={applyColumns} onClose={() => setColumnConfigOpen(false)} onSaveTemplate={() => void messageApi.info("列模板暂未开放；当前列配置只保存在本浏览器")} />
      {amountLine && <AmountDialog line={amountLine} canEdit={canEdit} canRevoke={canRevoke} onClose={()=>setAmountLine(undefined)}
        onDone={()=>{setAmountLine(undefined);void messageApi.success("平账记录已保存");void refresh();}}/>}
      {adjusting && adjustingLine && <AdjustModal key={adjustingLine.id} row={adjustingLine} title={`调整归属 · ${adjusting.storeCode} · ${adjusting.typeName} · ${adjusting.date_charged}`} onClose={() => setAdjusting(undefined)} onDone={() => { setAdjusting(undefined); void messageApi.success("已调整"); void refresh(); }} />}
    </PageShell>
  );
}

export default FinanceWfsFeesPage;
