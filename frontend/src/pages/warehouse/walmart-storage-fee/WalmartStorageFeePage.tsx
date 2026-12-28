import { loadStores } from "@/api/walmartViews";
import { Alert, Button, Tooltip } from "antd";
import { DownloadOutlined, ReloadOutlined } from "@ant-design/icons";
import type { ProColumns } from "@ant-design/pro-components";
import { useQuery } from "@tanstack/react-query";
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import { useMemo, useState } from "react";
import * as XLSX from "xlsx";
import PageShell from "@/components/page/PageShell";
import CommittedSearch from "@/components/report-table/CommittedSearch";
import ManagementStatCards, {
  type ManagementStatCardItem,
} from "@/components/report-table/ManagementStatCards";
import ResetButton from "@/components/report-table/ResetButton";
import { REPORT_TABLE_DEFAULT_PAGE_SIZE } from "@/components/report-table/pagination";
import ReportFacetSelect from "@/shared/report-filters";
import FinanceBoardFrame from "@/pages/finance/FinanceBoardFrame";
import BoardTable from "@/pages/finance/payout-recon/BoardTable";
import HelpButton from "@/pages/finance/payout-recon/HelpButton";
import type { NavigationPage } from "@/config/navigation";
import {
  STORAGE_FIELDS,
  compareValue,
  decimalUnits,
  money,
  sumAmount,
  type StorageRow,
  type StorageSnapshot,
} from "./storageModel";

type StatKey =
  "all" | "original_amount" | "discount_savings" | "final_storage_fee";
type SortKey = keyof StorageRow;
const searchOptions = [
  { value: "all", label: "全部" },
  { value: "sku", label: "Walmart SKU" },
  { value: "item_id", label: "Item ID" },
  { value: "gtin", label: "GTIN" },
  { value: "item_name", label: "商品名称" },
];
const icon = (path: string) => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d={path} />
  </svg>
);
const countIcon = icon("M4 4h16v16H4z M4 10h16 M10 4v16");
const cashIcon = icon("M12 3v18 M16 7c-7-5-11 4-4 5s3 10-4 5");
const HELP = [
  {
    title: "数据来源",
    body: "按店读取财务已入库的最近三个仓储费结算期。金额为官方报表原值，扣费以正数展示。历史报表缺失的规格、费率和折扣显示为横线。",
  },
  {
    title: "筛选和导出",
    body: "默认选择最新账期。清空账期可查看已加载的全部期间。导出包含当前筛选的全部商品，保留单位和商品编号。刷新只重读数据库。",
  },
];
async function loadSnapshot(signal: AbortSignal) {
  const { stores, loaded, failed } = await loadStores(
    "storage-fees",
    signal,
    async (path, store) => {
      const { data } = await backendRequest<StorageSnapshot>(path, {
        signal,
        cache: "no-store",
      });
      if (data.stores.length !== 1 || data.stores[0] !== store)
        throw Error("仓储费店铺不匹配");
      return data;
    },
  );
  const parts = [...loaded.values()];
  const data: StorageSnapshot & { failed: string[] } = {
    stores,
    failed,
    source: "finance_storage_periods",
    rows: parts.flatMap((x) => x.rows),
    reports: parts.flatMap((x) => x.reports),
    rejected: parts.flatMap((x) => x.rejected),
  };
  if (
    data.source !== "finance_storage_periods" ||
    !Array.isArray(data.rows) ||
    !Array.isArray(data.reports) ||
    !Array.isArray(data.rejected) ||
    !Array.isArray(data.stores)
  )
    throw new Error("仓储费数据格式异常");
  for (const row of data.rows) {
    if (
      !row.row_id ||
      !row.month ||
      !row.store ||
      STORAGE_FIELDS.some((f) => typeof row[f.key] !== "string")
    )
      throw new Error("官方字段缺失");
    for (const field of STORAGE_FIELDS)
      if (field.kind !== "text" && row[field.key] !== "")
        decimalUnits(row[field.key]);
  }
  return data;
}
function exportRows(rows: StorageRow[]) {
  const fields = [...STORAGE_FIELDS];
  const sheet = XLSX.utils.aoa_to_sheet([
    ["店铺", "账期", "统计开始日", "统计结束日", ...fields.map((f) => f.title)],
    ...rows.map((row) => [
      row.store,
      row.month,
      row.period_start,
      row.period_end,
      ...fields.map((f) => row[f.key]),
    ]),
  ]);
  // Keep GTIN and exact decimals as strings; never convert them to floating point.
  sheet["!cols"] = [
    { wch: 12 },
    { wch: 12 },
    { wch: 14 },
    { wch: 14 },
    ...fields.map((f) => ({ wch: Math.max(14, Math.round(f.width / 8)) })),
  ];
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, sheet, "Walmart仓储费");
  XLSX.writeFile(book, "Walmart仓储费.xlsx");
}
function WalmartStorageFeePage({ page }: { page: NavigationPage }) {
  const query = useQuery({
    queryKey: ["walmart-storage-fee", "gateway"],
    queryFn: ({ signal }) => loadSnapshot(signal),
    retry: false,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    gcTime: 0,
  });
  const [stores, setStores] = useState<string[]>([]);
  // undefined = latest imported period; [] = explicitly all available months.
  const [pickedMonths, setMonths] = useState<string[] | undefined>(undefined);
  const [search, setSearch] = useState({ searchField: "all", keyword: "" });
  const [current, setCurrent] = useState(1);
  const [size, setSize] = useState(REPORT_TABLE_DEFAULT_PAGE_SIZE);
  const [sort, setSort] = useState<{
    key: SortKey;
    order: "ascend" | "descend";
  } | null>(null);
  const months = useMemo(
    () =>
      [...new Set((query.data?.reports ?? []).map((r) => r.month))]
        .sort()
        .reverse(),
    [query.data],
  );
  const effectiveMonths = useMemo(
    () => pickedMonths ?? months.slice(0, 1),
    [pickedMonths, months],
  );
  const rows = useMemo(() => {
    const needle = search.keyword.trim().toLocaleLowerCase();
    return (query.data?.rows ?? []).filter((row) => {
      if (stores.length && !stores.includes(row.store)) return false;
      if (effectiveMonths.length && !effectiveMonths.includes(row.month))
        return false;
      const keys = ["gtin", "sku", "item_id", "item_name"] as const;
      return (
        !needle ||
        keys.some(
          (key) =>
            (search.searchField === "all" || search.searchField === key) &&
            row[key].toLocaleLowerCase().includes(needle),
        )
      );
    });
  }, [query.data, stores, effectiveMonths, search]);
  const sorted = useMemo(() => {
    const result = [...rows];
    if (sort) {
      const numeric = STORAGE_FIELDS.some(
        (f) => f.key === sort.key && f.kind !== "text",
      );
      result.sort(
        (a, b) =>
          compareValue(a[sort.key], b[sort.key], numeric) *
            (sort.order === "ascend" ? 1 : -1) ||
          a.row_id.localeCompare(b.row_id),
      );
    } else
      result.sort(
        (a, b) =>
          b.month.localeCompare(a.month) ||
          a.store.localeCompare(b.store) ||
          a.sku.localeCompare(b.sku) ||
          a.row_id.localeCompare(b.row_id),
      );
    return result;
  }, [rows, sort]);
  const safePage = Math.min(
    current,
    Math.max(1, Math.ceil(sorted.length / size)),
  );
  const pageRows = sorted.slice((safePage - 1) * size, safePage * size);
  const totals = useMemo(
    () => ({
      original_amount: money(sumAmount(rows, "original_amount")),
      discount_savings: money(sumAmount(rows, "discount_savings")),
      final_storage_fee: money(sumAmount(rows, "final_storage_fee")),
    }),
    [rows],
  );
  const valueReady = Boolean(query.data) && !query.isError;
  const hasCoverage =
    valueReady &&
    Boolean(
      query.data?.reports.some(
        (r) =>
          (!stores.length || stores.includes(r.store)) &&
          (!effectiveMonths.length || effectiveMonths.includes(r.month)),
      ),
    );
  const cards: ManagementStatCardItem<StatKey>[] = [
    {
      key: "all",
      title: "仓储商品明细",
      value: hasCoverage ? rows.length : "—",
      subtitle: "条 · 当前筛选范围",
      tone: "normal",
      icon: countIcon,
    },
    ...(
      [
        ["original_amount", "优惠前仓储费"],
        ["discount_savings", "优惠金额"],
        ["final_storage_fee", "实际仓储费"],
      ] as const
    ).map(([key, title]) => ({
      key,
      title,
      value:
        hasCoverage && rows.length > 0 && rows.every((r) => r[key] !== "")
          ? totals[key]
          : "—",
      subtitle: "USD · 汇总后舍入",
      tone: "normal" as const,
      icon: cashIcon,
    })),
  ];
  const cols: ProColumns<StorageRow>[] = [
    {
      key: "store",
      title: "店铺",
      width: 100,
      fixed: "left",
      sorter: true,
      sortOrder: sort?.key === "store" ? sort.order : null,
      render: (_, r) => r.store,
    },
    {
      key: "month",
      title: "账期",
      width: 225,
      sorter: true,
      sortOrder: sort?.key === "month" ? sort.order : null,
      render: (_, r) => (
        <Tooltip title={`${r.period_start} ~ ${r.period_end}`}>
          {r.month}
        </Tooltip>
      ),
    },
    ...STORAGE_FIELDS.map((f): ProColumns<StorageRow> => ({
      key: f.key,
      title: f.title,
      width: f.width,
      align: f.kind === "text" ? "left" : "right",
      sorter: true,
      sortOrder: sort?.key === f.key ? sort.order : null,
      ellipsis: f.kind === "text",
      render: (_, r) => {
        const raw = r[f.key];
        if (raw === "") return "—";
        if (f.kind === "text") return raw;
        const shown =
          f.kind === "money"
            ? money(decimalUnits(raw))
            : raw.length > 14
              ? `${raw.slice(0, 14)}…`
              : raw;
        return (
          <Tooltip title={`${f.source}: ${raw}`}>
            <span className="report-table-metric">{shown}</span>
          </Tooltip>
        );
      },
    })),
  ];
  const active: StatKey =
    sort?.order === "descend" &&
    (
      ["original_amount", "discount_savings", "final_storage_fee"] as string[]
    ).includes(sort.key)
      ? (sort.key as StatKey)
      : "all";
  const coverage = query.data?.reports ?? [];
  const missing = (query.data?.stores ?? []).filter(
    (store) =>
      (!stores.length || stores.includes(store)) &&
      (effectiveMonths.length ? effectiveMonths : months).some(
        (month) =>
          !coverage.some((r) => r.store === store && r.month === month),
      ),
  );
  const reset = () => {
    setStores([]);
    setMonths(undefined);
    setSearch({ searchField: "all", keyword: "" });
    setSort(null);
    setCurrent(1);
    setSize(REPORT_TABLE_DEFAULT_PAGE_SIZE);
  };
  const toolbar = (
    <>
      <ReportFacetSelect
        mode="multiple"
        ariaLabel="店铺"
        placeholder="店铺"
        unit="家"
        value={stores}
        options={(query.data?.stores ?? []).map((value) => ({
          value,
          label: value,
        }))}
        onChange={(v) => {
          setStores((v as string[] | undefined) ?? []);
          setCurrent(1);
        }}
      />
      <ReportFacetSelect
        mode="multiple"
        ariaLabel="账期"
        placeholder="账期"
        unit="期"
        value={effectiveMonths}
        options={months.map((value) => ({ value, label: value }))}
        onChange={(v) => {
          setMonths((v as string[] | undefined) ?? []);
          setCurrent(1);
        }}
      />
      <CommittedSearch
        typeAriaLabel="搜索类型"
        typeOptions={searchOptions}
        typeValue={search.searchField}
        inputAriaLabel="搜索商品"
        inputPlaceholder="输入SKU / Item ID / GTIN"
        inputValue={search.keyword}
        onCommit={(v) => {
          setSearch(v);
          setCurrent(1);
        }}
      />
      <ResetButton onClick={reset} />
      <Button
        icon={<ReloadOutlined />}
        loading={query.isFetching}
        onClick={() => void query.refetch()}
      >
        刷新
      </Button>
      <Button
        icon={<DownloadOutlined />}
        disabled={!sorted.length || query.isError}
        onClick={() => exportRows(sorted)}
      >
        导出
      </Button>
    </>
  );
  return (
    <PageShell
      page={page}
      headerActions={<HelpButton title="Walmart仓储费" sections={HELP} />}
    >
      <FinanceBoardFrame
        title="Walmart仓储费"
        preview={false}
        subtitle={`财务已入库 · 结算账期 · ${coverage.length} 份报表 · 20个官方字段`}
        loading={query.isPending}
        toolbar={toolbar}
        summary={
          <>
            <ManagementStatCards<StatKey>
              ariaLabel="Walmart仓储费统计"
              cards={cards}
              activeKey={active}
              onCardClick={(key) => {
                setSort(
                  key === "all" || key === active
                    ? null
                    : { key, order: "descend" },
                );
                setCurrent(1);
              }}
            />
            {valueReady && !coverage.length && (
              <Alert
                type="warning"
                showIcon
                message="所选店铺尚无已入库的仓储费报表。"
              />
            )}
            {Boolean(query.data?.failed.length) && (
              <Alert
                type="warning"
                showIcon
                message={
                  "无可核验报表或读取失败：" + query.data?.failed.join("、")
                }
              />
            )}
            {missing.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`所选账期没有入库报表的店铺：${missing.join("、")}。统计只包含已入库数据，不代表全部店铺。`}
              />
            )}
            {Boolean(query.data?.rejected.length) && (
              <Alert
                type="warning"
                showIcon
                message="部分报表未通过校验，已隔离，不参与统计。"
              />
            )}
          </>
        }
      >
        {query.isError ? (
          <Alert
            type="error"
            showIcon
            message="仓储费数据读取失败"
            description={
              query.error instanceof BackendRequestError
                ? "请检查店铺权限和财务入库状态。"
                : query.error.message
            }
          />
        ) : (
          <BoardTable<StorageRow>
            label="Walmart仓储费明细"
            rowKey="row_id"
            rows={pageRows}
            columns={cols}
            resizeKey="warehouse-walmart-storage-fee"
            emptyTitle="暂无仓储费明细"
            emptyText="当前筛选没有已核验的官方月度数据。"
            serverPage={{
              current: safePage,
              pageSize: size,
              total: sorted.length,
              onChange: (p, s) => {
                setCurrent(s === size ? p : 1);
                setSize(s);
              },
            }}
            onSort={(key, order) => {
              if (
                key === "store" ||
                key === "month" ||
                STORAGE_FIELDS.some((f) => f.key === key)
              ) {
                setSort(order ? { key: key as SortKey, order } : null);
                setCurrent(1);
              }
            }}
            totals={{
              store: "合计",
              original_amount: hasCoverage ? totals.original_amount : "—",
              discount_savings: hasCoverage ? totals.discount_savings : "—",
              final_storage_fee: hasCoverage ? totals.final_storage_fee : "—",
            }}
          />
        )}
      </FinanceBoardFrame>
    </PageShell>
  );
}
export default WalmartStorageFeePage;
