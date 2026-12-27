/** Current-period trend chart: sales, order profit and margin percentage. */
import { Card } from "antd";
import ReactECharts from "echarts-for-react";
import EmptyState from "@/shared/states/EmptyState";
import {
  currencyDisplayName,
  formatMoneyFixed2,
  formatPercentFixed2,
} from "@/pages/sales/performance-report/performanceReportFormat";
import type { PerformanceReportTrendPoint } from "@/pages/sales/performance-report/performanceReportTypes";

interface PerformanceReportTrendChartProps {
  points: PerformanceReportTrendPoint[];
  currencyCode: string | null;
  canViewProfit: boolean;
  canViewMargin: boolean;
}

const plotNumber = (raw: string | null | undefined): number | null => {
  if (raw == null) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
};

// Narrow 375px layouts leave ~150-260px canvases. Compact two-decimal ticks
// (250.00 / 1.23K / 1.23M) keep long amounts readable without colliding with
// axis names or the adjacent axis tick column.
const axisMoneyFormatter = (value: number) => (
  Number.isFinite(value)
    ? new Intl.NumberFormat("en-US", {
      notation: "compact",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(value)
    : ""
);

const axisPercentFormatter = (value: number) => (
  Number.isFinite(value) ? `${value.toFixed(2)}%` : ""
);

function PerformanceReportTrendChart({
  points,
  currencyCode,
  canViewProfit,
  canViewMargin,
}: PerformanceReportTrendChartProps) {
  const showMargin = canViewProfit && canViewMargin;
  const legendItems = [
    { label: "销售额", color: "#1677ff" },
    ...(canViewProfit ? [{ label: "订单利润", color: "#16a34a" }] : []),
    ...(showMargin ? [{ label: "利润率", color: "#7c3aed" }] : []),
  ];

  if (points.length === 0) {
    return (
      <Card size="small" className="performance-report__card" title={`趋势分析（${currencyDisplayName(currencyCode)}）`}>
        <EmptyState
          compact
          title="当期暂无趋势数据"
          description="当前周期与筛选下没有日行数据；空集不表示金额为 0。"
        />
      </Card>
    );
  }

  const categories = points.map((point) => point.date_la.slice(5));
  const salesValues = points.map((point) => plotNumber(point.totals.sales));
  const profitValues = points.map((point) => plotNumber(point.totals.order_profit));
  const marginValues = points.map((point) => plotNumber(point.totals.margin_pct));

  const series: Record<string, unknown>[] = [
    {
      name: "销售额",
      type: "line",
      smooth: true,
      symbol: "circle",
      symbolSize: 6,
      connectNulls: false,
      lineStyle: { width: 2.5, color: "#1677ff" },
      itemStyle: { color: "#1677ff" },
      data: salesValues,
    },
  ];
  if (canViewProfit) {
    series.push({
      name: "订单利润",
      type: "line",
      smooth: true,
      symbol: "circle",
      symbolSize: 6,
      connectNulls: false,
      lineStyle: { width: 2.5, color: "#16a34a" },
      itemStyle: { color: "#16a34a" },
      data: profitValues,
    });
  }
  if (showMargin) {
    series.push({
      name: "利润率",
      type: "line",
      smooth: true,
      symbol: "circle",
      symbolSize: 6,
      connectNulls: false,
      yAxisIndex: 1,
      lineStyle: { width: 2.5, color: "#7c3aed", type: "dashed" },
      itemStyle: { color: "#7c3aed" },
      data: marginValues,
    });
  }

  const option = {
    animationDuration: 240,
    tooltip: {
      trigger: "axis",
      renderMode: "richText",
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params];
        const first = list[0];
        const dataIndex = (
          first && typeof first === "object" && "dataIndex" in first
            ? Number((first as { dataIndex?: unknown }).dataIndex)
            : -1
        );
        const point = Number.isInteger(dataIndex) ? points[dataIndex] : undefined;
        if (!point) return "";
        const lines = [
          point.date_la,
          `销售额：${formatMoneyFixed2(point.totals.sales, currencyCode)}`,
        ];
        if (canViewProfit) {
          lines.push(`订单利润：${formatMoneyFixed2(point.totals.order_profit, currencyCode)}`);
        }
        if (showMargin) {
          lines.push(`利润率：${formatPercentFixed2(point.totals.margin_pct)}`);
        }
        return lines.join("\n");
      },
    },
    grid: { top: 42, right: showMargin ? 48 : 16, bottom: 24, left: 54 },
    xAxis: {
      type: "category",
      boundaryGap: false,
      axisLine: { lineStyle: { color: "#cbd5e1" } },
      axisTick: { show: false },
      axisLabel: { color: "#667085", fontSize: 12 },
      data: categories,
    },
    yAxis: showMargin
      ? [
          {
            type: "value",
            name: currencyDisplayName(currencyCode),
            nameTextStyle: { color: "#667085", fontSize: 11, align: "right" },
            axisLine: { show: false },
            axisTick: { show: false },
            axisLabel: { color: "#667085", fontSize: 11, margin: 4, formatter: axisMoneyFormatter },
            splitLine: { lineStyle: { color: "#e5eaf3", type: "dashed" } },
          },
          {
            type: "value",
            name: "利润率",
            nameTextStyle: { color: "#667085", fontSize: 11, align: "right" },
            axisLine: { show: false },
            axisTick: { show: false },
            axisLabel: { color: "#667085", fontSize: 11, margin: 4, formatter: axisPercentFormatter },
            splitLine: { show: false },
          },
        ]
      : {
          type: "value",
          name: currencyDisplayName(currencyCode),
          nameTextStyle: { color: "#667085", fontSize: 11, align: "right" },
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: { color: "#667085", fontSize: 11, margin: 4, formatter: axisMoneyFormatter },
          splitLine: { lineStyle: { color: "#e5eaf3", type: "dashed" } },
        },
    series,
  };

  return (
    <section aria-label="运营业绩趋势图">
      <Card
        size="small"
        className="performance-report__card performance-report__chart-card"
        title={`趋势分析（${currencyDisplayName(currencyCode)}）`}
      >
        <div className="performance-report__chart-legend" role="list" aria-label="趋势图例">
          {legendItems.map((item) => (
            <span key={item.label} role="listitem" className="performance-report__chart-legend-item">
              <span
                className="performance-report__chart-legend-marker"
                style={{ background: item.color }}
                aria-hidden="true"
              />
              {item.label}
            </span>
          ))}
        </div>
        <div className="performance-report__chart">
          <ReactECharts option={option} notMerge lazyUpdate style={{ height: 240 }} />
        </div>
      </Card>
    </section>
  );
}

export default PerformanceReportTrendChart;
