/**
 * 销售 → 评价加速器（Rocky 2026-12-14，decisions.md 2026-12-14 第 10～13 条）。版式照仓库页面：一行页头、工具栏卡片、统计条、表格。
 * - 一行 = 快照日（每周拉一次）× 店铺 × 商品；商品ID/品名、SKU/MSKU、店铺/负责人照 Listing 管理格式，对不上显示「未匹配」。
 * - 统计：报名商品数、本周新增评论、本月新增评论、本月评价加速器费用（沃尔玛账单）。
 * - 费用分到哪些商品在「结算利润」看，这页不做分摊。只读；导出要单独的导出权限。
 */
import { CommentOutlined, DollarOutlined, EyeInvisibleOutlined, EyeOutlined, RiseOutlined, SettingOutlined, TagsOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Input, Tooltip, Typography } from "antd";
import type { ProColumns } from "@ant-design/pro-components";
import dayjs, { type Dayjs } from "dayjs";
import { useMemo, useState, type ReactNode } from "react";
import PageShell from "@/components/page/PageShell";
import { WalmartItemLink } from "@/components/report-table/cells";
import ResetButton from "@/components/report-table/ResetButton";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import type { NavigationPage } from "@/config/navigation";
import FinanceExportButton from "@/pages/finance/FinanceExportButton";
import { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import ReportDateRangePicker from "@/shared/date/ReportDateRangePicker";
import ReportFacetSelect from "@/shared/report-filters";
import { defaultRaFilter, exportRaItems, RA_EXPORT, raErrorText, statusText, useRaItems, useRaOptions, useRaSummary, type ApiRaRow, type RaFilter, type RaPagedFilter } from "./reviewAcceleratorApi";
import "./ReviewAcceleratorPage.css";

const PAGE_SIZE = 50;
const PAGE_SIZE_OPTIONS = ["50", "100", "200"];
const UNMATCHED = "未匹配";

const HELP: HelpSection[] = [
  { title: "这页做什么", body: "看沃尔玛评价加速器（Review Accelerator）的报名商品、每周新增评论和每月扣费。一行是一周的快照 × 一家店 × 一个商品。" },
  { title: "数据来源", body: "报名清单和评论数：任务中心「沃尔玛 WFS 费用报表自动拉取」每周给每家店拉一次（快照日），近 7 天新增评论是沃尔玛给的数。费用：沃尔玛账单里的评价加速器扣费，按账单日期归月，返还会冲减。" },
  { title: "商品信息", body: "按店铺 + 商品 ID 对 Listing 管理，SKU、MSKU、品名和 Listing 管理一样；负责人是产品管理里的负责人，产品管理里没有就显示「—」；对不上的品名和负责人显示「未匹配」。" },
  { title: "快照日售价", body: "快照日当天结束前最近一次监控到的售价（没有售价用划线价），结算利润分摊评价加速器费用时用的就是这个价。" },
  { title: "统计卡", body: "报名商品数、本周新增评论按每家店筛选区间里最近一个快照日（先按日期和店铺定是哪一份快照，再按状态、负责人、SKU 筛）；本月新增评论按结束日所在月份，同一家店同一周拉了几次只算最新一份；本月费用只按店铺筛选（账单上没有商品）。" },
  { title: "费用分到哪些商品", body: "在「财务 → 结算利润」看，这页不做分摊。" },
  { title: "导出", body: "「导出」按当前筛选导出全部行（不只当前页），最多 5 万行；商品 ID、MSKU 按文字保存。导出要单独的导出权限。" },
];

type Row = ApiRaRow & { key: string };
const sub = (value: string | null) => <Typography.Text type="secondary" className="review-acc__sub">{value ?? "—"}</Typography.Text>;
const twoLine = (top: ReactNode, bottom: ReactNode) => <span>{top}<br />{bottom}</span>;

const COLUMN_FIELDS = [
  { key: "snapshot_date", title: "快照日" },
  { key: "item", title: "商品ID/品名" },
  { key: "sku", title: "SKU/MSKU" },
  { key: "store", title: "店铺/负责人" },
  { key: "status", title: "报名状态" },
  { key: "enrolled_at", title: "报名时间" },
  { key: "reviews", title: "近 7 天新增评论" },
  { key: "price", title: "快照日售价" },
];
const FIXED_KEYS = ["snapshot_date", "item"];
const DEFAULT_KEYS = COLUMN_FIELDS.map((f) => f.key);

const emptyFilter = (): RaPagedFilter => ({ ...defaultRaFilter(), page: 1, pageSize: PAGE_SIZE });

function ReviewAcceleratorPage({ page, permissions }: { page: NavigationPage; permissions?: readonly string[] }) {
  const [filter, setFilter] = useState<RaPagedFilter>(emptyFilter);
  const [text, setText] = useState({ owner: "", skuOrItem: "" });
  const [showStats, setShowStats] = useState(true);
  const [columnOpen, setColumnOpen] = useState(false);
  const [columnKeys, setColumnKeys] = useState<string[]>(DEFAULT_KEYS);
  const items = useRaItems(filter);
  const base = useMemo<RaFilter>(
    () => ({ start: filter.start, end: filter.end, storeIds: filter.storeIds, owner: filter.owner, status: filter.status, skuOrItem: filter.skuOrItem }),
    [filter],
  );
  const summary = useRaSummary(base);
  const options = useRaOptions();
  const set = (patch: Partial<RaPagedFilter>) => setFilter((c) => ({ ...c, ...patch, page: 1 }));

  const rows = useMemo<Row[]>(
    () => (items.data?.rows ?? []).map((r) => ({ ...r, key: `${r.snapshot_date}|${r.store_id}|${r.item_id}` })),
    [items.data],
  );

  const allColumns: ProColumns<Row>[] = [
    { key: "snapshot_date", title: "快照日", width: 110, fixed: "left", render: (_, r) => r.snapshot_date },
    { key: "item", title: "商品ID/品名", width: 230, render: (_, r) => twoLine(<WalmartItemLink itemId={r.item_id} />, sub(r.matched ? r.product_name : UNMATCHED)) },
    { key: "sku", title: "SKU/MSKU", width: 170, render: (_, r) => twoLine(r.local_sku ?? "—", sub(r.msku)) },
    { key: "store", title: "店铺/负责人", width: 180, render: (_, r) => twoLine(r.store_name ?? r.store_id, sub(r.matched ? r.owner : UNMATCHED)) },
    { key: "status", title: "报名状态", width: 100, render: (_, r) => statusText(r.status) },
    { key: "enrolled_at", title: "报名时间", width: 150, render: (_, r) => (r.enrolled_at ? dayjs(r.enrolled_at).format("YYYY-MM-DD HH:mm") : "—") },
    { key: "reviews", title: "近 7 天新增评论", width: 130, align: "right", render: (_, r) => (r.reviews_collected == null ? "—" : r.reviews_collected.toLocaleString()) },
    { key: "price", title: "快照日售价", width: 120, align: "right", render: (_, r) => <FinMoney value={r.price_usd == null ? null : Number(r.price_usd)} cur="USD" /> },
  ];
  const columns = allColumns.filter((c) => columnKeys.includes(String(c.key)));

  const card = summary.data;
  const cards = [
    { key: "enrolled", label: "报名商品数", value: card ? card.enrolled_items.toLocaleString() : "—", hint: card?.latest_snapshot_date ? `快照日 ${card.latest_snapshot_date}` : "区间内最近一次快照", icon: <TagsOutlined aria-hidden="true" />, tone: "blue" },
    { key: "week", label: "本周新增评论", value: card ? card.week_new_reviews.toLocaleString() : "—", hint: "最近一次快照的近 7 天", icon: <CommentOutlined aria-hidden="true" />, tone: "green" },
    { key: "month", label: "本月新增评论", value: card ? card.month_new_reviews.toLocaleString() : "—", hint: card ? `${card.month}，每店每周一份` : "结束日所在月", icon: <RiseOutlined aria-hidden="true" />, tone: "purple" },
    { key: "fee", label: "本月评价加速器费用", value: card ? <FinMoney value={Number(card.month_fee_usd)} cur="USD" /> : "—", hint: card ? `${card.month}，沃尔玛账单` : "沃尔玛账单", icon: <DollarOutlined aria-hidden="true" />, tone: "orange" },
  ];

  const range: [Dayjs, Dayjs] = [dayjs(filter.start), dayjs(filter.end)];
  const searchBox = (key: keyof typeof text, label: string) => (
    <Input.Search allowClear className="review-acc__search" aria-label={label} placeholder={label} value={text[key]}
      onChange={(e) => setText((c) => ({ ...c, [key]: e.target.value }))}
      onSearch={(value) => set({ [key]: value.trim() || undefined } as Partial<RaPagedFilter>)} />
  );
  const filtered = filter.storeIds.length > 0 || Boolean(filter.owner || filter.status || filter.skuOrItem);
  const emptyTitle = items.isPending ? "正在加载" : "没有评价加速器数据";
  const emptyText = items.isPending ? "正在按当前筛选取数，请稍候" : filtered ? "当前筛选下没有快照" : "这个区间还没有报名快照：拉取开关打开后每周会自动拉一次";

  return (
    <PageShell page={page} headerActions={<HelpButton title="评价加速器" sections={HELP} />}>
      <div className="review-acc">
        <section className="review-acc__page-header" aria-label="评价加速器页面说明">
          <div>
            <Typography.Title level={3}>评价加速器</Typography.Title>
            <Typography.Paragraph type="secondary">按周看报名商品和新增评论，按月看沃尔玛扣费；费用分到哪些商品在结算利润看。</Typography.Paragraph>
          </div>
        </section>

        <Card size="small" className="review-acc__toolbar-card">
          <div className="review-acc__toolbar">
            <ReportDateRangePicker aria-label="日期区间" allowClear={false} value={range}
              onChange={(next) => { if (next?.[0] && next[1]) set({ start: next[0].format("YYYY-MM-DD"), end: next[1].format("YYYY-MM-DD") }); }} />
            <ReportFacetSelect mode="multiple" ariaLabel="店铺" placeholder="店铺" unit="家" value={filter.storeIds}
              options={(options.data?.stores ?? []).map((s) => ({ value: s.store_id, label: s.store_name ?? `${s.store_id}（店铺维表无此店）` }))}
              onChange={(next) => set({ storeIds: Array.isArray(next) ? next : [] })} />
            <ReportFacetSelect ariaLabel="报名状态" placeholder="报名状态" value={filter.status} showSearch={false}
              options={(options.data?.statuses ?? []).map((s) => ({ value: s, label: statusText(s) }))}
              onChange={(next) => set({ status: typeof next === "string" && next ? next : undefined })} />
            {searchBox("owner", "负责人")}
            {searchBox("skuOrItem", "SKU / 商品 ID")}
            <ResetButton onClick={() => { setText({ owner: "", skuOrItem: "" }); setFilter(emptyFilter()); }} />
            <span className="review-acc__toolbar-spacer" />
            <Button icon={showStats ? <EyeInvisibleOutlined aria-hidden="true" /> : <EyeOutlined aria-hidden="true" />} onClick={() => setShowStats((v) => !v)}>
              {showStats ? "隐藏统计" : "显示统计"}
            </Button>
            <Tooltip title="列配置">
              <Button className="review-acc__icon-button" aria-label="列配置" icon={<SettingOutlined aria-hidden="true" />} onClick={() => setColumnOpen(true)} />
            </Tooltip>
            <FinanceExportButton permissions={permissions} permissionKey={RA_EXPORT} total={items.data?.total} run={() => exportRaItems(base)} />
          </div>
        </Card>

        {showStats && summary.error && <Alert type="warning" showIcon message={`统计加载失败：${raErrorText(summary.error)}`} />}
        {showStats && (
          <section className="review-acc__summary" aria-label="评价加速器统计">
            {cards.map((c) => (
              <Card key={c.key} size="small" className={`review-acc__summary-card review-acc__summary-card--${c.tone}`}>
                <span className="review-acc__summary-icon">{c.icon}</span>
                <span>
                  <span className="review-acc__summary-label">{c.label}</span>
                  <strong>{c.value}</strong>
                  <small>{c.hint}</small>
                </span>
              </Card>
            ))}
          </section>
        )}

        {items.error ? <Alert type="error" showIcon message={raErrorText(items.error)} /> : (
          <BoardTable<Row> label="评价加速器表格" rowKey="key" rows={rows} columns={columns} resizeKey="sales-review-accelerator" pageSize={PAGE_SIZE}
            serverPage={{ current: filter.page, pageSize: filter.pageSize, total: items.data?.total ?? 0, pageSizeOptions: PAGE_SIZE_OPTIONS, onChange: (next, size) => setFilter((c) => ({ ...c, page: size === c.pageSize ? next : 1, pageSize: size })) }}
            emptyTitle={emptyTitle} emptyText={emptyText} />
        )}
      </div>
      <RuntimeColumnConfigDrawer open={columnOpen} groups={[{ title: "评价加速器字段", fields: COLUMN_FIELDS }]} fixedKeys={FIXED_KEYS} defaultKeys={DEFAULT_KEYS}
        appliedKeys={columnKeys} onApply={(keys) => { setColumnKeys(keys); setColumnOpen(false); }} onClose={() => setColumnOpen(false)}
        onSaveTemplate={() => undefined} />
    </PageShell>
  );
}

export default ReviewAcceleratorPage;
