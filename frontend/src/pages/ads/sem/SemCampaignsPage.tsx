/**
 * 广告 → SEM → SEM 广告活动（Rocky 2026-12-01；2026-12-14 改版）：一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID，
 * 同一商品同一天在几个活动里就每个活动各一行。
 * - 数据来自沃尔玛 SEM 效果报表（约晚 2 天）。
 * - 商品信息照 Listing 管理的格式：「商品ID / 品名」「SKU / MSKU」「店铺 / 负责人」，按店铺 + 商品 ID 取自 Listing 管理；
 *   对不上的品名、负责人显示「未匹配」。
 * - 排序：时间倒序 → 店铺 → 花费倒序（后端排好）；后端分页。
 * - 只读，暂时只给超管；「导出」要单独的导出权限（action:ads:sem-campaigns:export）。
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
import FinanceExportButton from "@/pages/finance/FinanceExportButton";
import SemFilterBar from "./SemFilterBar";
import { ctrPercent, defaultBaseFilter, emptyCopy, exportSemCampaigns, freshnessText, num, periodText, SEM_CAMPAIGNS_EXPORT, semErrorText, storeOptions, useSemCampaigns, useSemFreshness, useSemStores, type ApiCampaignRow, type ApiMetrics, type SemBaseFilter, type SemCampaignFilter } from "./semApi";
import "./sem.css";

const PAGE_SIZE = 50;
/** 后端每页最多 200 行 */
const PAGE_SIZE_OPTIONS = ["50", "100", "200"];

const HELP: HelpSection[] = [
  { title: "这页做什么", body: "按时间、店铺、广告活动、商品看沃尔玛 SEM 广告的展示、点击、花费和销售额。一行一个商品 ID；同一个商品同一天在几个广告活动里，每个活动各一行。" },
  { title: "数据来源", body: "沃尔玛 SEM 效果报表，按报表日期归到日 / 周 / 月 / 年；报表一般晚 2 天左右。周从周一开始。" },
  { title: "商品信息", body: "按店铺 + 商品 ID 对 Listing 管理，SKU、MSKU、品名和 Listing 管理一样；负责人是产品管理里的负责人，产品管理里没有就显示「—」。Listing 里对不上的商品，MSKU 用报表自带的 SKU，品名和负责人显示「未匹配」。按 SKU 搜索时，报表 SKU、MSKU、本地 SKU、商品 ID 都能搜（整串一致，不分大小写）。" },
  { title: "导出", body: "「导出」按当前筛选导出全部行（不只当前页），最多 5 万行；商品 ID、MSKU 按文字保存，金额是数字可以直接求和。导出要单独的导出权限。" },
  { title: "指标", body: "点击率 = 点击 ÷ 展示；ROAS = 销售额 ÷ 花费。合计行是全部筛选结果的合计，不只是本页。" },
  { title: "币种", body: "默认美元；切到人民币按财务的月汇率换算。某个月没有汇率时，那个月的金额显示「—」。" },
  { title: "和账单的关系", body: "这里的花费是报表口径，扣费以「SEM 账单」页为准。" },
];

const emptyFilter = (): SemCampaignFilter => ({ ...defaultBaseFilter(), page: 1, pageSize: PAGE_SIZE });

type Row = ApiCampaignRow & { key: string };
const UNMATCHED = "未匹配";
const count = (value: number) => <span className="report-table-metric">{value.toLocaleString()}</span>;
const ctr = (value: string | null) => <PercentCell value={ctrPercent(value)} />;

function SemCampaignsPage({ page, permissions }: { page: NavigationPage; permissions?: readonly string[] }) {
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

  const rows = useMemo<Row[]>(
    () => (campaigns.data?.rows ?? []).map((row) => ({ ...row, key: `${row.period}|${row.store_id}|${row.campaign_id}|${row.item_id}` })),
    [campaigns.data],
  );
  const set = (patch: Partial<SemCampaignFilter>) => setFilter((c) => ({ ...c, ...patch, page: 1 }));
  const money = (value: string | null) => <FinMoney value={num(value)} cur={currency} />;
  const metric = (key: keyof ApiMetrics, title: string, width = 110): ProColumns<Row> => ({
    key, title, width, align: "right",
    render: (_, row) => {
      const m = row.metrics;
      if (key === "impressions" || key === "clicks") return count(m[key]);
      if (key === "ctr") return ctr(m.ctr);
      if (key === "roas") return <RoiCell value={num(m.roas)} />;
      return money(m[key]);
    },
  });

  const sub = (value: string | null) => <Typography.Text type="secondary" className="ads-sem__sub">{value ?? "—"}</Typography.Text>;
  // 两行一格，格式同 Listing 管理：上面主信息，下面副信息
  const columns: ProColumns<Row>[] = [
    { key: "period", title: "时间", width: 120, fixed: "left", render: (_, row) => periodText(row.period, granularity) },
    {
      key: "store", title: "店铺/负责人", width: 170,
      render: (_, row) => <span>{row.store_name ?? row.store_id}<br />{sub(row.matched ? row.owner : UNMATCHED)}</span>,
    },
    {
      key: "campaign", title: "广告活动", width: 220,
      render: (_, row) => <span>{row.campaign_name ?? "—"}<br />{sub(row.campaign_id)}</span>,
    },
    {
      key: "item", title: "商品ID/品名", width: 220,
      render: (_, row) => <span><WalmartItemLink itemId={row.item_id} /><br />{sub(row.matched ? row.product_name : UNMATCHED)}</span>,
    },
    {
      key: "sku", title: "SKU/MSKU", width: 170,
      render: (_, row) => <span>{row.local_sku ?? "—"}<br />{sub(row.msku)}</span>,
    },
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
  const subtitle = campaigns.data ? `${campaigns.data.total.toLocaleString()} 行${note ? ` · ${note}` : ""}` : note;

  return (
    <PageShell page={page} headerActions={<HelpButton title="SEM 广告活动" sections={HELP} />}>
      <FinanceBoardFrame title="SEM 广告活动" subtitle={subtitle} preview={false} loading={campaigns.isPending}
        toolbar={
          <SemFilterBar value={filter} stores={stores}
            onChange={(patch: Partial<SemBaseFilter>) => set(patch)}
            onReset={() => { setText({ campaign: "", skuOrItem: "", owner: "" }); setFilter(emptyFilter()); }}
            extra={<>
              {searchBox("campaign", "广告活动名称 / ID")}{searchBox("skuOrItem", "SKU / 商品 ID")}{searchBox("owner", "负责人")}
              <FinanceExportButton permissions={permissions} permissionKey={SEM_CAMPAIGNS_EXPORT} total={campaigns.data?.total} run={() => exportSemCampaigns(filter)} />
            </>} />
        }
        summary={fxMissing.length ? (
          <div className="ads-sem__notes">
            <Alert type="warning" showIcon message={`以下月份还没有财务汇率，人民币金额显示「—」：${fxMissing.join("、")}`} />
          </div>
        ) : undefined}>
        {campaigns.error ? <Alert type="error" showIcon message={semErrorText(campaigns.error)} /> : (
          <BoardTable<Row> label="SEM 广告活动表格" rowKey="key" rows={rows} columns={columns} resizeKey="ads-sem-campaigns" pageSize={PAGE_SIZE}
            totals={totalCells}
            serverPage={{ current: filter.page, pageSize: filter.pageSize, total: campaigns.data?.total ?? shownTotal, pageSizeOptions: PAGE_SIZE_OPTIONS, onChange: (next, size) => setFilter((c) => ({ ...c, page: size === c.pageSize ? next : 1, pageSize: size })) }}
            emptyTitle={empty.title} emptyText={empty.text} />
        )}
      </FinanceBoardFrame>
    </PageShell>
  );
}

export default SemCampaignsPage;
