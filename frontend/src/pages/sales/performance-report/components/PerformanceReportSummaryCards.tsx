/** Core KPI cards with previous-period comparison and missing-data hints. */
import {
  DollarOutlined,
  FundOutlined,
  LockOutlined,
  PercentageOutlined,
  SoundOutlined,
} from "@ant-design/icons";
import { Card, Statistic, Tag, Tooltip, Typography } from "antd";
import type { CSSProperties, ReactNode } from "react";
import {
  EMPTY_VALUE,
  currencyDisplayName,
  formatCount,
  formatMoneyFixed2,
  formatPercentFixed2,
  missingCountItems,
} from "@/pages/sales/performance-report/performanceReportFormat";
import type { PerformanceReportCurrency } from "@/pages/sales/performance-report/performanceReportTypes";

interface PerformanceReportSummaryCardsProps {
  currency: PerformanceReportCurrency | null;
  canViewProfit: boolean;
  canViewMargin: boolean;
}

interface MetricHint {
  key: string;
  text: string;
  tone?: "warning" | "info";
}

interface ChangeSummary {
  text: string;
  direction: "up" | "down" | "flat";
}

const changeSummary = (raw: string | null | undefined): ChangeSummary => {
  const formatted = formatPercentFixed2(raw, { signed: true });
  if (formatted === EMPTY_VALUE) return { text: "环比 —", direction: "flat" };
  if (formatted.startsWith("-")) return { text: `环比 ${formatted}`, direction: "down" };
  if (formatted.startsWith("+")) return { text: `环比 ${formatted}`, direction: "up" };
  return { text: `环比 ${formatted}`, direction: "flat" };
};

const relevantMissingHints = (
  currency: PerformanceReportCurrency | null,
  keys: string[],
): MetricHint[] => (
  missingCountItems(currency?.current?.missing)
    .filter((item) => keys.includes(item.key))
    .map((item) => ({
      key: item.key,
      text: `${item.label} ${formatCount(item.count)} 行`,
      tone: "warning",
    }))
);

function MetricCard({
  label,
  icon,
  accent,
  value,
  valueLabel,
  change,
  previousLabel,
  hints = [],
  note,
  lockedReason,
}: {
  label: string;
  icon: ReactNode;
  accent: string;
  value: string;
  valueLabel: string;
  change?: ChangeSummary;
  previousLabel?: string;
  hints?: MetricHint[];
  note?: string;
  lockedReason?: string;
}) {
  return (
    <Card
      size="small"
      className="performance-report__metric-card"
      style={{ "--metric-accent": accent } as CSSProperties}
    >
      <div role="group" aria-label={`${label}指标`} className="performance-report__metric-inner">
        <div className="performance-report__metric-head">
          <span className="performance-report__metric-icon" aria-hidden="true">{icon}</span>
          <span className="performance-report__metric-title">{label}</span>
        </div>
        <div aria-label={valueLabel}>
          <Statistic
            className="performance-report__metric-statistic"
            value={value}
            valueStyle={{ color: lockedReason ? "#98a2b3" : "#101828" }}
          />
        </div>
        {lockedReason ? (
          <Tooltip title={lockedReason}>
            <Tag icon={<LockOutlined aria-hidden="true" />} className="performance-report__locked-tag">
              无查看权限
            </Tag>
          </Tooltip>
        ) : (
          <>
            {change && (
              <span
                className={`performance-report__metric-change performance-report__metric-change--${change.direction}`}
              >
                {change.text}
              </span>
            )}
            {previousLabel && (
              <span className="performance-report__metric-previous">{previousLabel}</span>
            )}
            {note && (
              <Typography.Text type="secondary" className="performance-report__metric-note">
                {note}
              </Typography.Text>
            )}
            {hints.length > 0 && (
              <div className="performance-report__metric-hints">
                {hints.map((hint) => (
                  <Tag key={hint.key} color={hint.tone === "warning" ? "warning" : "default"}>
                    {hint.text}
                  </Tag>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </Card>
  );
}

function PerformanceReportSummaryCards({
  currency,
  canViewProfit,
  canViewMargin,
}: PerformanceReportSummaryCardsProps) {
  const current = currency?.current ?? null;
  const previous = currency?.previous ?? null;
  const changePct = currency?.change_pct;
  const currencyCode = currency?.currency_code ?? null;
  const amount = (value: string | null | undefined) => formatMoneyFixed2(value, currencyCode);
  const percent = (value: string | null | undefined) => formatPercentFixed2(value);
  const previousMoney = (value: string | null | undefined) => (
    previous ? `上期 ${amount(value)}` : "上期 —"
  );
  const previousPercent = (value: string | null | undefined) => (
    previous ? `上期 ${percent(value)}` : "上期 —"
  );

  const salesValue = current ? amount(current.sales) : EMPTY_VALUE;
  const profitValue = current ? amount(current.order_profit) : EMPTY_VALUE;
  const marginValue = current ? percent(current.margin_pct) : EMPTY_VALUE;
  const adsValue = current ? amount(current.ads_including_sem) : EMPTY_VALUE;
  const rowsNote = current ? `当期 ${formatCount(current.rows)} 行 · 币种 ${currencyDisplayName(currencyCode)}` : "当期无数据";

  return (
    <section className="performance-report__summary" aria-label="运营业绩核心指标">
      <MetricCard
        label="销售额"
        icon={<DollarOutlined />}
        accent="#1677ff"
        value={salesValue}
        valueLabel={`当期销售额 ${salesValue}`}
        change={changeSummary(changePct?.sales)}
        previousLabel={previousMoney(previous?.sales)}
        note={rowsNote}
        hints={[
          ...relevantMissingHints(currency, ["sales_amount", "currency"]),
          ...(current && current.sales == null
            ? [{ key: "sales_null", text: "当期销售额缺失", tone: "warning" as const }]
            : []),
        ]}
      />

      <MetricCard
        label="订单利润"
        icon={<FundOutlined />}
        accent="#16a34a"
        value={canViewProfit ? profitValue : "无权限"}
        valueLabel={canViewProfit ? `当期订单利润 ${profitValue}` : "当期订单利润无查看权限"}
        lockedReason={canViewProfit ? undefined : "缺少利润字段权限 field:sales:order-profit:gross-profit"}
        change={canViewProfit ? changeSummary(changePct?.order_profit) : undefined}
        previousLabel={canViewProfit ? previousMoney(previous?.order_profit) : undefined}
        hints={canViewProfit ? [
          ...relevantMissingHints(currency, ["gross_profit_amount", "incomplete_cost", "currency_mismatch"]),
          ...(current && current.order_profit == null
            ? [{ key: "profit_null", text: "当期利润缺失", tone: "warning" as const }]
            : []),
        ] : []}
      />

      <MetricCard
        label="利润率"
        icon={<PercentageOutlined />}
        accent="#7c3aed"
        value={canViewProfit && canViewMargin ? marginValue : "无权限"}
        valueLabel={
          canViewProfit && canViewMargin
            ? `当期利润率 ${marginValue}`
            : "当期利润率无查看权限"
        }
        lockedReason={
          !canViewProfit
            ? "缺少利润字段权限 field:sales:order-profit:gross-profit"
            : !canViewMargin
              ? "缺少利润率字段权限 field:sales:order-profit:profit-margin"
              : undefined
        }
        previousLabel={canViewProfit && canViewMargin ? previousPercent(previous?.margin_pct) : undefined}
        note={canViewProfit && canViewMargin ? "利润率 = 订单利润 / 销售额；销售额非正、缺失或币种不一致时不计算" : undefined}
        hints={canViewProfit && canViewMargin
          ? relevantMissingHints(currency, ["gross_profit_amount", "sales_amount", "currency_mismatch"])
          : []}
      />

      <MetricCard
        label="广告费（含 SEM）"
        icon={<SoundOutlined />}
        accent="#f97316"
        value={canViewProfit ? adsValue : "无权限"}
        valueLabel={canViewProfit ? `当期广告费含SEM ${adsValue}` : "当期广告费无查看权限"}
        lockedReason={canViewProfit ? undefined : "缺少利润字段权限 field:sales:order-profit:gross-profit"}
        change={canViewProfit ? changeSummary(changePct?.ads_including_sem) : undefined}
        previousLabel={canViewProfit ? previousMoney(previous?.ads_including_sem) : undefined}
        note={canViewProfit && current
          ? `广告 ${amount(current.ads)} + SEM ${amount(current.sem)}`
          : undefined}
        hints={canViewProfit
          ? relevantMissingHints(currency, ["ad_spend_amount", "sem_ad_spend_amount", "currency"])
          : []}
      />
    </section>
  );
}

export default PerformanceReportSummaryCards;
