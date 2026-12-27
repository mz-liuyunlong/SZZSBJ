// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import PerformanceReportTrendChart from "@/pages/sales/performance-report/components/PerformanceReportTrendChart";
import type { PerformanceReportTotals, PerformanceReportTrendPoint } from "@/pages/sales/performance-report/performanceReportTypes";

const captured = vi.hoisted(() => ({ option: null as Record<string, unknown> | null }));

vi.mock("echarts-for-react", () => ({
  default: ({ option }: { option: Record<string, unknown> }) => {
    captured.option = option;
    return <div data-testid="echarts-mock" />;
  },
}));

const totals = (patch: Partial<PerformanceReportTotals> = {}): PerformanceReportTotals => ({
  rows: 1,
  sales: "1234567.89",
  order_profit: "98765.43",
  margin_pct: "12.345",
  ads: "100.00",
  sem: "20.00",
  ads_including_sem: "120.00",
  missing: {},
  warnings: [],
  ...patch,
});

const points: PerformanceReportTrendPoint[] = [
  { date_la: "2026-12-23", totals: totals() },
  { date_la: "2026-12-24", totals: totals({ sales: "250", order_profit: "10", margin_pct: "8.5" }) },
];

interface AxisConfig {
  name?: string;
  nameTextStyle?: { align?: string };
  axisLabel?: { formatter?: (value: number) => string };
}

interface CapturedOption {
  legend?: unknown;
  grid: { left: number; right: number; top: number; bottom: number };
  series: { name: string }[];
  yAxis: AxisConfig | AxisConfig[];
  tooltip: { formatter: (params: unknown) => string };
}

const readOption = () => captured.option as unknown as CapturedOption;

afterEach(() => {
  cleanup();
  captured.option = null;
});

describe("PerformanceReportTrendChart", () => {
  it("keeps the legend in HTML above the canvas and reserves compact axis margins", () => {
    render(
      <PerformanceReportTrendChart
        points={points}
        currencyCode="USD"
        canViewProfit
        canViewMargin
      />,
    );

    const legend = screen.getByRole("list", { name: "趋势图例" });
    expect(legend).toBeVisible();
    expect(legend.querySelectorAll('[role="listitem"]')).toHaveLength(3);
    expect(legend).toHaveTextContent("销售额");
    expect(legend).toHaveTextContent("订单利润");
    expect(legend).toHaveTextContent("利润率");
    expect(screen.getByTestId("echarts-mock")).toBeInTheDocument();

    const option = readOption();
    expect(option.legend).toBeUndefined();
    expect(option.grid).toEqual({ top: 42, right: 48, bottom: 24, left: 54 });
    const yAxis = Array.isArray(option.yAxis) ? option.yAxis : [option.yAxis];
    expect(yAxis).toHaveLength(2);
    expect(yAxis[0].name).toBe("USD");
    expect(yAxis[1].name).toBe("利润率");
    expect(yAxis[0].nameTextStyle?.align).toBe("right");
    expect(yAxis[1].nameTextStyle?.align).toBe("right");

    const moneyFormatter = yAxis[0].axisLabel?.formatter;
    expect(moneyFormatter?.(250)).toBe("250.00");
    expect(moneyFormatter?.(1234.56)).toBe("1.23K");
    expect(moneyFormatter?.(1234567.89)).toBe("1.23M");
    const percentFormatter = yAxis[1].axisLabel?.formatter;
    expect(percentFormatter?.(12.345)).toBe("12.35%");

    expect(option.series.map((item) => item.name)).toEqual(["销售额", "订单利润", "利润率"]);
    const tooltipText = option.tooltip.formatter([{ dataIndex: 0 }]);
    expect(tooltipText).toContain("销售额：$1,234,567.89");
    expect(tooltipText).toContain("订单利润：$98,765.43");
    expect(tooltipText).toContain("利润率：12.35%");
  });

  it("renders only permitted series and legend entries when field permissions are hidden", () => {
    const view = render(
      <PerformanceReportTrendChart
        points={points}
        currencyCode="USD"
        canViewProfit={false}
        canViewMargin
      />,
    );
    let legend = screen.getByRole("list", { name: "趋势图例" });
    expect(Array.from(legend.querySelectorAll('[role="listitem"]')).map((item) => item.textContent))
      .toEqual(["销售额"]);
    let option = readOption();
    expect(option.series.map((item) => item.name)).toEqual(["销售额"]);
    expect(Array.isArray(option.yAxis)).toBe(false);
    expect(option.grid.right).toBe(16);

    view.rerender(
      <PerformanceReportTrendChart
        points={points}
        currencyCode="USD"
        canViewProfit
        canViewMargin={false}
      />,
    );
    legend = screen.getByRole("list", { name: "趋势图例" });
    expect(Array.from(legend.querySelectorAll('[role="listitem"]')).map((item) => item.textContent))
      .toEqual(["销售额", "订单利润"]);
    option = readOption();
    expect(option.series.map((item) => item.name)).toEqual(["销售额", "订单利润"]);
    expect(Array.isArray(option.yAxis)).toBe(false);
  });

  it("shows an honest empty state without mounting the chart when no trend points exist", () => {
    render(
      <PerformanceReportTrendChart
        points={[]}
        currencyCode="USD"
        canViewProfit
        canViewMargin
      />,
    );
    expect(screen.getByText("当期暂无趋势数据")).toBeVisible();
    expect(screen.queryByTestId("echarts-mock")).not.toBeInTheDocument();
  });
});
