/**
 * 广告 → SEM → SEM 广告活动（Rocky 2026-12-01）：按 时间 × 店铺 × 广告活动 看 SEM 效果，展开看每个商品。
 * - 数据来自沃尔玛 SEM 效果报表（约晚 2 天）；品名取产品管理里的品名，负责人取产品负责人。
 * - 排序：时间倒序 → 店铺 → 花费倒序（后端排好）；后端分页。
 * - 只读，暂时只给超管。
 */
import { Alert, Input, Typography } from "antd";
import type { ProColumns } from "@ant-design/pro-components";
import { useMemo, useState } from "react";
import PageShell from "@/components/page/PageShell";
import { PercentCell, RoiCell, WalmartItemLink } from "@/components/report-table/cells";
import type { NavigationPage } from "@/config/navigation";
import FinanceBoardFrame, { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import SemFilterBar from "./SemFilterBar";
import { ctrPercent, defaultBaseFilter, emptyCopy, freshnessText, num, periodText, semErrorText, storeOptions, useSemCampaigns, useSemFreshness, useSemStores, type ApiMetrics, type SemBaseFilter, type SemCampaignFilter } from "./semApi";
import { toCampaignRows, type CampaignTableRow } from "./semCampaignRows";
import "./sem.css";

const PAGE_SIZE = 50;
/** 后端每页最多 200 个活动 */
const PAGE_SIZE_OPTIONS = ["50", "100", "200"];

const HELP: HelpSection[] = [
  { title: "这页做什么", body: "按时间、店铺、广告活动看沃尔玛 SEM 广告的展示、点击、花费和销售额；点活动左边的展开按钮看每个商品。" },
  { title: "数据来源", body: "沃尔玛 SEM 效果报表，按报表日期归到日 / 周 / 月 / 年；报表一般晚 2 天左右。周从周一开始。" },
  { title: "品名和负责人", body: "按商品 ID 对到 Listing，再取产品管理里的品名和产品负责人；对不上的显示「—」。" },
  { title: "指标", body: "点击率 = 点击 ÷ 展示；ROAS = 销售额 ÷ 花费。合计行是全部筛选结果的合计，不只是本页。" },
  { title: "币种", body: "默认美元；切到人民币按财务的月汇率换算。某个月没有汇率时，那个月的金额显示「—」。" },
  { title: "和账单的关系", body: "这里的花费是报表口径，扣费以「SEM 账单」页为准。" },
];

const emptyFilter = (): SemCampaignFilter => ({ ...defaultBaseFilter(), page: 1, pageSize: PAGE_SIZE });

const dash = <span className="report-table-metric">—</span>;
const count = (value: number) => <span className="report-table-metric">{value.toLocaleString()}</span>;
const ctr = (value: string | null) => <PercentCell value={ctrPercent(value)} />;

function SemCampaignsPage({ page }: { page: NavigationPage }) {
  const [filter, setFilter] = useState<SemCampaignFilter>(emptyFilter);
  const [text, setText] = useState({ campaign: "", skuOrItem: "", owner: "" });
  const campaigns = useSemCampaigns(filter);
  const freshness = useSemFreshness();
  const stores = storeOptions(useSemStores().data);
  // 翻页 / 换筛选时新数据回来前，分页条保留上一次的总条数，不闪成「共 0 条」（PR #383 审核 P3）
  const [shownTotal, setShownTotal] = useState(0);
  if (campaigns.data && campaigns.data.total !== shownTotal) setShownTotal(campaigns.data.total);
  const currency = campaigns.data?.currency ?? filter.currency;
  const granularity = campaigns.data?.granularity ?? filter.granularity;

  const rows = useMemo(() => toCampaignRows(campaigns.data?.rows ?? []), [campaigns.data]);
  const set = (patch: Partial<SemCampaignFilter>) => setFilter((c) => ({ ...c, ...patch, page: 1 }));
  const money = (value: string | null) => <FinMoney value={num(value)} cur={currency} />;
  const metric = (key: keyof ApiMetrics, title: string, width = 110): ProColumns<CampaignTableRow> => ({
    key, title, width, align: "right",
    render: (_, row) => {
      const m = row.metrics;
      if (key === "impressions" || key === "clicks") return count(m[key]);
      if (key === "ctr") return ctr(m.ctr);
      if (key === "roas") return <RoiCell value={num(m.roas)} />;
      return money(m[key]);
    },
  });

  const columns: ProColumns<CampaignTableRow>[] = [
    { key: "period", title: "时间", width: 150, fixed: "left", render: (_, row) => (row.kind === "campaign" ? periodText(row.period, granularity) : null) },
    { key: "store", title: "店铺", width: 140, render: (_, row) => (row.kind === "campaign" ? row.storeName : null) },
    {
      key: "campaign", title: "广告活动", width: 220,
      render: (_, row) => (row.kind === "campaign" ? (
        <span>{row.campaignName ?? "—"}<br /><Typography.Text type="secondary" className="ads-sem__sub">{row.campaignId}</Typography.Text></span>
      ) : null),
    },
    {
      key: "item", title: "商品 ID", width: 140,
      render: (_, row) => (row.kind === "campaign"
        ? <Typography.Text type="secondary">{row.itemCount} 个商品</Typography.Text>
        : <WalmartItemLink itemId={row.itemId} />),
    },
    { key: "sku", title: "SKU", width: 150, render: (_, row) => (row.kind === "item" ? row.sku ?? dash : null) },
    { key: "local_sku", title: "本地 SKU", width: 150, render: (_, row) => (row.kind === "item" ? row.localSku ?? dash : null) },
    { key: "product_name", title: "品名", width: 200, render: (_, row) => (row.kind === "item" ? row.productName ?? dash : null) },
    { key: "owner", title: "负责人", width: 100, render: (_, row) => (row.kind === "item" ? row.owner ?? dash : null) },
    metric("impressions", "展示"),
    metric("clicks", "点击", 90),
    metric("ctr", "点击率", 90),
    metric("ad_spend", "花费", 120),
    metric("sales", "销售额", 120),
    metric("roas", "ROAS", 90),
  ];

  const totals = campaigns.data?.totals;
  const totalCells = totals ? {
    period: <Typography.Text strong>合计</Typography.Text>,
    impressions: count(totals.impressions),
    clicks: count(totals.clicks),
    ctr: ctr(totals.ctr),
    ad_spend: money(totals.ad_spend),
    sales: money(totals.sales),
    roas: <RoiCell value={num(totals.roas)} />,
  } : undefined;

  const searchBox = (key: keyof typeof text, label: string) => (
    <Input.Search allowClear className="ads-sem__search" aria-label={label} placeholder={label} value={text[key]}
      onChange={(e) => setText((c) => ({ ...c, [key]: e.target.value }))}
      onSearch={(value) => set({ [key]: value.trim() || undefined } as Partial<SemCampaignFilter>)} />
  );

  const filtered = filter.storeIds.length > 0 || Boolean(filter.campaign || filter.skuOrItem || filter.owner);
  const empty = emptyCopy(campaigns.isPending, filtered, { title: "没有 SEM 广告数据", filtered: "当前筛选下没有广告活动", empty: "这个日期区间还没有 SEM 效果报表数据" });
  const fxMissing = campaigns.data?.fx_missing_months ?? [];
  const note = freshnessText(freshness.data);
  const subtitle = campaigns.data ? `${campaigns.data.total.toLocaleString()} 个活动行${note ? ` · ${note}` : ""}` : note;

  return (
    <PageShell page={page} headerActions={<HelpButton title="SEM 广告活动" sections={HELP} />}>
      <FinanceBoardFrame title="SEM 广告活动" subtitle={subtitle} preview={false} loading={campaigns.isPending}
        toolbar={
          <SemFilterBar value={filter} stores={stores}
            onChange={(patch: Partial<SemBaseFilter>) => set(patch)}
            onReset={() => { setText({ campaign: "", skuOrItem: "", owner: "" }); setFilter(emptyFilter()); }}
            extra={<>{searchBox("campaign", "广告活动名称 / ID")}{searchBox("skuOrItem", "SKU / 商品 ID")}{searchBox("owner", "负责人")}</>} />
        }
        summary={fxMissing.length ? (
          <div className="ads-sem__notes">
            <Alert type="warning" showIcon message={`以下月份还没有财务汇率，人民币金额显示「—」：${fxMissing.join("、")}`} />
          </div>
        ) : undefined}>
        {campaigns.error ? <Alert type="error" showIcon message={semErrorText(campaigns.error)} /> : (
          <BoardTable<CampaignTableRow> label="SEM 广告活动表格" rowKey="key" rows={rows} columns={columns} resizeKey="ads-sem-campaigns" pageSize={PAGE_SIZE}
            totals={totalCells}
            serverPage={{ current: filter.page, pageSize: filter.pageSize, total: campaigns.data?.total ?? shownTotal, pageSizeOptions: PAGE_SIZE_OPTIONS, onChange: (next, size) => setFilter((c) => ({ ...c, page: size === c.pageSize ? next : 1, pageSize: size })) }}
            emptyTitle={empty.title} emptyText={empty.text} />
        )}
      </FinanceBoardFrame>
    </PageShell>
  );
}

export default SemCampaignsPage;
