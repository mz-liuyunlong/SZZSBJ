/**
 * 广告 → SEM → SEM 账单（Rocky 2026-12-01）：按 时间 × 店铺 看 SEM 扣费、返还、净额，并和接口扣费记录核对。
 * - 账单数以沃尔玛账单的 SEM 行为准（按账单行日期归期）；接口数只用来核对，对不上的差额标红。
 * - 返还（账单上的正数 SEM 行）是公司收入，记在账单行所在月份，不分摊到产品。
 * - 只读，暂时只给超管；数据由任务中心「沃尔玛 SEM 广告同步」每天三次拉取。
 * - 「导出」要单独的导出权限（action:ads:sem-billing:export，Rocky 2026-12-14）。
 */
import { Alert, Tooltip, Typography } from "antd";
import type { ProColumns } from "@ant-design/pro-components";
import { useMemo, useState } from "react";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import FinanceBoardFrame, { FinMoney } from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton, { type HelpSection } from "@/pages/finance/payout-recon/HelpButton";
import FinanceExportButton from "@/pages/finance/FinanceExportButton";
import SemFilterBar from "./SemFilterBar";
import { defaultBaseFilter, emptyCopy, exportSemBilling, freshnessText, num, periodText, SEM_BILLING_EXPORT, semErrorText, storeOptions, useSemBilling, useSemFreshness, useSemStores, type ApiBillingRow, type SemBaseFilter } from "./semApi";
import "./sem.css";

const HELP: HelpSection[] = [
  { title: "这页做什么", body: "按时间和店铺汇总沃尔玛 SEM 广告的扣费和返还，并和沃尔玛接口的扣费记录核对。" },
  { title: "账单数", body: "取沃尔玛账单里的 SEM 行，按账单行日期归到日 / 周 / 月 / 年。扣费是负数，返还是正数，净额 = 扣费 + 返还。" },
  { title: "返还", body: "返还是公司收入，记在账单行所在的月份，不分摊到产品。" },
  { title: "接口数和差额", body: "接口数来自沃尔玛 SEM 扣费记录接口，按扣费日期归期。差额 = 账单数 − 接口数，不为 0 的标红；常见原因是账单还没出或接口还没同步到。" },
  { title: "币种", body: "默认美元；切到人民币按财务的月汇率换算。某个月没有汇率时，那个月的金额显示「—」，页面上方会列出缺汇率的月份。" },
  { title: "数据更新", body: "任务中心「沃尔玛 SEM 广告同步」每天三次拉取。周从周一开始。" },
  { title: "导出", body: "「导出」按当前筛选导出全部行，金额是数字可以直接求和。导出要单独的导出权限。" },
];

type Row = ApiBillingRow & { key: string };

const Money = ({ value, currency }: { value: string | null; currency: string }) => <FinMoney value={num(value)} cur={currency} />;

/**
 * 差额：为 0 正常显示，不为 0 标红并提示原因。
 * 公共金额样式 .report-table-metric 写死了文字颜色，外面包一层 Typography 的红色会被盖掉，
 * 所以用本页样式 ads-sem__diff 直接给里面的金额上红色（5174 预览发现）。
 */
function Diff({ value, currency }: { value: string | null; currency: string }) {
  const amount = num(value);
  if (amount == null || amount === 0) return <Money value={value} currency={currency} />;
  return (
    <Tooltip title="账单和接口对不上：一般是这几天的账单还没出（沃尔玛两周出一期），或接口还没同步到">
      <span className="ads-sem__diff"><Money value={value} currency={currency} /></span>
    </Tooltip>
  );
}

function SemBillingPage({ page, permissions }: { page: NavigationPage; permissions?: readonly string[] }) {
  const [filter, setFilter] = useState<SemBaseFilter>(() => defaultBaseFilter());
  const billing = useSemBilling(filter);
  const freshness = useSemFreshness();
  const stores = storeOptions(useSemStores().data);
  const currency = billing.data?.currency ?? filter.currency;
  const granularity = billing.data?.granularity ?? filter.granularity;

  const rows = useMemo<Row[]>(() => (billing.data?.rows ?? []).map((row) => ({ ...row, key: `${row.period}|${row.store_id}` })), [billing.data]);

  const money = (key: keyof ApiBillingRow, title: string, diff = false): ProColumns<Row> => ({
    key, title, width: 130, align: "right",
    render: (_, row) => (diff ? <Diff value={row[key]} currency={currency} /> : <Money value={row[key]} currency={currency} />),
  });
  const columns: ProColumns<Row>[] = [
    { key: "period", title: "时间", width: 130, fixed: "left", render: (_, row) => periodText(row.period, granularity) },
    { key: "store", title: "店铺", width: 160, fixed: "left", render: (_, row) => row.store_name ?? row.store_id },
    money("bill_charge", "账单扣费"),
    money("bill_refund", "账单返还"),
    money("bill_net", "净额"),
    money("api_charge", "接口扣费"),
    money("api_refund", "接口返还"),
    money("charge_diff", "扣费差额", true),
    money("refund_diff", "返还差额", true),
  ];

  const totals = billing.data?.totals;
  const totalCells = totals ? {
    store: <Typography.Text strong>合计</Typography.Text>,
    bill_charge: <Money value={totals.bill_charge} currency={currency} />,
    bill_refund: <Money value={totals.bill_refund} currency={currency} />,
    bill_net: <Money value={totals.bill_net} currency={currency} />,
    api_charge: <Money value={totals.api_charge} currency={currency} />,
    api_refund: <Money value={totals.api_refund} currency={currency} />,
    charge_diff: <Diff value={totals.charge_diff} currency={currency} />,
    refund_diff: <Diff value={totals.refund_diff} currency={currency} />,
  } : undefined;

  const empty = emptyCopy(billing.isPending, filter.storeIds.length > 0, { title: "没有 SEM 账单", filtered: "当前筛选下没有 SEM 账单", empty: "这个日期区间没有 SEM 扣费或返还" });
  const fxMissing = billing.data?.fx_missing_months ?? [];
  const note = freshnessText(freshness.data);
  const subtitle = billing.data ? `${rows.length.toLocaleString()} 行${note ? ` · ${note}` : ""}` : note;

  return (
    <PageShell page={page} headerActions={<HelpButton title="SEM 账单" sections={HELP} />}>
      <FinanceBoardFrame title="SEM 账单" subtitle={subtitle} preview={false} loading={billing.isPending}
        toolbar={<SemFilterBar value={filter} stores={stores} onChange={(patch) => setFilter((c) => ({ ...c, ...patch }))} onReset={() => setFilter(defaultBaseFilter())}
          extra={<FinanceExportButton permissions={permissions} permissionKey={SEM_BILLING_EXPORT} total={billing.data ? rows.length : undefined} run={() => exportSemBilling(filter)} />} />}
        summary={fxMissing.length ? (
          <div className="ads-sem__notes">
            <Alert type="warning" showIcon message={`以下月份还没有财务汇率，人民币金额显示「—」：${fxMissing.join("、")}`} />
          </div>
        ) : undefined}>
        {billing.error ? <Alert type="error" showIcon message={semErrorText(billing.error)} /> : (
          <BoardTable<Row> label="SEM 账单表格" rowKey="key" rows={rows} columns={columns} resizeKey="ads-sem-billing" totals={totalCells}
            emptyTitle={empty.title} emptyText={empty.text} />
        )}
      </FinanceBoardFrame>
    </PageShell>
  );
}

export default SemBillingPage;
