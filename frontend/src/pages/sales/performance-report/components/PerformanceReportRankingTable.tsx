/** Store / owner performance ranking table with complete per-dimension quality details. */
import { Card, Empty, Table, Tag, Typography } from "antd";
import type { TableProps } from "antd";
import { useMemo } from "react";
import {
  currencyDisplayName,
  formatCount,
  formatMoneyFixed2,
  formatPercentFixed2,
  missingCountItems,
  warningList,
} from "@/pages/sales/performance-report/performanceReportFormat";
import type {
  PerformanceReportRankRow,
  PerformanceReportStoreOption,
  PerformanceReportTotals,
} from "@/pages/sales/performance-report/performanceReportTypes";

interface PerformanceReportRankingTableProps {
  title: string;
  ariaLabel: string;
  dimension: "store" | "owner";
  rows: PerformanceReportRankRow[];
  storeOptions: PerformanceReportStoreOption[];
  currencyCode: string | null;
  canViewProfit: boolean;
  canViewMargin: boolean;
  emptyDescription: string;
}

function QualityCell({ totals }: { totals: PerformanceReportTotals | null }) {
  if (!totals) return <span>{EMPTY_TEXT}</span>;
  const items = missingCountItems(totals.missing);
  const warnings = warningList(totals);
  if (items.length === 0 && warnings.length === 0) {
    return <span className="performance-report__quality-ok">无缺项</span>;
  }
  return (
    <div className="performance-report__quality-cell">
      {items.length > 0 && (
        <div className="performance-report__quality-tags">
          {items.map((item) => (
            <Tag key={item.key} color="warning">
              {item.label} {formatCount(item.count)}
            </Tag>
          ))}
        </div>
      )}
      {warnings.length > 0 && (
        <ul className="performance-report__quality-warnings">
          {warnings.map((warning, index) => (
            <li key={`${index}-${warning}`}>{warning}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

const EMPTY_TEXT = "—";

function PerformanceReportRankingTable({
  title,
  ariaLabel,
  dimension,
  rows,
  storeOptions,
  currencyCode,
  canViewProfit,
  canViewMargin,
  emptyDescription,
}: PerformanceReportRankingTableProps) {
  const storeNameById = useMemo(
    () => new Map(storeOptions.map((store) => [store.store_id, store.store_name])),
    [storeOptions],
  );

  const columns: TableProps<PerformanceReportRankRow>["columns"] = [
    {
      title: "排名",
      dataIndex: "rank",
      key: "rank",
      width: 68,
      align: "center",
      render: (rank: number) => <span className="performance-report__rank">#{rank}</span>,
    },
    {
      title: dimension === "store" ? "店铺" : "负责人",
      dataIndex: "key",
      key: "key",
      width: dimension === "store" ? 200 : 140,
      render: (key: string | null) => {
        if (dimension === "owner") {
          return key ?? <Typography.Text type="secondary">未归属</Typography.Text>;
        }
        if (key == null) {
          return <Typography.Text type="secondary">未归属</Typography.Text>;
        }
        const storeName = storeNameById.get(key);
        if (!storeName) return key;
        return (
          <span className="performance-report__store-cell">
            <span>{storeName}</span>
            <Typography.Text type="secondary" className="performance-report__store-id">{key}</Typography.Text>
          </span>
        );
      },
    },
    {
      title: "销售额",
      key: "sales",
      width: 132,
      align: "right",
      render: (_, row) => formatMoneyFixed2(row.totals.sales, currencyCode),
    },
    ...(canViewProfit ? [{
      title: "订单利润",
      key: "order_profit",
      width: 132,
      align: "right" as const,
      render: (_: unknown, row: PerformanceReportRankRow) => formatMoneyFixed2(row.totals.order_profit, currencyCode),
    }] : []),
    ...(canViewProfit && canViewMargin ? [{
      title: "利润率",
      key: "margin_pct",
      width: 104,
      align: "right" as const,
      render: (_: unknown, row: PerformanceReportRankRow) => formatPercentFixed2(row.totals.margin_pct),
    }] : []),
    ...(canViewProfit ? [{
      title: "广告费（含 SEM）",
      key: "ads_including_sem",
      width: 148,
      align: "right" as const,
      render: (_: unknown, row: PerformanceReportRankRow) => formatMoneyFixed2(row.totals.ads_including_sem, currencyCode),
    }] : []),
    {
      title: "数据行数",
      key: "rows",
      width: 96,
      align: "right",
      render: (_, row) => formatCount(row.totals.rows),
    },
    {
      title: "数据质量",
      key: "quality",
      width: 280,
      render: (_, row) => <QualityCell totals={row.totals} />,
    },
  ];

  return (
    <section aria-label={ariaLabel} className="performance-report__ranking-section">
      <Card
        size="small"
        className="performance-report__card performance-report__ranking-card"
        title={`${title}（${currencyDisplayName(currencyCode)}）`}
        extra={<Tag>{formatCount(rows.length)} 项</Tag>}
      >
        <Table<PerformanceReportRankRow>
          columns={columns}
          dataSource={rows}
          rowKey={(row) => `${row.rank}-${row.key ?? "__unassigned__"}`}
          pagination={false}
          size="small"
          scroll={{ x: "max-content" }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={emptyDescription}
              />
            ),
          }}
        />
      </Card>
    </section>
  );
}

export default PerformanceReportRankingTable;
