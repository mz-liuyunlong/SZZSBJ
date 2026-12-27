/** Complete data-quality panel: backend warnings plus every missing-count key. */
import { Alert, Card, Table, Typography } from "antd";
import type { TableProps } from "antd";
import {
  currencyDisplayName,
  formatCount,
  missingComparisonRows,
  warningList,
  type MissingComparisonRow,
} from "@/pages/sales/performance-report/performanceReportFormat";
import type { PerformanceReportCurrency } from "@/pages/sales/performance-report/performanceReportTypes";

interface PerformanceReportDataQualityProps {
  currency: PerformanceReportCurrency | null;
  canViewProfit: boolean;
  canViewMargin: boolean;
}

const columns: TableProps<MissingComparisonRow>["columns"] = [
  {
    title: "缺项类型",
    dataIndex: "label",
    key: "label",
    render: (_, row) => (row.known ? row.label : `${row.label}（未登记键）`),
  },
  {
    title: "当期",
    dataIndex: "current",
    key: "current",
    width: 96,
    align: "right",
    render: (value: number) => formatCount(value),
  },
  {
    title: "上期",
    dataIndex: "previous",
    key: "previous",
    width: 96,
    align: "right",
    render: (value: number) => formatCount(value),
  },
];

function PerformanceReportDataQuality({
  currency,
  canViewProfit,
  canViewMargin,
}: PerformanceReportDataQualityProps) {
  const current = currency?.current ?? null;
  const previous = currency?.previous ?? null;
  const currentWarnings = warningList(current);
  const previousWarnings = warningList(previous);
  const missingRows = missingComparisonRows(current, previous);
  const currencyLabel = currencyDisplayName(currency?.currency_code);

  return (
    <section aria-label="数据质量提示">
      <Card
        size="small"
        className="performance-report__card performance-report__quality-card"
        title={`数据质量提示（${currencyLabel}）`}
      >
        {!currency ? (
          <Typography.Paragraph type="secondary">
            当前筛选下暂无数据，因此没有数据质量提示。
          </Typography.Paragraph>
        ) : (
          <div className="performance-report__quality-panel">
            {currentWarnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message="当期数据质量提示"
                description={(
                  <ul className="performance-report__warning-list">
                    {currentWarnings.map((warning, index) => (
                      <li key={`current-${index}-${warning}`}>{warning}</li>
                    ))}
                  </ul>
                )}
              />
            )}
            {previousWarnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message="上期数据质量提示"
                description={(
                  <ul className="performance-report__warning-list">
                    {previousWarnings.map((warning, index) => (
                      <li key={`previous-${index}-${warning}`}>{warning}</li>
                    ))}
                  </ul>
                )}
              />
            )}
            {currentWarnings.length === 0 && previousWarnings.length === 0 && (
              <Alert
                type={missingRows.length > 0 ? "info" : "success"}
                showIcon
                message={
                  missingRows.length > 0
                    ? "接口未返回文字提示，但存在缺项计数，请见下表。"
                    : canViewProfit
                      ? "接口未报告缺失提示"
                      : "缺少利润字段权限，利润、广告费及相关缺失提示未返回"
                }
                description={
                  canViewProfit
                    ? "未报告缺失不等于数据完整，仍需结合数据范围、来源与时效核对。"
                    : "不能据此判断利润或数据完整性；请先核对 field:sales:order-profit:gross-profit 授权。"
                }
              />
            )}

            {missingRows.length > 0 && (
              <div className="performance-report__missing-table">
                <Typography.Text strong>缺项计数</Typography.Text>
                <Table<MissingComparisonRow>
                  columns={columns}
                  dataSource={missingRows}
                  rowKey="key"
                  pagination={false}
                  size="small"
                  bordered
                />
              </div>
            )}

            {!canViewProfit && (
              <Alert
                type="info"
                showIcon
                message="利润相关缺项与提示未返回"
                description="当前账号缺少字段权限 field:sales:order-profit:gross-profit，接口不返回利润、广告费及对应缺项键与提示；不能据此判断数据完整。"
              />
            )}
            {canViewProfit && !canViewMargin && (
              <Alert
                type="info"
                showIcon
                message="利润率未返回"
                description="当前账号缺少字段权限 field:sales:order-profit:profit-margin，利润率值不展示；利润金额仍按权限返回。"
              />
            )}

            <Typography.Paragraph type="secondary" className="performance-report__quality-note">
              缺失提示：缺失的金额或比率以「—」展示；已知币种的缺项金额按页面汇总口径计入零值，必须结合缺项行数阅读，不能视为数据完整。以上提示与缺项计数按当前币种完整展示。
            </Typography.Paragraph>
          </div>
        )}
      </Card>
    </section>
  );
}

export default PerformanceReportDataQuality;
