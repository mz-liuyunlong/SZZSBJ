import type { ListingSort } from "@/pages/products/listingManagementSort";
// LISTING_LAYOUT_20261104_V2: 35 visible columns; 5 auxiliary fields hidden from front table.
/** Listing-management page backed by DATA-PAGES MART API. */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type Key } from "react";
import { Button, Card, Form, Input, Modal, Select, message } from "antd";

import { CrossSellModal, CrossSellRecords } from "./components/ListingCrossSell";
import PageShell from "@/components/page/PageShell";
import { getClearanceLifecycleOverrides } from "./clearance/clearanceApi";
import RequestLoadingOverlay from "@/components/page/RequestLoadingOverlay";
import CustomTagManagerModal, { type CustomProductTag } from "@/components/product-tags/CustomTagManagerModal";
import ProductTagAssignmentModal from "@/components/product-tags/ProductTagAssignmentModal";
import RuntimeColumnConfigDrawer, {
  type RuntimeColumnGroup,
} from "@/components/report-table/RuntimeColumnConfigDrawer";
import {
  REPORT_TABLE_DEFAULT_PAGE_SIZE,
  normalizeReportTablePageSize,
} from "@/components/report-table/pagination";
import { useElementScrollRestoration } from "@/shared/page-state/useElementScrollRestoration";
import { usePageStateCache } from "@/shared/page-state/pageStateCache";
import ListingAnalysisModal, { type ListingAnalysisSource } from "@/shared/listing-analysis";
import type { NavigationPage } from "@/config/navigation";

import ListExportModal, {
  type ListExportColumnGroup,
} from "@/pages/products/components/ListExportModal";
import ListingManagementSummaryCards, {
  type ListingManagementSummaryCardKey,
} from "@/pages/products/components/ListingManagementSummaryCards";
import ListingManagementTable from "@/pages/products/components/ListingManagementTable";
import ListingRuleConfigDrawer from "@/pages/products/components/ListingRuleConfigDrawer";
import ListingEvaluationMonitor from "@/pages/products/components/ListingEvaluationMonitor";
import { visibleListingExactFilters } from "@/pages/products/listingExactFacetLogic";
import ListingManagementToolbar, {
  type ListingManagementFilters,
} from "@/pages/products/components/ListingManagementToolbar";
import {
  archiveListingManagementRow,
  batchSetListingTags,
  createListingTag,
  deleteListingTag,
  exportListingManagementRows,
  fetchListingGptAnalysisLink,
  fetchListingManagementRows,
  fetchListingCurrentExplanations,
  applyListingEvaluationPreview,
  withPendingListingDiagnostics,
  withListingDiagnosticError,
  withLoadingListingDiagnostics,
  fetchListingManagementSummary,
  fetchListingTags,
  restoreListingManagementRow,
  saveListingGptAnalysisLink,
  setListingLifecycleBatch,
  updateListingTag,
  type ListingManagementSummary,
} from "@/pages/products/listingManagementApi";
import { BackendRequestError, backendDownloadErrorMessage } from "@/api/backendApi";
import {
  listingLifecycleOptions,
  fixedListingColumnKeys,
  listingColumnFields,
  type ListingManagementRow,
} from "@/pages/products/listingManagementData";

import { clearResourceCache } from "@/shared/preload/resourceCache";
import "@/pages/products/ListingManagementPage.css";

const TEMPLATE_PENDING = "列模板接口待接入";




const createInitialFilters = (): ListingManagementFilters => ({
  exactFilters: {},
  stores: [],
  owners: [],
  productTagValues: [],
  customTagValues: [],
  lifecycleValues: [],
  gradeValues: [],
  archiveStatuses: [],
  searchType: "sku",
  keyword: "",
});

const listingExportColumnGroups: ListExportColumnGroup[] = [
  {
    title: "基础信息",
    fields: [
      { key: "store", label: "店铺" },
      { key: "item_id", label: "商品ID" },
      { key: "sku", label: "SKU" },
      { key: "msku", label: "MSKU" },
      { key: "local_name", label: "品名" },
      { key: "title", label: "标题" },
      { key: "owner", label: "负责人" },
      { key: "developer", label: "开发人" },
      { key: "product_grade", label: "商品等级" },
      { key: "tags", label: "自定义标签" },
      { key: "product_tags", label: "产品标签" },
    ],
  },
  {
    title: "价格状态",
    fields: [
      { key: "strike_price", label: "划线价" },
      { key: "sale_price", label: "售价" },
      { key: "listing_status", label: "Listing状态" },
      { key: "lifecycle_status", label: "生命周期" },
      { key: "fulfillment_type", label: "发货方式" },
      { key: "buybox_status", label: "购物车状态" },
      { key: "walmart_seller", label: "Walmart卖家" },
      { key: "is_hijacked", label: "是否跟卖" },
    ],
  },
  {
    title: "库存销量",
    fields: [
      { key: "wfs_available_quantity", label: "WFS可售库存" },
      { key: "available_quantity", label: "可售库存" },
      { key: "inbound_quantity", label: "在途库存" },
      { key: "sales_7d", label: "近7天销量" },
      { key: "sales_14d", label: "近14天销量" },
      { key: "sales_30d", label: "近30天销量" },
      { key: "ad_spend_30d", label: "近30天广告费" },
    ],
  },
  {
    title: "监控补充",
    fields: [
      { key: "monitor_seller_offer_count", label: "卖家数量" },
      { key: "monitor_seller_names", label: "卖家列表" },
      { key: "monitor_has_strikethrough", label: "有无划线价" },
      { key: "monitor_strikethrough_source", label: "划线价来源" },
      { key: "monitor_image_count", label: "图片数量" },
      { key: "monitor_image_urls", label: "图片URL" },
      { key: "monitor_key_features", label: "五点描述" },
      { key: "monitor_review_fetch_status", label: "评论获取状态" },
    ],
  },
  {
    title: "评价标识",
    fields: [
      { key: "average_rating", label: "评分" },
      { key: "review_count", label: "评论数" },
      { key: "category", label: "类目" },
      { key: "brand", label: "品牌" },
      { key: "disabled_reason", label: "停用原因" },
      { key: "gtin", label: "GTIN" },
      { key: "upc", label: "UPC" },
      { key: "listed_at", label: "上架时间" },
      { key: "checked_at", label: "检查时间" },
      { key: "archive_status", label: "归档状态" },
      { key: "archive_reason", label: "归档原因" },
    ],
  },
];

const listingDefaultExportColumnKeys = listingExportColumnGroups.flatMap((group) =>
  group.fields.map((field) => field.key),
);

const emptySummary: ListingManagementSummary = {
  total: 0,
  online: 0,
  buyboxException: 0,
  ratingWarning: 0,
  resoldWarning: 0,
  strikePriceException: 0,
};


const DEFAULT_LISTING_SUMMARY_FILTER_KEY: ListingManagementSummaryCardKey = "total";



const defaultColumnKeys = listingColumnFields.map((field) => field.key);
const defaultColumnWidths: Record<string, number> = {
  image: 72,
  productIdName: 240,
  skuMsku: 190,
  msku: 130,
  productId: 150,
  storeOwner: 172,
  store: 120,
  owner: 110,
  sku: 130,
  productName: 190,
  title: 260,
  productType: 130,
  wooListingLinks: 100,
  listPrice: 110,
  salePrice: 110,
  productStatus: 120,
  lifecycle: 120,
  fulfillmentMethod: 120,
  gptAnalysis: 96,
  listedAt: 140,
  category: 120,
  wfsAvailableInventory: 140,
  inboundInventory: 130,
  sales90Days: 130,
  adSpend30Days: 140,
  listingStatus: 130,
  adEnabled: 106,
  buyBoxStatus: 130,
  walmartSeller: 140,
  resold: 120,
  checkedAt: 160,
  rating: 100,
  reviewCount: 110,
  brand: 130,
  sellerOfferCount: 120,
  sellerNames: 170,
  hasStrikethrough: 130,
  strikethroughSource: 150,
  imageCount: 110,
  imageUrls: 140,
  keyFeatures: 140,
  reviewFetchStatus: 130,
  tags: 130,
  productTags: 180,
  gtin: 160,
  productGrade: 120,
  archiveReason: 180,
  actions: 112,
};

const columnGroups: RuntimeColumnGroup[] = [
  { title: "Listing 管理字段", fields: [...listingColumnFields] },
];

interface ListingManagementPageProps {
  permissions?: readonly string[];
  page: NavigationPage;
}


interface ListingArchiveDialogState {
  mode: "single" | "batch";
  rows: ListingManagementRow[];
}

interface ListingRestoreDialogState {
  rows: ListingManagementRow[];
}

interface ListingGptAnalysisFormValues {
  keywordAnalysisUrl: string;
  adAnalysisUrl: string;
}

function ListingManagementPage({ page, permissions = [] }: ListingManagementPageProps) {
  const allowed = (action: string) => permissions.includes("*") ||
    permissions.includes(`action:products:listing-management:${action}`);
  const canExport = allowed("export");
  const canArchive = allowed("archive");
  const canRestore = allowed("restore");
  const [messageApi, messageContextHolder] = message.useMessage();
  const [gptAnalysisForm] = Form.useForm<ListingGptAnalysisFormValues>();
  const [selling, setSelling] = useState<ListingManagementRow[] | null>(null);
  const [matchRecords, setMatchRecords] = useState(false);
  const canMatch = allowed("cross-sell");
  const [managedTags, setManagedTags] = useState<CustomProductTag[]>([]);
  const [batchTagOpen, setBatchTagOpen] = useState(false);
  const [bulkLifecycleOpen, setBulkLifecycleOpen] = useState(false);
  const [bulkLifecycleStage, setBulkLifecycleStage] = useState<string | null>(null);
  const [bulkLifecycleReason, setBulkLifecycleReason] = useState("");
  const [lifecycleSaving, setLifecycleSaving] = useState(false);
  const [listingRefreshToken, setListingRefreshToken] = useState(0);
  // Ignore list and diagnostic responses created before a lifecycle write.
  const lifecycleMutationEpochRef = useRef(0);
  const diagnosticRequestsRef = useRef(new Map<string, AbortController>());
  const diagnosticPageEpochRef = useRef(0);
  const [tagManagerOpen, setTagManagerOpen] = useState(false);
  const [ruleConfigOpen, setRuleConfigOpen] = useState(false);
  const [evaluationMonitorOpen, setEvaluationMonitorOpen] = useState(false);
  const [isTagManagerLoading, setIsTagManagerLoading] = useState(false);
  const pageStateKey = "listing-management";
  const listingManagementPageRootRef = useRef<HTMLDivElement | null>(null);

  const [filters, setFilters] = usePageStateCache<ListingManagementFilters>(`${pageStateKey}:filters:exact-v1`, createInitialFilters);
  const [statisticsVisible, setStatisticsVisible] = usePageStateCache(`${pageStateKey}:statisticsVisible`, true);
  const [summaryFilterKey, setSummaryFilterKey] = usePageStateCache<ListingManagementSummaryCardKey>(
    `${pageStateKey}:summaryFilterKey:v3`,
    DEFAULT_LISTING_SUMMARY_FILTER_KEY,
  );
  const [columnConfigOpen, setColumnConfigOpen] = usePageStateCache(`${pageStateKey}:columnConfigOpen`, false);
  const [appliedColumnKeys, setAppliedColumnKeys] = usePageStateCache<string[]>(`${pageStateKey}:appliedColumnKeys:original-20261124`, defaultColumnKeys);
  const [adStatusColumnInitialized, setAdStatusColumnInitialized] = usePageStateCache(
    `${pageStateKey}:adStatusColumnInitialized:0100`, false,
  );
  const [productTagColumnInitialized, setProductTagColumnInitialized] = usePageStateCache(
    `${pageStateKey}:productTagsColumnInitialized:v1`, false,
  );
  const [wooListingColumnInitialized, setWooListingColumnInitialized] = usePageStateCache(
    `${pageStateKey}:wooListingColumnInitialized:v1`, false,
  );
  const [columnWidths, setColumnWidths] = usePageStateCache<Record<string, number>>(`${pageStateKey}:columnWidths:original-20261124`, defaultColumnWidths);
  const [currentPage, setCurrentPage] = usePageStateCache(`${pageStateKey}:currentPage`, 1);
  const [pageSize, setPageSize] = usePageStateCache(`${pageStateKey}:pageSize`, REPORT_TABLE_DEFAULT_PAGE_SIZE);
  const [selectedRowKeys, setSelectedRowKeys] = usePageStateCache<Key[]>(`${pageStateKey}:selectedRowKeys`, []);

  const [rows, setRows] = useState<ListingManagementRow[]>([]);
  const [archiveStateOverrides, setArchiveStateOverrides] = useState<Record<string, boolean>>({});
  const applyArchiveStateOverrides = useCallback(
    (currentRows: ListingManagementRow[]) =>
      currentRows.map((currentRow) =>
        Object.prototype.hasOwnProperty.call(archiveStateOverrides, currentRow.id)
          ? {
              ...currentRow,
              isArchived: Boolean(archiveStateOverrides[currentRow.id]),
            }
          : currentRow,
      ),
    [archiveStateOverrides],
  );

  // Keep stable row and record references across unrelated dialog/filter state updates.
  const displayedRows = useMemo(
    () => applyArchiveStateOverrides(rows),
    [rows, applyArchiveStateOverrides],
  );

  const [totalRows, setTotalRows] = useState(0);
  const [summary, setSummary] = useState<ListingManagementSummary>(emptySummary);
  const [analysisSource, setAnalysisSource] = useState<ListingAnalysisSource | null>(null);
  const [gptAnalysisRow, setGptAnalysisRow] = useState<ListingManagementRow | null>(null);
  const [isGptAnalysisLoading, setIsGptAnalysisLoading] = useState(false);
  const [isGptAnalysisSaving, setIsGptAnalysisSaving] = useState(false);
  const [isTableRequesting, setIsTableRequesting] = useState(false);
  const [listingSorts, setListingSorts] = useState<ListingSort[]>([]);
  const [facetPrefetchReady, setFacetPrefetchReady] = useState(false);
  const [isExporting, setIsExporting] = useState(false);
  const [exportModalOpen, setExportModalOpen] = useState(false);
  const [archiveDialog, setArchiveDialog] = useState<ListingArchiveDialogState | null>(null);
  const [archiveReason, setArchiveReason] = useState("");
  const [archiveSubmitting, setArchiveSubmitting] = useState(false);
  const [restoreDialog, setRestoreDialog] = useState<ListingRestoreDialogState | null>(null);
  const [restoreSubmitting, setRestoreSubmitting] = useState(false);

  const isLargeListingPage = pageSize > 50; // V24 temporary native-scroll A/B at 50 rows.
  const listingTableWrapRef = useRef<HTMLDivElement | null>(null);
  const [virtualScrollY, setVirtualScrollY] = useState(360);

  // AntD virtual Table requires a numeric scroll.y. Measure the existing flex area
  // instead of hard-coding 620px, which previously left a blank region under rows.
  useLayoutEffect(() => {
    if (!isLargeListingPage) return undefined;
    const element = listingTableWrapRef.current;
    if (!element) return undefined;

    const updateHeight = () => {
      const height = element.getBoundingClientRect().height;
      if (!Number.isFinite(height) || height <= 0) return;
      // Existing table header ~40px, pagination ~42px, borders/rounding ~2px.
      const next = Math.max(120, Math.floor(height - 84));
      setVirtualScrollY((current) => current === next ? current : next);
    };

    updateHeight();
    const observer = typeof ResizeObserver !== "undefined"
      ? new ResizeObserver(updateHeight)
      : null;
    observer?.observe(element);
    window.addEventListener("resize", updateHeight);

    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", updateHeight);
    };
  }, [isLargeListingPage]);

  // Save scroll only after the user stops scrolling (opt-in for this page).
  // When virtualized, the scroll element is the virtual list holder.
  useElementScrollRestoration(
    `${pageStateKey}:tableScroll`,
    listingManagementPageRootRef,
    isLargeListingPage ? ".ant-table-tbody-virtual-holder" : ".ant-table-body",
    160,
  );



  // Add the new field once for existing saved column layouts, without
  // forcing it back after the user subsequently hides it.
  useEffect(() => {
    if (productTagColumnInitialized) return;
    setAppliedColumnKeys((current) => {
      if (current.includes("productTags")) return current;
      const position = current.indexOf("tags");
      const next = [...current];
      next.splice(position >= 0 ? position + 1 : next.length, 0, "productTags");
      return next;
    });
    setProductTagColumnInitialized(true);
  }, [productTagColumnInitialized, setProductTagColumnInitialized, setAppliedColumnKeys]);

  useEffect(() => {
    if (adStatusColumnInitialized) return;
    setAppliedColumnKeys((current) => {
      if (current.includes("adEnabled")) return current;
      const position = current.indexOf("listingStatus");
      const next = [...current];
      next.splice(position >= 0 ? position + 1 : next.length, 0, "adEnabled");
      return next;
    });
    setAdStatusColumnInitialized(true);
  }, [adStatusColumnInitialized, setAdStatusColumnInitialized, setAppliedColumnKeys]);

  // Insert once into saved layouts; later hiding or reordering remains a user choice.
  useEffect(() => {
    if (wooListingColumnInitialized) return;
    setAppliedColumnKeys((current) => {
      if (current.includes("wooListingLinks")) return current;
      const price = current.indexOf("listPrice");
      const alternative = current.findIndex((key) => key === "hasStrikethrough" || key === "salePrice");
      const next = [...current];
      next.splice(price >= 0 ? price : alternative >= 0 ? alternative : next.length, 0, "wooListingLinks");
      return next;
    });
    setWooListingColumnInitialized(true);
  }, [wooListingColumnInitialized, setWooListingColumnInitialized, setAppliedColumnKeys]);

  const reloadListingTags = useCallback(async (options: { showError?: boolean } = {}) => {
    setIsTagManagerLoading(true);

    try {
      const tags = await fetchListingTags();
      setManagedTags(tags);
    } catch {
      setManagedTags([]);
      if (options.showError) {
        void messageApi.warning("标签加载失败，暂时不影响 Listing 页面");
      }
    } finally {
      setIsTagManagerLoading(false);
    }
  }, [messageApi]);

  const handleCreateListingTag = useCallback(
    (payload: Parameters<typeof createListingTag>[0]) => createListingTag(payload),
    [],
  );

  const handleUpdateListingTag = useCallback(
    (tagId: string, payload: Parameters<typeof updateListingTag>[1]) => updateListingTag(tagId, payload),
    [],
  );

  const handleDeleteListingTag = useCallback(
    (tagId: string) => deleteListingTag(tagId),
    [],
  );

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void reloadListingTags({ showError: false });
    }, 0);


  return () => window.clearTimeout(timer);
  }, [reloadListingTags]);

  useEffect(() => {
    if (!tagManagerOpen) return undefined;

    const timer = window.setTimeout(() => {
      void reloadListingTags({ showError: true });
    }, 0);

    return () => window.clearTimeout(timer);
  }, [reloadListingTags, tagManagerOpen]);

  const assignmentTags = useMemo(() => managedTags, [managedTags]);

  const normalizedFilters = useMemo(() => ({
    exactFilters: visibleListingExactFilters(filters.exactFilters),
    searchType: filters.searchType,
    keyword: filters.keyword,
    batchValues: filters.batchValues,
  }), [filters]);
  const facetQuery = useMemo(() => ({
    ...normalizedFilters,
    summaryFilter: summaryFilterKey || DEFAULT_LISTING_SUMMARY_FILTER_KEY,
  }), [normalizedFilters, summaryFilterKey]);


  useEffect(() => {
    let active = true;

    void fetchListingManagementSummary(normalizedFilters)
      .then((nextSummary) => {
        if (!active) return;
        setSummary(nextSummary);
      })
      .catch(() => {
        if (!active) return;
        setSummary(emptySummary);
      });

    return () => {
      active = false;
    };
  }, [normalizedFilters, listingRefreshToken]);

  useEffect(() => {
    let active = true;
    const requestEpoch = lifecycleMutationEpochRef.current;
    diagnosticPageEpochRef.current += 1;
    const diagnosticRequests = diagnosticRequestsRef.current;
    let paintFrame = 0;
    let nextPaintFrame = 0;
    let paintFallback = 0;
    const afterPaint = (work: () => void) => {
      let ran = false;
      const start = () => {
        if (ran) return;
        ran = true;
        window.cancelAnimationFrame(paintFrame);
        window.cancelAnimationFrame(nextPaintFrame);
        window.clearTimeout(paintFallback);
        if (active && requestEpoch === lifecycleMutationEpochRef.current) work();
      };
      paintFallback = window.setTimeout(start, 250);
      paintFrame = window.requestAnimationFrame(() => {
        nextPaintFrame = window.requestAnimationFrame(start);
      });
    };

    queueMicrotask(() => {
      if (active && requestEpoch === lifecycleMutationEpochRef.current) setIsTableRequesting(true);
    });

    void fetchListingManagementRows({
      ...normalizedFilters,
      summaryFilter: summaryFilterKey || DEFAULT_LISTING_SUMMARY_FILTER_KEY,
      sorts: listingSorts.length ? listingSorts : undefined,
      page: currentPage,
      pageSize,
    })
      .then(({ rows: nextRows, meta }) => {
        if (!active || requestEpoch !== lifecycleMutationEpochRef.current) return;
        setRows(nextRows.map(withPendingListingDiagnostics));
        setTotalRows(meta.total);
        setIsTableRequesting(false);
        // Publish the primary rows and release the overlay BEFORE optional work.
        afterPaint(() => {
          setFacetPrefetchReady(true);
          // Local clearance approval overlay; no writes to the real Listing MART.
          // Exact identity uses account+store ID+Item ID, never SKU.
          void getClearanceLifecycleOverrides().then(items => {
            if(!active || requestEpoch !== lifecycleMutationEpochRef.current) return;
            const approved=new Set(items.filter(item=>item.stage==="清货期")
              .map(item=>`${item.source_account_ref}::${item.store_id}::${item.item_id}`));
            setRows(current=>current.map(row=>approved.has(`${row.sourceAccountRef}::${row.storeId}::${row.productId}`)
              ? {...row,lifecycle:"清货期",lifecyclePreview:true,
                 lifecyclePreviewReason:"本地55433审批通过，15432真实数据仍只读"} : row));
          }).catch(()=>{});

        });
      })
      .catch(() => {
        if (!active || requestEpoch !== lifecycleMutationEpochRef.current) return;
        setRows([]);
        setTotalRows(0);
        setFacetPrefetchReady(true);
      })
      .finally(() => {
        if (active && requestEpoch === lifecycleMutationEpochRef.current) setIsTableRequesting(false);
      });

    return () => {
      active = false;
      diagnosticPageEpochRef.current += 1;
      for (const controller of diagnosticRequests.values()) controller.abort();
      diagnosticRequests.clear();
      window.cancelAnimationFrame(paintFrame);
      window.cancelAnimationFrame(nextPaintFrame);
      window.clearTimeout(paintFallback);
    };
  }, [currentPage, listingRefreshToken, normalizedFilters, pageSize, summaryFilterKey, listingSorts]);

  // Explanation popovers query just the opened Listing. One in-flight request
  // per identity; stale results from an older page or lifecycle mutation are ignored.
  const loadListingExplanation = useCallback((row: ListingManagementRow) => {
    const requests = diagnosticRequestsRef.current;
    if (requests.has(row.id)) return;
    const controller = new AbortController();
    requests.set(row.id, controller);
    const pageEpoch = diagnosticPageEpochRef.current;
    const mutationEpoch = lifecycleMutationEpochRef.current;
    const current = () => diagnosticPageEpochRef.current === pageEpoch
      && lifecycleMutationEpochRef.current === mutationEpoch
      && requests.get(row.id) === controller;
    const update = (apply: (item: ListingManagementRow) => ListingManagementRow) => {
      if (!current()) return;
      setRows((items) => items.map((item) => item.id === row.id ? apply(item) : item));
    };
    update(withLoadingListingDiagnostics);
    let timedOut = false;
    const timer = window.setTimeout(() => {
      timedOut = true;
      // Release this row immediately, even if a transport ignores cancellation.
      update((item) => withListingDiagnosticError(item, "REQUEST_TIMEOUT"));
      if (requests.get(row.id) === controller) requests.delete(row.id);
      controller.abort();
    }, 25000);
    void fetchListingCurrentExplanations([row.id], controller.signal)
      .then(({ items, failures }) => {
        if (timedOut) return;
        const preview = items.find((item) => item.listing_id === row.id);
        update((item) => preview ? applyListingEvaluationPreview(item, preview)
          : withListingDiagnosticError(item, failures[row.id] ?? "LISTING_DIAGNOSTIC_READ_FAILED"));
      })
      .catch((error: unknown) => {
        if (timedOut || controller.signal.aborted) return;
        const code = error instanceof BackendRequestError
          ? (error.code ?? "LISTING_DIAGNOSTIC_READ_FAILED")
          : "LISTING_DIAGNOSTIC_READ_FAILED";
        update((item) => withListingDiagnosticError(item, code));
      })
      .finally(() => {
        window.clearTimeout(timer);
        if (requests.get(row.id) === controller) requests.delete(row.id);
      });
  }, []);

  const resetPageAndSelection = () => {
    setCurrentPage(1);
    setSelectedRowKeys([]);
  };

  const handleListingSortChange = (next: ListingSort[]) => {
    setListingSorts(next);
    resetPageAndSelection();
  };

  const updateFilters = (nextFilters: ListingManagementFilters) => {
    setFilters(nextFilters);
    // Scope filters combine with the currently selected abnormality card.
    setListingRefreshToken((current) => current + 1);
    resetPageAndSelection();
  };

  const handleSummaryCardClick = (key: ListingManagementSummaryCardKey) => {
    setSummaryFilterKey(key);
    resetPageAndSelection();
  };

  const resetFilters = () => {
    setListingSorts(current => current.length ? [] : current);
    setFilters(createInitialFilters());
    setSummaryFilterKey(DEFAULT_LISTING_SUMMARY_FILTER_KEY);
    resetPageAndSelection();
  };

  const runArchiveListing = useCallback(async (row: ListingManagementRow, reason: string) => {
    try {
      const archiveResult = (await archiveListingManagementRow(row.id, reason)) as unknown as
        | {
            isArchived?: boolean;
            is_archived?: boolean;
            archiveReason?: string | null;
            archive_reason?: string | null;
            data?: {
              isArchived?: boolean;
              is_archived?: boolean;
              archiveReason?: string | null;
              archive_reason?: string | null;
            };
          }
        | undefined;

      const nextIsArchived =
        archiveResult?.data?.isArchived ??
        archiveResult?.data?.is_archived ??
        archiveResult?.isArchived ??
        archiveResult?.is_archived ??
        true;
      const nextArchiveReason =
        archiveResult?.data?.archiveReason ??
        archiveResult?.data?.archive_reason ??
        archiveResult?.archiveReason ??
        archiveResult?.archive_reason ??
        reason;

      setArchiveStateOverrides?.((current) => ({ ...current, [row.id]: Boolean(nextIsArchived) }));
      setRows((currentRows) =>
        currentRows.map((item) =>
          item.id === row.id
            ? {
                ...item,
                isArchived: Boolean(nextIsArchived),
                archiveReason: nextArchiveReason,
                ...(nextIsArchived ? { lifecycle: "已归档", productGrade: "未分级",
                  lifecycleDiagnostic: undefined, gradeDiagnostic: undefined, gradePreviewCandidate: false } : {}),
              }
            : item,
        ),
      );
      clearResourceCache("listing-management:");
      setListingRefreshToken((current) => current + 1);
      void messageApi.success("已归档");
    } catch {
      void messageApi.error("归档失败，请稍后重试");
    }
  }, [messageApi]);

  const handleArchiveListing = useCallback((row: ListingManagementRow) => {
    setArchiveReason("");
    setArchiveDialog({ mode: "single", rows: [row] });
  }, []);

  const handleArchiveDialogCancel = useCallback(() => {
    if (archiveSubmitting) return;
    setArchiveDialog(null);
    setArchiveReason("");
  }, [archiveSubmitting]);

  const handleArchiveDialogOk = useCallback(async () => {
    const reason = archiveReason.trim();

    if (reason.length < 2) {
      void messageApi.warning("归档原因至少需要 2 个字");
      return;
    }

    const targetRows = archiveDialog?.rows ?? [];
    if (targetRows.length === 0) {
      setArchiveDialog(null);
      setArchiveReason("");
      return;
    }

    setArchiveSubmitting(true);

    try {
      if (archiveDialog?.mode === "single") {
        await runArchiveListing(targetRows[0], reason);
      } else {
        const results = await Promise.allSettled(
          targetRows.map((row) => archiveListingManagementRow(row.id, reason)),
        );
        const succeededIds = new Set(
          targetRows
            .filter((_, index) => results[index]?.status === "fulfilled")
            .map((row) => row.id),
        );

        setRows((currentRows) =>
          currentRows.map((row) =>
            succeededIds.has(row.id)
              ? {
                  ...row,
                  isArchived: true,
                  archiveReason: reason,
                  lifecycle: "已归档",
                  productGrade: "未分级",
                  lifecycleDiagnostic: undefined,
                  gradeDiagnostic: undefined,
                  gradePreviewCandidate: false,
                }
              : row,
          ),
        );

        setSelectedRowKeys([]);
        clearResourceCache("listing-management:");
        setListingRefreshToken((current) => current + 1);

        const failed = results.length - succeededIds.size;
        if (failed > 0) {
          void messageApi.warning(`批量归档完成：成功 ${succeededIds.size} 个，失败 ${failed} 个`);
        } else {
          void messageApi.success(`已归档 ${succeededIds.size} 个 Listing`);
        }
      }

      setArchiveDialog(null);
      setArchiveReason("");
    } catch {
      void messageApi.error("归档失败，请稍后重试");
    } finally {
      setArchiveSubmitting(false);
    }
  }, [
    archiveDialog,
    archiveReason,
    messageApi,
    runArchiveListing,
    setSelectedRowKeys,
  ]);

  const handleRestoreListing = useCallback(async (row: ListingManagementRow) => {
    try {
      const restoreResult = (await restoreListingManagementRow(row.id)) as unknown as
        | {
            isArchived?: boolean;
            is_archived?: boolean;
            data?: { isArchived?: boolean; is_archived?: boolean };
          }
        | undefined;
      const nextIsArchived =
        restoreResult?.data?.isArchived ??
        restoreResult?.data?.is_archived ??
        restoreResult?.isArchived ??
        restoreResult?.is_archived ??
        false;
      setArchiveStateOverrides((current) => ({ ...current, [row.id]: nextIsArchived }));
      setRows((current) => current.map((item) => (
        item.id === row.id ? { ...item, isArchived: nextIsArchived } : item
      )));
      clearResourceCache("listing-management:");
      setListingRefreshToken((current) => current + 1);
      void messageApi.success("已恢复");
    } catch {
      void messageApi.error("恢复失败，请稍后重试");
    }
  }, [messageApi]);

  const handleExportListingRows = useCallback(async (columnKeys?: string[]) => {
    if (isExporting) return;

    setIsExporting(true);
    const closeLoading = messageApi.loading("正在导出 Listing 数据，请稍候", 0);

    try {
      await exportListingManagementRows(
        {
          ...normalizedFilters,
          summaryFilter: summaryFilterKey || DEFAULT_LISTING_SUMMARY_FILTER_KEY,
          sorts: listingSorts.length ? listingSorts : undefined,
        },
        columnKeys,
      );
      closeLoading();
      setExportModalOpen(false);
      void messageApi.success("Listing 导出已开始下载");
    } catch (reason: unknown) {
      closeLoading();
      void messageApi.error(backendDownloadErrorMessage(reason));
    } finally {
      setIsExporting(false);
    }
  }, [isExporting, messageApi, normalizedFilters, summaryFilterKey, listingSorts]);

  const openExportModal = useCallback(() => {
    if (isExporting) return;
    setExportModalOpen(true);
  }, [isExporting]);

  const closeExportModal = useCallback(() => {
    if (isExporting) return;
    setExportModalOpen(false);
  }, [isExporting]);

  const openListingAnalysis = (row: ListingManagementRow) => {
    setAnalysisSource({
      title: row.title || row.productName,
      sku: row.sku,
      msku: row.msku,
      productId: row.productId,
      date: row.listedAt || row.checkedAt,
      platform: "Walmart US",
      status: row.listingStatus || row.productStatus,
      store: row.store,
      listPrice: row.listPrice ?? undefined,
      salePrice: row.salePrice ?? undefined,
      rating: row.rating ?? undefined,
      reviewCount: row.reviewCount ?? undefined,
      wfsAvailableInventory: row.wfsAvailableInventory,
    });
  };

  const openGptAnalysisModal = useCallback((row: ListingManagementRow) => {
    setGptAnalysisRow(row);
    gptAnalysisForm.setFieldsValue({
      keywordAnalysisUrl: "",
      adAnalysisUrl: "",
    });
    setIsGptAnalysisLoading(true);

    void fetchListingGptAnalysisLink(row.id)
      .then((data) => {
        gptAnalysisForm.setFieldsValue({
          keywordAnalysisUrl: data.keywordAnalysisUrl,
          adAnalysisUrl: data.adAnalysisUrl,
        });
      })
      .catch(() => {
        void messageApi.warning("GPT分析链接加载失败，可重新填写后保存");
      })
      .finally(() => setIsGptAnalysisLoading(false));
  }, [gptAnalysisForm, messageApi]);

  const closeGptAnalysisModal = useCallback(() => {
    setGptAnalysisRow(null);
    gptAnalysisForm.resetFields();
  }, [gptAnalysisForm]);

  const saveGptAnalysisLinks = useCallback(async () => {
    if (!gptAnalysisRow) return;

    try {
      const values = await gptAnalysisForm.validateFields();
      setIsGptAnalysisSaving(true);
      await saveListingGptAnalysisLink(gptAnalysisRow.id, {
        keywordAnalysisUrl: values.keywordAnalysisUrl ?? "",
        adAnalysisUrl: values.adAnalysisUrl ?? "",
      });
      void messageApi.success("GPT分析链接已保存");
      closeGptAnalysisModal();
    } catch (error) {
      if (typeof error === "object" && error !== null && "errorFields" in error) return;
      void messageApi.error("GPT分析链接保存失败，请稍后重试");
    } finally {
      setIsGptAnalysisSaving(false);
    }
  }, [closeGptAnalysisModal, gptAnalysisForm, gptAnalysisRow, messageApi]);


  const selectedListingRows = useMemo(() => {
    const selectedIds = new Set(selectedRowKeys.map(String));
    return rows.filter((row) => selectedIds.has(row.id));
  }, [rows, selectedRowKeys]);

  // Manual changes are persisted by the server before updating any visible row.
  // LIFECYCLE_INLINE_CONFIRM_20261105: the row changes only after a successful API response.
  const handleSetLifecycleSingle = useCallback(async (row: ListingManagementRow, stage: string): Promise<boolean> => {
    if (lifecycleSaving) return false;
    if (stage === row.lifecycle) return true;
    setLifecycleSaving(true);
    try {
      await setListingLifecycleBatch([row.id], stage, "单个 Listing 人工调整");
      lifecycleMutationEpochRef.current += 1;
      clearResourceCache("listing-management:");
      setRows((current) => current.map((item) => item.id === row.id
        ? withPendingListingDiagnostics({ ...item, lifecycle: stage, lifecyclePreview: false, lifecyclePreviewReason: undefined })
        : item));
      setListingRefreshToken((value) => value + 1);
      void messageApi.success("生命周期已保存");
      return true;
    } catch {
      void messageApi.error("生命周期未保存：请检查写入权限、数据库迁移或当前只读环境");
      return false;
    } finally {
      setLifecycleSaving(false);
    }
  }, [lifecycleSaving, messageApi]);

  const handleSetLifecycleBulk = useCallback(async () => {
    if (!bulkLifecycleStage || !selectedListingRows.length || lifecycleSaving) return;
    if (selectedListingRows.some((row) => row.isArchived || ["清货期", "已归档"].includes(row.lifecycle))) {
      void messageApi.error("所选 Listing 包含清货或归档状态，请移除后再修改");
      return;
    }
    setLifecycleSaving(true);
    try {
      const ids = selectedListingRows.map((row) => row.id);
      await setListingLifecycleBatch(ids, bulkLifecycleStage, bulkLifecycleReason.trim() || "批量人工调整");
      lifecycleMutationEpochRef.current += 1;
      const wanted = new Set(ids);
      const nextStage = bulkLifecycleStage;
      clearResourceCache("listing-management:");
      setRows((current) => current.map((row) => wanted.has(row.id)
        ? withPendingListingDiagnostics({ ...row, lifecycle: nextStage, lifecyclePreview: false, lifecyclePreviewReason: undefined })
        : row));
      setListingRefreshToken((value) => value + 1);
      setBulkLifecycleOpen(false);
      setBulkLifecycleStage(null);
      setBulkLifecycleReason("");
      setSelectedRowKeys([]);
      void messageApi.success(`已保存 ${ids.length} 个 Listing 的生命周期`);
    } catch {
      void messageApi.error("批量保存失败：未更新页面状态，请核查权限和数据库");
    } finally {
      setLifecycleSaving(false);
    }
  }, [bulkLifecycleReason, bulkLifecycleStage, lifecycleSaving, messageApi, selectedListingRows]);

  const handleBatchArchiveListings = useCallback(() => {
    if (selectedListingRows.length === 0) {
      void messageApi.warning("请先选择 Listing");
      return;
    }

    setArchiveReason("");
    setArchiveDialog({ mode: "batch", rows: selectedListingRows });
  }, [messageApi, selectedListingRows]);

  const handleBatchRestoreListings = useCallback(() => {
    if (selectedListingRows.length === 0) {
      void messageApi.warning("请先选择 Listing");
      return;
    }

    setRestoreDialog({ rows: selectedListingRows });
  }, [messageApi, selectedListingRows]);

  const handleRestoreDialogCancel = useCallback(() => {
    if (restoreSubmitting) return;
    setRestoreDialog(null);
  }, [restoreSubmitting]);

  const handleRestoreDialogOk = useCallback(async () => {
    const targetRows = restoreDialog?.rows ?? [];

    if (targetRows.length === 0) {
      setRestoreDialog(null);
      return;
    }

    setRestoreSubmitting(true);

    try {
      const results = await Promise.allSettled(
        targetRows.map((row) => restoreListingManagementRow(row.id)),
      );
      const succeededIds = new Set(
        targetRows
          .filter((_, index) => results[index]?.status === "fulfilled")
          .map((row) => row.id),
      );

      setRows((currentRows) =>
        currentRows.map((row) =>
          succeededIds.has(row.id)
            ? {
                ...row,
                isArchived: false,
              }
            : row,
        ),
      );

      setSelectedRowKeys([]);
      clearResourceCache("listing-management:");
      setListingRefreshToken((current) => current + 1);

      const failed = results.length - succeededIds.size;
      if (failed > 0) {
        void messageApi.warning(`批量恢复完成：成功 ${succeededIds.size} 个，失败 ${failed} 个`);
      } else {
        void messageApi.success(`已恢复 ${succeededIds.size} 个 Listing`);
      }

      setRestoreDialog(null);
    } catch {
      void messageApi.error("批量恢复失败，请稍后重试");
    } finally {
      setRestoreSubmitting(false);
    }
  }, [messageApi, restoreDialog, setSelectedRowKeys]);


  return (
    <PageShell page={page}>
      {messageContextHolder}
      {canMatch && selling && <CrossSellModal rows={selling} close={() => setSelling(null)}
        done={(count) => {
          void messageApi.info("已排队 " + count + " 条，请查看跟卖记录");
          setSelling(null);
          setSelectedRowKeys([]);
          setMatchRecords(true);
        }} />}
      {canMatch && matchRecords && <CrossSellRecords close={() => setMatchRecords(false)} />}
      <ListingRuleConfigDrawer open={ruleConfigOpen} onClose={() => setRuleConfigOpen(false)} />
      <ListingEvaluationMonitor canManage={permissions.includes("*") || permissions.includes("action:products:listing-management:manage-followups")} open={evaluationMonitorOpen} onClose={() => setEvaluationMonitorOpen(false)} />
      <div ref={listingManagementPageRootRef} className="listing-management">
        <Card size="small" className="listing-management__page-card">
          <div className="listing-management__title-row">
            <div>
              <h1>Listing管理</h1>
              <p>覆盖店铺、负责人、状态、价格、库存、购物车、跟卖与检查信息。</p>
            </div>
            <div style={{ display: "flex", gap: 8, flex: "0 0 auto", marginLeft: "auto" }}>
              {canMatch && <Button onClick={() => setMatchRecords(true)}>跟卖记录</Button>}
              <Button onClick={() => setEvaluationMonitorOpen(true)}>等级记录</Button>
            </div>
          </div>

          <Card size="small" className="listing-management__toolbar-card">
            <ListingManagementToolbar
              filters={filters}
              facetQuery={facetQuery}
              facetRevision={listingRefreshToken}
              facetPrefetchReady={facetPrefetchReady}
              statisticsVisible={statisticsVisible}
              onChange={updateFilters}
              onReset={resetFilters}
              onBatchSearch={(values) => updateFilters({ ...filters, batchValues: values })}
              onMessage={(content) => void messageApi.info(content)}
              onToggleStatistics={() => setStatisticsVisible((visible) => !visible)}
              onOpenTagManager={() => setTagManagerOpen(true)}
              onOpenRuleConfig={() => setRuleConfigOpen(true)}
              onOpenColumnConfig={() => setColumnConfigOpen(true)}
              onDownload={openExportModal}
              downloadDisabled={!canExport || isExporting}
              downloadLoading={isExporting}
            />
          </Card>

          {statisticsVisible && (
            <ListingManagementSummaryCards
              summary={summary}
              activeKey={summaryFilterKey}
              onCardClick={handleSummaryCardClick}
            />
          )}

          <div
            ref={listingTableWrapRef}
            className="listing-management__table-wrap"
            style={{ "--listing-virtual-scroll-y": `${virtualScrollY}px` } as CSSProperties}
          >
            <RequestLoadingOverlay spinning={isTableRequesting} label="正在加载Listing数据，请稍候" />
            <ListingManagementTable
              rows={displayedRows}
              onLoadExplanation={loadListingExplanation}
              sorts={listingSorts}
              onSortChange={handleListingSortChange}
              virtualScrollY={virtualScrollY}
              total={totalRows}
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
              onPageSizeChange={(nextPageSize) => {
                setPageSize(normalizeReportTablePageSize(nextPageSize));
                resetPageAndSelection();
              }}
              onSelectionChange={setSelectedRowKeys}
              onOpenDetail={openListingAnalysis}
              onCrossSell={canMatch ? (row) => {
                const chosen = row ? [row] : selectedListingRows;
                if (!chosen.length || (!row && chosen.length !== selectedRowKeys.length)
                  || chosen.length > 200 || chosen.some(x => x.isArchived || !x.storeId || x.sku === "-")
                  || new Set(chosen.map(x => x.sourceAccountRef)).size !== 1) {
                  void messageApi.warning("请选择同一来源账号、当前页最多 200 个未归档且已关联 SKU 的商品");
                  return;
                }
                setSelling(chosen);
              } : undefined}
              onOpenGptAnalysis={openGptAnalysisModal}
              onArchiveListing={canArchive ? (row) => void handleArchiveListing(row) : undefined}
              onRestoreListing={canRestore ? (row) => void handleRestoreListing(row) : undefined}
              onSetLifecycle={handleSetLifecycleSingle}
              onBatchEditLifecycle={() => {
                if (!selectedListingRows.length) {
                  void messageApi.warning("请先勾选 Listing");
                  return;
                }
                setBulkLifecycleOpen(true);
              }}
              lifecycleSaving={lifecycleSaving}
              onBatchArchive={canArchive ? handleBatchArchiveListings : undefined}
              onBatchRestore={canRestore ? handleBatchRestoreListings : undefined}
              onBatchSetTags={() => {
                if (selectedRowKeys.length === 0) {
                  void messageApi.warning("请先选择商品");
                  return;
                }
                setBatchTagOpen(true);
              }}
              onBulkExport={canExport ? openExportModal : undefined}
              exporting={isExporting}
            />
          </div>
        </Card>

        <ListExportModal
          open={canExport && exportModalOpen}
          title="导出数据"
          subtitle="配置导出字段"
          columnGroups={listingExportColumnGroups}
          defaultSelectedColumnKeys={listingDefaultExportColumnKeys}
          exporting={isExporting}
          onClose={closeExportModal}
          onExport={handleExportListingRows}
        />

        <RuntimeColumnConfigDrawer
          open={columnConfigOpen}
          groups={columnGroups}
          fixedKeys={fixedListingColumnKeys}
          defaultKeys={defaultColumnKeys}
          appliedKeys={appliedColumnKeys}
          onApply={(keys) => {
            setAppliedColumnKeys(keys);
            const remaining = listingSorts.filter(sort => keys.includes(sort.key));
            if (remaining.length !== listingSorts.length) handleListingSortChange(remaining);
          }}
          onClose={() => setColumnConfigOpen(false)}
          onSaveTemplate={() => void messageApi.info(TEMPLATE_PENDING)}
        />
        <Modal
          open={gptAnalysisRow !== null}
          title={gptAnalysisRow ? `GPT分析：${gptAnalysisRow.productId}` : "GPT分析"}
          okText="保存"
          cancelText="取消"
          confirmLoading={isGptAnalysisSaving}
          onOk={() => void saveGptAnalysisLinks()}
          onCancel={closeGptAnalysisModal}
          destroyOnHidden
        >
          <div className="listing-management__gpt-analysis-meta">
            <span>{gptAnalysisRow?.productName ?? "-"}</span>
            <small>{gptAnalysisRow?.sku ?? "-"} / {gptAnalysisRow?.msku ?? "-"}</small>
          </div>
          <Form<ListingGptAnalysisFormValues>
            form={gptAnalysisForm}
            layout="vertical"
            disabled={isGptAnalysisLoading || isGptAnalysisSaving}
          >
            <Form.Item
              name="keywordAnalysisUrl"
              label="关键词分析链接"
              rules={[{ max: 2048, message: "链接不能超过 2048 个字符" }]}
            >
              <Input allowClear placeholder="粘贴关键词分析链接" />
            </Form.Item>
            <Form.Item
              name="adAnalysisUrl"
              label="广告分析链接"
              rules={[{ max: 2048, message: "链接不能超过 2048 个字符" }]}
            >
              <Input allowClear placeholder="粘贴广告分析链接" />
            </Form.Item>
          </Form>
        </Modal>
        <ListingAnalysisModal
          open={analysisSource !== null}
          source={analysisSource ?? undefined}
          onClose={() => setAnalysisSource(null)}
        />
      </div>
        <Modal
          title={`批量修改生命周期（${selectedListingRows.length} 个 Listing）`}
          open={bulkLifecycleOpen}
          okText="确认修改"
          cancelText="取消"
          okButtonProps={{ disabled: !bulkLifecycleStage || !selectedListingRows.length }}
          confirmLoading={lifecycleSaving}
          maskClosable={!lifecycleSaving}
          destroyOnHidden
          onOk={() => void handleSetLifecycleBulk()}
          onCancel={() => { if (!lifecycleSaving) setBulkLifecycleOpen(false); }}
        >
          <div style={{ display: "grid", gap: 12 }}>
            <div>统一设置所选 Listing 的生命周期：</div>
            <Select
              style={{ width: "100%" }}
              placeholder="选择目标阶段"
              options={[...listingLifecycleOptions]}
              value={bulkLifecycleStage}
              onChange={setBulkLifecycleStage}
            />
            <Input.TextArea
              placeholder="修改原因（选填）"
              autoSize={{ minRows: 2, maxRows: 3 }}
              maxLength={200}
              value={bulkLifecycleReason}
              onChange={(event) => setBulkLifecycleReason(event.target.value)}
            />
          </div>
        </Modal>
        <ProductTagAssignmentModal
          open={batchTagOpen}
          selectedProductCount={selectedRowKeys.length}
          tags={assignmentTags}
          loading={isTagManagerLoading}
          onCancel={() => setBatchTagOpen(false)}
          onConfirm={(selectedTags) => {
            if (selectedRowKeys.length === 0) {
              void messageApi.warning("请先选择商品");
              return;
            }
            if (selectedTags.length === 0) {
              void messageApi.warning("请选择标签");
              return;
            }

            void batchSetListingTags({
              listingIds: selectedRowKeys.map(String),
              tagValues: selectedTags,
              mode: "append",
            })
              .then(() => {
                void messageApi.success(`已给 ${selectedRowKeys.length} 个商品添加标签`);
                setBatchTagOpen(false);
                setSelectedRowKeys([]);
                clearResourceCache("listing-management:");
                setListingRefreshToken((current) => current + 1);
                void reloadListingTags({ showError: false });
              })
              .catch(() => {
                void messageApi.error("设置标签失败，请确认后端接口已接入");
              });
          }}
        />
        <CustomTagManagerModal
          open={tagManagerOpen}
          initialTags={managedTags}
          loading={isTagManagerLoading}
          onCreateTag={handleCreateListingTag}
          onUpdateTag={handleUpdateListingTag}
          onDeleteTag={handleDeleteListingTag}
          onTagsChange={setManagedTags}
          onClose={() => setTagManagerOpen(false)}
        />
        <Modal
          title={archiveDialog?.mode === "batch"
            ? `批量归档 ${archiveDialog.rows.length} 个 Listing`
            : "填写归档原因"}
          open={canArchive && archiveDialog !== null}
          okText={archiveDialog?.mode === "batch" ? "确认批量归档" : "确认归档"}
          cancelText="取消"
          confirmLoading={archiveSubmitting}
          maskClosable={!archiveSubmitting}
          destroyOnHidden
          onCancel={handleArchiveDialogCancel}
          onOk={() => void handleArchiveDialogOk()}
        >
          <div className="listing-management__archive-modal">
            <div className="listing-management__archive-modal-label">归档原因</div>
            <Input.TextArea
              autoFocus
              rows={4}
              maxLength={200}
              showCount
              value={archiveReason}
              placeholder="请输入归档原因，例如：暂停运营、重复 Listing、异常数据、暂不推广等"
              onChange={(event) => setArchiveReason(event.target.value)}
            />
          </div>
        </Modal>

        <Modal
          title={`批量恢复 ${restoreDialog?.rows.length ?? 0} 个 Listing`}
          open={canRestore && restoreDialog !== null}
          okText="确认恢复"
          cancelText="取消"
          confirmLoading={restoreSubmitting}
          maskClosable={!restoreSubmitting}
          destroyOnHidden
          onCancel={handleRestoreDialogCancel}
          onOk={() => void handleRestoreDialogOk()}
        >
          <p>恢复后这些 Listing 会重新回到正常状态。</p>
        </Modal>
    </PageShell>
  );
}

export default ListingManagementPage;
