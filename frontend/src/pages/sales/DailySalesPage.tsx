import type { SalesReportSort } from "@/pages/sales/reportSort";
import { BackendRequestError } from "@/api/backendApi";
/** Daily-sales page backed by DATA-PAGES MART API. */
import {
  CloudDownloadOutlined,
  EyeInvisibleOutlined,
  EyeOutlined,
  SettingOutlined,
} from "@ant-design/icons";
import { Button, Card, Modal, Tooltip, Typography, message } from "antd";
import { useEffect, useMemo, useRef, useState, type Key } from "react";
import PageShell from "@/components/page/PageShell";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import {
  REPORT_TABLE_DEFAULT_PAGE_SIZE,
  normalizeReportTablePageSize,
} from "@/components/report-table/pagination";
import type { NavigationPage } from "@/config/navigation";
import DailySalesCharts from "@/pages/sales/components/DailySalesCharts";
import DailySalesSummaryCards from "@/pages/sales/components/DailySalesSummaryCards";
import DailySalesTable from "@/pages/sales/components/DailySalesTable";
import DailySalesExportModal from "@/pages/sales/components/DailySalesExportModal";
import DailySalesToolbar, {
  type DailySalesFilters,
} from "@/pages/sales/components/DailySalesToolbar";
import ListingAnalysisModal, { type ListingAnalysisSource } from "@/shared/listing-analysis";
import { fetchDailySalesRows, type DailySalesServerSummary } from "@/pages/sales/dailySalesApi";
import {
  dailySalesColumnFields,
  dateRangeForPreset,
  fixedDailySalesColumnKeys,
  type DailySalesRefundSummary,
  type DailySalesRow,
} from "@/pages/sales/dailySalesTypes";
import { fetchSalesFilterOptions, emptySalesFilterOptions, type SalesFilterOptions } from "@/pages/sales/salesFilterOptionsApi";
import { mergeSelectedFilterOptions } from "@/shared/report-filters";
import { previousComparableDateRange } from "@/pages/sales/summaryComparison";
import { loadColumns, saveColumns } from "./dailySalesColumnPreferences";
import { DailySalesTemplates } from "./DailySalesTemplates";
import "@/pages/sales/DailySalesPage.css";

const EXPORT_PENDING = "导出";


const createInitialFilters = (): DailySalesFilters => ({
  platforms: [],
  owners: [],
  stores: [],
  currency: "USD",
  datePreset: "custom",
  dateRange: dateRangeForPreset("today"),
  searchField: "sku",
  keyword: "",
});

const defaultColumnKeys = dailySalesColumnFields
  .map((field) => field.key)
  .filter((key) => !["platform", "wfsLowPriceSurcharge"].includes(key));
const defaultColumnWidths = Object.fromEntries(dailySalesColumnFields.map((field) => [
  field.key,
  field.key === "image"
    ? 72
    : field.key === "mskuProductId" || field.key === "skuProductName"
      ? 210
      : field.key === "actions"
        ? 96
        : field.key.includes("Log")
          ? 180
        : 112,
]));
const columnGroups = [{ title: "每日销售字段", fields: dailySalesColumnFields }];


interface DailySalesPageProps {
  page: NavigationPage;
  preferenceScope?: string;
}

function DailySalesPage({ page, preferenceScope = "anonymous" }: DailySalesPageProps) {
  const [messageApi, messageContextHolder] = message.useMessage();
  const dailySalesPageRootRef = useRef<HTMLDivElement | null>(null);
  const [filters, setFilters] = useState(createInitialFilters);
  const [serverTotal, setServerTotal] = useState(0);
  const [sourceRows, setSourceRows] = useState<DailySalesRow[]>([]);
  const [refundSummary, setRefundSummary] = useState<DailySalesRefundSummary | null>(null);
  const [salesSummary, setSalesSummary] = useState<DailySalesServerSummary | null>(null);
  const [previousSalesSummary, setPreviousSalesSummary] = useState<DailySalesServerSummary | null>(null);
  const [previousSalesSummaryRange, setPreviousSalesSummaryRange] = useState<string | null>(null);
  const [toolbarResetKey, setToolbarResetKey] = useState(0);
  const [statisticsVisible, setStatisticsVisible] = useState(true);
  const [chartsVisible, setChartsVisible] = useState(false);
  const [columnConfigOpen, setColumnConfigOpen] = useState(false);
  const [exportModalOpen, setExportModalOpen] = useState(false);
  const [columns, setColumns] = useState(() => loadColumns(preferenceScope, defaultColumnKeys));
  const appliedColumnKeys = columns.applied;
  const [columnWidths, setColumnWidths] = useState(defaultColumnWidths);
  const [currentPage, setCurrentPage] = useState(1);
  const [sort, setSort] = useState<SalesReportSort | null>(null);
  const sortCurrency = sort ? filters.currency : undefined;
  const [pageSize, setPageSize] = useState(REPORT_TABLE_DEFAULT_PAGE_SIZE);
  const [selectedRowKeys, setSelectedRowKeys] = useState<Key[]>([]);
  const [analysisSource, setAnalysisSource] = useState<ListingAnalysisSource | null>(null);
  const [logDialog, setLogDialog] = useState<{ row: DailySalesRow; kind: "system" | "manual" } | null>(null);
  const [isTableRequesting, setIsTableRequesting] = useState(false);

  // DAILY_SALES_OPERATION_LOG_REFRESH_20261021
  // The workspace caches inactive pages. Refresh the authorized
  // Daily Sales API when this page becomes active again.
  const [logRefreshVersion, setLogRefreshVersion] = useState(0);

  useEffect(() => {
    const panel = dailySalesPageRootRef.current?.closest(
      ".main-layout__page-panel"
    );

    if (!panel) return;

    let wasHidden = panel.hasAttribute("hidden");

    const observer = new MutationObserver(() => {
      const isHidden = panel.hasAttribute("hidden");

      if (wasHidden && !isHidden) {
        setLogRefreshVersion((value) => value + 1);
      }

      wasHidden = isHidden;
    });

    observer.observe(panel, {
      attributes: true,
      attributeFilter: ["hidden"],
    });

    return () => observer.disconnect();
  }, []);
  const [filterOptions, setFilterOptions] = useState<SalesFilterOptions>(emptySalesFilterOptions);
  const dateRangeStart = filters.dateRange?.[0];
  const dateRangeEnd = filters.dateRange?.[1];
  const previousDateRange = useMemo(
    () => previousComparableDateRange(dateRangeStart, dateRangeEnd),
    [dateRangeStart, dateRangeEnd],
  );


  // DAILY_SALES_RESET_FILTERS_ON_MOUNT
  useEffect(() => {
    let active = true;
    queueMicrotask(() => {
      if (active) setIsTableRequesting(true);
    });
    void fetchDailySalesRows({
      startDate: dateRangeStart,
      endDate: dateRangeEnd,
      page: currentPage,
      sort,
      sortCurrency,
      pageSize,
      platforms: filters.platforms,
      owners: filters.owners,
      stores: filters.stores,
      searchField: filters.searchField,
      keyword: filters.keyword,
      batchValues: filters.batchValues,
    })
      .then(({ rows, summary: nextSalesSummary, refundSummary: nextRefundSummary, meta }) => {
        if (!active) return;
        setSourceRows(Array.isArray(rows) ? rows : []);
        setServerTotal(meta.total);
        setSalesSummary(nextSalesSummary);
        setRefundSummary(nextRefundSummary);
      })
      .catch((error: unknown) => {
        if (!active) return;
        if (sort && error instanceof BackendRequestError && error.status === 403) {
          setSort(null);
          void messageApi.warning("当前账号没有该字段的排序权限");
          return;
        }
        setSourceRows([]);
        setServerTotal(0);
        setSalesSummary(null);
        setRefundSummary(null);
      })
      .finally(() => {
        if (active) setIsTableRequesting(false);
      });

    return () => {
      active = false;
      setIsTableRequesting(false);
    };
  }, [
    currentPage,
    sort,
    sortCurrency,
    messageApi,
    dateRangeStart,
    dateRangeEnd,
    filters.batchValues,
    filters.keyword,
    filters.owners,
    filters.platforms,
    filters.searchField,
    filters.stores,
    pageSize,
    logRefreshVersion,
  ]);

  useEffect(() => {
    let active = true;

    if (!previousDateRange) {
      queueMicrotask(() => {
        if (!active) return;
        setPreviousSalesSummary(null);
        setPreviousSalesSummaryRange(null);
      });
      return () => {
        active = false;
      };
    }

    const previousSalesSummaryRangeLabel = `${previousDateRange.startDate}~${previousDateRange.endDate}`;
    queueMicrotask(() => {
      if (!active) return;
      setPreviousSalesSummaryRange(previousSalesSummaryRangeLabel);
    });

    void fetchDailySalesRows({
      startDate: previousDateRange.startDate,
      endDate: previousDateRange.endDate,
      page: 1,
      pageSize: 1,
      includeTableTotals: false,
      summaryOnly: true,
      platforms: filters.platforms,
      owners: filters.owners,
      stores: filters.stores,
      searchField: filters.searchField,
      keyword: filters.keyword,
      batchValues: filters.batchValues,
    })
      .then(({ summary }) => {
        if (!active) return;
        setPreviousSalesSummary(summary);
      })
      .catch(() => {
        if (!active) return;
        setPreviousSalesSummary(null);
      });

    return () => {
      active = false;
    };
  }, [
    filters.batchValues,
    filters.keyword,
    filters.owners,
    filters.platforms,
    filters.searchField,
    filters.stores,
    previousDateRange,
  ]);

  useEffect(() => {
    let active = true;
    void fetchSalesFilterOptions({
      startDate: dateRangeStart,
      endDate: dateRangeEnd,
      platforms: filters.platforms,
      owners: filters.owners,
      stores: filters.stores,
      searchField: filters.searchField,
      keyword: filters.keyword,
    })
      .then((nextOptions) => {
        if (!active) return;
        setFilterOptions(nextOptions);
      })
      .catch(() => {
        if (!active) return;
        setFilterOptions(emptySalesFilterOptions);
      });

    return () => {
      active = false;
    };
  }, [
    dateRangeStart,
    dateRangeEnd,
    filters.keyword,
    filters.owners,
    filters.platforms,
    filters.searchField,
    filters.stores,
  ]);

  const safeSourceRows = useMemo(
    () => (Array.isArray(sourceRows) ? sourceRows : []),
    [sourceRows],
  );


  const platformOptions = useMemo(
    () => mergeSelectedFilterOptions(filters.platforms, filterOptions.platforms),
    [filterOptions.platforms, filters.platforms],
  );
  const ownerOptions = useMemo(
    () => mergeSelectedFilterOptions(filters.owners, filterOptions.owners),
    [filterOptions.owners, filters.owners],
  );
  const storeOptions = useMemo(
    () => mergeSelectedFilterOptions(filters.stores, filterOptions.stores),
    [filterOptions.stores, filters.stores],
  );

  const resetPageAndSelection = () => {
    setCurrentPage(1);
    setSelectedRowKeys([]);
  };

  const filteredRows = useMemo(
    () => safeSourceRows,
    [safeSourceRows],
  );

  const updateFilters = (nextFilters: DailySalesFilters) => {
    setFilters(nextFilters);
    resetPageAndSelection();
  };

  const resetFilters = () => {
    setSort(null);
    setFilters(createInitialFilters());
    setToolbarResetKey((current) => current + 1);
    resetPageAndSelection();
  };

  const copyText = async (text: string) => {
    try {
      if (!navigator.clipboard) throw new Error("Clipboard API unavailable");
      await navigator.clipboard.writeText(text);
      void messageApi.success("已复制");
    } catch {
      void messageApi.error("复制失败，请手动复制");
    }
  };

  const openDailySalesAnalysis = (row: DailySalesRow) => {
    setAnalysisSource({
      title: row.productName,
      sku: row.sku,
      msku: row.msku,
      productId: row.productId,
      date: row.date,
      platform: row.platform,
      status: row.costStatus,
      store: row.store,
      wfsAvailableInventory: row.wfsAvailableInventory ?? undefined,
    });
  };

  const headerActions = (
    <>
    </>
  );

  const toolbarActions = (
    <>
      <Button
        icon={statisticsVisible ? <EyeInvisibleOutlined aria-hidden="true" /> : <EyeOutlined aria-hidden="true" />}
        onClick={() => setStatisticsVisible((visible) => !visible)}
      >
        {statisticsVisible ? "隐藏统计" : "显示统计"}
      </Button>
      <Button
        icon={chartsVisible ? <EyeInvisibleOutlined aria-hidden="true" /> : <EyeOutlined aria-hidden="true" />}
        onClick={() => setChartsVisible((visible) => !visible)}
      >
        {chartsVisible ? "隐藏图表" : "显示图表"}
      </Button>
    </>
  );

  const toolbarIconActions = (
    <>
      <Tooltip title="列配置">
        <Button
          className="daily-sales__toolbar-icon-button"
          aria-label="列配置"
          icon={<SettingOutlined aria-hidden="true" />}
          onClick={() => setColumnConfigOpen(true)}
        />
      </Tooltip>
      <Tooltip title={EXPORT_PENDING}>
        <Button
          className="daily-sales__toolbar-icon-button"
          aria-label="下载"
          icon={<CloudDownloadOutlined aria-hidden="true" />}
          onClick={() => setExportModalOpen(true)}
        />
      </Tooltip>
    </>
  );

  return (
    <PageShell page={page} headerActions={headerActions}>
      {messageContextHolder}
      <div ref={dailySalesPageRootRef} className="daily-sales">
        <section className="daily-sales__page-header" aria-label="每日销售页面说明">
          <div>
            <Typography.Title level={3}>每日销售</Typography.Title>
            <Typography.Paragraph type="secondary">
              按日期查看 SKU / MSKU 销售、成本、利润、广告费、库存与运营日志数据。
            </Typography.Paragraph>
          </div>
        </section>
          <Card size="small" className="daily-sales__toolbar-card">
          <DailySalesToolbar
            key={toolbarResetKey}
            filters={filters}
            platformOptions={platformOptions}
            owners={ownerOptions}
            stores={storeOptions}
            actions={toolbarActions}
            trailingActions={toolbarIconActions}
            onChange={updateFilters}
            onReset={resetFilters}
            onMessage={(content) => void messageApi.info(content)}
          />
        </Card>

        {statisticsVisible && (
          <DailySalesSummaryCards
            rows={filteredRows}
            currency={filters.currency}
            refundSummary={refundSummary}
            serverSummary={salesSummary}
            previousServerSummary={previousSalesSummary}
            previousSummaryRange={previousSalesSummaryRange}
          />
        )}
        {chartsVisible && <DailySalesCharts rows={filteredRows} currency={filters.currency} />}


            <DailySalesTable
          tableTotals={salesSummary?.tableTotals}
          rows={filteredRows}
          total={serverTotal || filteredRows.length}
          loading={isTableRequesting}
          currency={filters.currency}
          appliedColumnKeys={appliedColumnKeys}
          columnWidths={columnWidths}
          currentPage={currentPage}
          pageSize={pageSize}
          selectedRowKeys={selectedRowKeys}
          onColumnWidthChange={(key, width) => setColumnWidths((current) => ({
            ...current,
            [key]: width,
          }))}
          onCurrentPageChange={setCurrentPage}
          sort={sort}
          onSortChange={(nextSort) => {
            setSort(nextSort);
            resetPageAndSelection();
          }}
          onPageSizeChange={(nextPageSize) => {
            setPageSize(normalizeReportTablePageSize(nextPageSize));
            resetPageAndSelection();
          }}
          onSelectionChange={setSelectedRowKeys}
          onBulkExport={() => setExportModalOpen(true)}
          onCopy={(text) => void copyText(text)}
          onOpenDetail={openDailySalesAnalysis}
          onOpenLog={(row, kind) => setLogDialog({ row, kind })}
          />

      </div>

      <RuntimeColumnConfigDrawer
        open={columnConfigOpen}
        groups={columnGroups}
        fixedKeys={fixedDailySalesColumnKeys}
        defaultKeys={defaultColumnKeys}
        appliedKeys={appliedColumnKeys}
        onApply={(applied) => {
          const next = { ...columns, applied };
          setColumns(next);
          if (!saveColumns(preferenceScope, next)) void messageApi.error("已应用，但浏览器无法保存，刷新后可能丢失");
        }}
        onClose={() => setColumnConfigOpen(false)}
        renderTemplateTools={(keys, select) => (
          <DailySalesTemplates keys={keys} select={select} templates={columns.templates}
            onChange={(templates) => {
              const next = { ...columns, templates };
              if (!saveColumns(preferenceScope, next)) {
                void messageApi.error("浏览器无法保存模板，请检查存储设置或可用空间");
                return false;
              }
              setColumns(next);
              return true;
            }}
          />
        )}
      />
      <DailySalesExportModal
        sort={sort}
        open={exportModalOpen}
        filters={filters}
        onClose={() => setExportModalOpen(false)}
      />
      <Modal title={logDialog?.kind === "system" ? "系统运营日志" : "运营日志"} open={logDialog !== null} onCancel={() => setLogDialog(null)} footer={null}>
        <Typography.Paragraph type="secondary">{logDialog?.row.date} · {logDialog?.row.store} · {logDialog?.row.productId} · {logDialog?.row.msku}</Typography.Paragraph>
        <Typography.Paragraph style={{ whiteSpace: "pre-wrap", color: logDialog?.kind === "system" && logDialog.row.systemLogHighlight ? "#cf1322" : undefined }}>
          {(logDialog?.kind === "system" ? logDialog.row.systemOperationLog : logDialog?.row.operationLog) || "暂无记录"}
        </Typography.Paragraph>
      </Modal>
      <ListingAnalysisModal
        open={analysisSource !== null}
        source={analysisSource ?? undefined}
        onClose={() => setAnalysisSource(null)}
      />
    </PageShell>
  );
}

export default DailySalesPage;
