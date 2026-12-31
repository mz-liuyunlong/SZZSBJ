import { syncProgress } from "./components/wfsReportDetails";
import { wfsOrderReviewCode } from "@/pages/data-center/wfsOrderReview";
import { supportsBackfillDays } from "@/pages/data-center/syncTaskDisplayFormatters";
import { adBackfillWindow, adReportTasks } from "@/pages/data-center/adReportTasks";
import { backendRequest } from "@/api/backendApi";
import type {
  SyncScheduleItem,
  SyncTaskLog,
  SyncTaskRawRequestRef,
  SyncTaskWorkItem,
  SyncTaskRow,
  SyncTaskStatus,
} from "@/pages/data-center/syncTaskTypes";

interface InterfaceDto {
  id: string;
  provider: string;
  interface_key: string;
  display_name: string;
  request_kind: string;
  outbound_enabled: boolean;
}
interface ConfigDto {
  id: string;
  interface_id: string;
  source_account_ref: string;
  is_enabled: boolean;
  schedule_enabled: boolean;
  schedule_cron: string | null;
  batch_size: number | null;
  page_size: number | null;
  max_pages: number | null;
  max_attempts: number;
  next_run_at: string | null;
  updated_at: string;
}
export async function getAdsExecution(id: string) {
  const response = await backendRequest<RunDto>(`/api/integrations/sync-runs/${id}`);
  return response.data.ads_execution ?? null;
}

interface RunDto {
  ads_execution?: SyncTaskLog["adsExecution"] | null;
  ads_billing_progress?: string | null;
  wfs_batch_reports?: SyncTaskLog["wfsBatchReports"] | null;
  wfs_reports?: SyncTaskRow["wfsReports"] | null;
  id: string;
  config_id: string | null;
  interface_id: string;
  provider: string;
  interface_key: string;
  source_account_ref: string;
  trigger_type: string;
  status: string;
  request_id: string | null;
  queued_at: string;
  started_at: string | null;
  finished_at: string | null;
  work_items_total: number;
  work_items_succeeded: number;
  work_items_failed: number;
  records_seen: number;
  records_written: number;
  error_code: string | null;
  created_at: string;
}


interface WorkItemDto {
  id: string;
  run_id: string;
  ordinal: number;
  request_kind: string;
  status: string;
  attempt_count: number;
  request_safe_params: Record<string, unknown>;
  response_count: number | null;
  error_code: string | null;
  error_message: string | null;
  http_status?: number | null;
  provider_code?: string | null;
  provider_message?: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

interface SyncRunCreatedDto {
  run_id: string;
  trigger_type: string;
  status: string;
  retry_of_run_id: string | null;
}

export interface SyncConfigUpdatePayload {
  is_enabled?: boolean;
  schedule_enabled?: boolean;
  schedule_cron?: string | null;
  page_size?: number | null;
  batch_size?: number | null;
  max_pages?: number | null;
  max_attempts?: number | null;
  retention_policy_id?: string | null;
}

interface RawRequestMetadataDto {
  id: string;
  run_id: string;
  work_item_id: string;
  raw_blob_id: string;
  request_kind: string;
  attempt_no: number;
  request_safe_params: Record<string, unknown>;
  http_status: number | null;
  provider_code: string | null;
  is_success: boolean;
  response_count: number | null;
  response_hash: string;
  payload_bytes: number;
  storage_mode: "database" | "archive";
  archive_present: boolean;
  requested_at: string;
  received_at: string;
}

const status: Record<string, SyncTaskStatus> = {
  succeeded: "成功",
  failed: "失败",
  running: "运行中",
  queued: "运行中",
  canceled: "已停用",
};
// WFS can publish verified fees while retaining a failed audit/retry state.
export const integrationRunDisplayStatus = (
  run: Pick<RunDto, "provider" | "interface_key" | "status" | "error_code" | "records_written">,
): SyncTaskStatus => {
  if (run.provider === "walmart" && run.interface_key === "walmartWfsFeeReports"
    && run.status === "succeeded") return "已调度";
  if (run.provider === "lingxing" && run.interface_key === "wfsProfitOrder"
    && run.status === "failed") {
    if (run.error_code === wfsOrderReviewCode
      || run.error_code === "SYNC_WFS_DETECTION_FAILED"
      || (run.records_written > 0 && [
        "SYNC_WFS_STORE_PARTIAL", "SYNC_EXECUTION_TIMEOUT",
        "SYNC_LOCK_LEASE_EXPIRED", "SYNC_EXECUTION_FAILED",
      ].includes(run.error_code ?? ""))) return "部分成功";
    if (run.error_code === "SYNC_EXECUTION_TIMEOUT") return "超时";
  }
  return status[run.status] ?? "失败";
};
const trigger = (value: string): SyncTaskLog["triggerType"] => (
  value === "retry" ? "重试" : value === "schedule" ? "自动" : "手动"
);

const newestRun = (runs: RunDto[], interfaceId: string, accountRef?: string | null) => (
  runs.find((run) => run.interface_id === interfaceId
    && (accountRef === undefined || accountRef === null || run.source_account_ref === accountRef))
);


const productListInterfaceKeys = new Set([
  "productList",
  "listProduct",
  "product_list",
]);

const productDetailDependencyKeys = new Set([
  "batchGetProductInfo",
  "batchProductInfo",
  "getProductInfo",
  "productInfo",
]);

const hiddenStandaloneInterfaceKeys = new Set([
  "getSellerList",
  "orderV2List",
  "walmartAdvertiserList",
]);

const shouldDisplayTaskRow = (task: SyncTaskRow) => (
  !hiddenStandaloneInterfaceKeys.has(task.interfaceKey)
  && (task.interfaceKey !== "listingLifecycleGrade" || Boolean(task.configId))
);


const dataPagesInterfaceKeys = new Set([
  "getSellerList",
  "walmartListingList",
  "saleStatPageList",
  "orderV2List",
  "walmartReturnOrderList",
  "walmartAdvertiserList",
  ...adReportTasks,
]);

const pmcPurchaseInterfaceKeys = new Set([
  "purchasePlanList",
  "purchaseOrderList",
  "purchaseReceiptOrderList",
]);

// PMC 国内仓（领星）与 WFS 建货件回查：都归「仓库」，和采购三个同步放在一起
const pmcWarehouseInterfaceKeys = new Set([
  "domesticWarehouseList",
  "domesticInventoryDetails",
  "domesticBatchDetailList",
  "domesticBatchStatementList",
  "domesticWarehouseStatement",
  "wfsCreationResultPoll",
  // PMC WFS 货件看板：领星货件列表、发货单（默认关闭）
  "wfsShipmentList",
  "wfsShippingList",
]);

const financeInterfaceKeys = new Set([
  "lingxingFxRate",
  "walmartBillStatementList",
  "finShippingList",
  "finShippingDetail",
  "finWmsOutboundOrders",
  // #369 WFS 成本计价流水：订单审核货本来源，归到财务
  "wfsCostValuationFlow",
  // WF-1 沃尔玛 WFS 费用报表自动拉取（按店选择线路）
  "walmartWfsFeeReports",
]);

export const moduleForInterface = (item: Pick<InterfaceDto, "interface_key">): SyncTaskRow["module"] => {
  if (item.interface_key === "walmartAdsBilling") return "广告";
  if (financeInterfaceKeys.has(item.interface_key)) return "财务";
  if (dataPagesInterfaceKeys.has(item.interface_key)) {
    if (
      item.interface_key === "walmartAdvertiserList"
      || adReportTasks.has(item.interface_key)
    ) {
      return "广告";
    }

    if (item.interface_key === "walmartReturnOrderList") {
      return "售后";
    }

    if (
      item.interface_key === "saleStatPageList"
      || item.interface_key === "orderV2List"
    ) {
      return "订单";
    }

    return "商品";
  }

  if (pmcPurchaseInterfaceKeys.has(item.interface_key)) return "仓库";
  if (pmcWarehouseInterfaceKeys.has(item.interface_key)) return "仓库";
  if (item.interface_key === "productList" || productDetailDependencyKeys.has(item.interface_key)) return "商品";

  return "商品";
};


const chineseTaskNames: Record<string, string> = {
  shopifyProducts: "Shopify 商品同步",
  shopifyAutoPublish: "Shopify 自动上架",
  woocommerceAutoPublish: "WooCommerce商品自动上架",
  woocommerceProducts: "WooCommerce商品同步",
  getSellerList: "店铺列表同步",
  walmartListingList: "Listing 管理同步",
  saleStatPageList: "每日销售同步",
  orderV2List: "订单明细同步",
  walmartReturnOrderList: "退款退货同步",
  walmartAdvertiserList: "广告账户同步",
  walmartAdItemSpList: "SP 商品广告同步",
  walmartAdItemSbList: "SB 品牌广告同步",
  walmartAdItemSvList: "SV 视频广告同步",
  productList: "产品管理同步",
  batchGetProductInfo: "产品详情同步",
  purchasePlanList: "采购计划同步",
  purchaseOrderList: "采购单同步",
  purchaseReceiptOrderList: "采购入库同步",
  domesticWarehouseList: "国内仓－仓库资料同步",
  domesticInventoryDetails: "国内仓－库存明细同步",
  domesticBatchDetailList: "国内仓－批次库存同步",
  domesticBatchStatementList: "国内仓－批次流水同步",
  domesticWarehouseStatement: "国内仓－入库流水同步",
  wfsCreationResultPoll: "WFS 创建结果拉取",
  wfsShipmentList: "WFS 货件－货件列表同步",
  wfsShippingList: "WFS 货件－发货单同步",
  walmartWfsFeeReports: "沃尔玛 WFS 费用报表自动拉取",
};

const chineseInterfaceNames: Record<string, string> = {
  productSalesSpec: "沃尔玛商品规格补缺",
  getSellerList: "领星店铺列表接口",
  walmartListingList: "沃尔玛 Listing 列表接口",
  saleStatPageList: "沃尔玛销售统计接口",
  orderV2List: "沃尔玛订单明细接口",
  walmartReturnOrderList: "沃尔玛退款退货接口",
  walmartAdvertiserList: "沃尔玛广告账户接口",
  walmartAdItemSpList: "沃尔玛 SP 商品广告报表",
  walmartAdItemSbList: "沃尔玛 SB 品牌广告报表",
  walmartAdItemSvList: "沃尔玛 SV 视频广告报表",
  productList: "领星产品列表接口",
  batchGetProductInfo: "领星产品详情接口",
  purchasePlanList: "领星采购计划接口",
  purchaseOrderList: "领星采购单接口",
  purchaseReceiptOrderList: "领星采购入库接口",
  domesticWarehouseList: "领星国内仓仓库列表接口",
  domesticInventoryDetails: "领星国内仓库存明细接口",
  domesticBatchDetailList: "领星国内仓批次明细接口",
  domesticBatchStatementList: "领星国内仓批次流水接口",
  domesticWarehouseStatement: "领星国内仓出入库流水接口",
  wfsShipmentList: "领星 WFS 货件列表接口",
  wfsShippingList: "领星平台仓发货单接口",
};

const descriptionForInterface = (item: InterfaceDto) => {
  if (item.interface_key === "productSalesSpec") {
    return "只补缺失的销售规格，跳过已有值、人工修改和撤回记录。同步和更新均按本地 SKU 去重。";
  }
  if (item.interface_key === "listingLifecycleGrade") {
    return "按 Listing 规则配置时间执行：先生命周期、再评级；数据证据不足不发布。";
  }
  if (item.interface_key === "productList") {
    return "前端只显示一个产品管理同步任务：同步 ProductList、ProductInfo，并刷新产品管理当前数据。";
  }

  if (item.interface_key === "walmartAdsBilling") {
    return "Windows 采集机按店领取账单任务，回传后核对并发布账单及活动明细。";
  }

  if (item.interface_key === "walmartListingList") {
    return "前端可配置的 Listing 管理同步：同步店铺与 Listing，并刷新 Listing 管理 MART；不按日期回刷。";
  }

  if (item.interface_key === "saleStatPageList") {
    return "前端可配置的每日销售同步：同步销售统计与订单明细，可按美国业务日期回刷最近几天。";
  }

  if (item.interface_key === "walmartReturnOrderList") {
    return "前端可配置的退款退货同步：同步退款退货数据，可按美国业务日期回刷最近几天。";
  }

  if (adReportTasks.has(item.interface_key)) {
    return "按洛杉矶业务日独立拉取此类广告。三类报表齐全后才更新当日汇总。";
  }

  if (
    item.interface_key === "getSellerList"
    || item.interface_key === "orderV2List"
    || item.interface_key === "walmartAdvertiserList"
  ) {
    return "组成接口，不单独配置定时任务；由对应业务同步任务统一执行。";
  }

  if (productDetailDependencyKeys.has(item.interface_key)) {
    return "ProductInfo 依赖 ProductList 的 active Product ID，前端合并到产品管理同步展示。";
  }

  if (pmcPurchaseInterfaceKeys.has(item.interface_key)) {
    return "PMC 采购接口需后端治理配置启用后才能执行。";
  }

  return item.display_name;
};


export const taskNameForInterface = (item: Pick<InterfaceDto, "interface_key" | "display_name">) => (
  chineseTaskNames[item.interface_key] ?? item.display_name
);

const interfaceNameForInterface = (item: InterfaceDto) => (
  chineseInterfaceNames[item.interface_key] ?? item.display_name
);


const isProductListTask = (task: SyncTaskRow) => {
  const key = task.interfaceKey.toLowerCase();
  const name = task.interfaceName.toLowerCase();

  return productListInterfaceKeys.has(task.interfaceKey)
    || key.includes("productlist")
    || name.includes("productlist")
    || task.taskName.includes("产品管理")
    || task.taskName.includes("产品列表");
};

const isProductDetailDependencyTask = (task: SyncTaskRow) => {
  const key = task.interfaceKey.toLowerCase();
  const name = task.interfaceName.toLowerCase();

  return productDetailDependencyKeys.has(task.interfaceKey)
    || key.includes("batchgetproductinfo")
    || key.includes("productinfo")
    || (name.includes("batch") && name.includes("product info"))
    || task.taskName.includes("产品详情");
};

const latestDate = (...values: Array<string | null | undefined>) => (
  values
    .filter((value): value is string => Boolean(value))
    .sort((left, right) => Date.parse(right) - Date.parse(left))[0] ?? null
);

const statusPriority: Record<SyncTaskStatus, number> = {
  进行中: 3,
  已完成: 2,
  需关注: 4,
  已调度: 0,
  已停用: 0,
  未执行: 1,
  成功: 2,
  运行中: 3,
  部分成功: 4,
  超时: 5,
  失败: 6,
};

const worseStatus = (left: SyncTaskStatus, right: SyncTaskStatus) => (
  statusPriority[right] > statusPriority[left] ? right : left
);

const mergeProductDetailDependency = (
  parent: SyncTaskRow,
  dependency: SyncTaskRow,
): SyncTaskRow => ({
  ...parent,
  todaySuccess: parent.todaySuccess + dependency.todaySuccess,
  todayRuns: (parent.todayRuns ?? 0) + (dependency.todayRuns ?? 0),
  todayFailed: parent.todayFailed + dependency.todayFailed,
  workItemsPlanned: parent.workItemsPlanned + dependency.workItemsPlanned,
  workItemsSucceeded: parent.workItemsSucceeded + dependency.workItemsSucceeded,
  workItemsFailed: parent.workItemsFailed + dependency.workItemsFailed,
  recordsSeen: parent.recordsSeen + dependency.recordsSeen,
  recordsWritten: parent.recordsWritten + dependency.recordsWritten,
  lastStatus: worseStatus(parent.lastStatus, dependency.lastStatus),
  latestRunId: statusPriority[dependency.lastStatus] > statusPriority[parent.lastStatus]
    ? dependency.latestRunId : parent.latestRunId,
  configId: parent.configId,
  lastRunAt: latestDate(parent.lastRunAt, dependency.lastRunAt),
  lastRunFinishedAt: latestDate(parent.lastRunFinishedAt, dependency.lastRunFinishedAt),
  updatedAt: latestDate(parent.updatedAt, dependency.updatedAt),
  errorCode: statusPriority[dependency.lastStatus] > statusPriority[parent.lastStatus]
    ? dependency.errorCode : parent.errorCode,
  description: "ProductList 与 ProductInfo 合并展示为一个产品管理同步任务。",
});

export const foldProductDetailDependencyRows = (rows: SyncTaskRow[]): SyncTaskRow[] => {
  const dependencies = rows.filter(isProductDetailDependencyTask);
  if (dependencies.length === 0) return rows;
  const parents = rows.filter(isProductListTask);
  return rows.flatMap((task) => {
    if (isProductDetailDependencyTask(task)) return [];
    if (!isProductListTask(task)) return [task];
    return dependencies
      .filter((dependency) => dependency.source === task.source)
      .reduce(mergeProductDetailDependency, task);
  }).concat(
    dependencies
      .filter((dependency) => !parents.some((parent) => parent.source === dependency.source))
      .map((dependency) => ({
        ...dependency,
        description: "未找到同数据源账号的 ProductList 父任务，单独展示以防漏报。",
      })),
  );
};

function row(
  item: InterfaceDto,
  config: ConfigDto | undefined,
  run: RunDto | undefined,
): SyncTaskRow {
  const dispatchStatus = run
    ? integrationRunDisplayStatus(run)
    : config?.is_enabled === false ? "已停用" : "未执行";
  return {
    id: config?.id ?? run?.id ?? item.id,
    configId: config?.id ?? run?.config_id ?? null,
    latestRunId: run?.id ?? null,
    adsBillingProgress: run?.ads_billing_progress ?? undefined,
    wfsReports: run?.wfs_batch_reports ?? run?.wfs_reports ?? undefined,
    scheduleCron: config?.schedule_cron ?? null,
    backfillDays: supportsBackfillDays(item.interface_key) ? config?.max_pages ?? null : null,
    interfaceId: item.id,
    interfaceKey: item.interface_key,
    interfaceName: interfaceNameForInterface(item),
    provider: item.provider,
    source: config?.source_account_ref ?? run?.source_account_ref ?? null,
    taskType: item.request_kind,
    status: (config?.is_enabled ?? item.outbound_enabled) ? "enabled" : "disabled",
    taskName: item.interface_key === "walmartAdsBilling"
      ? [taskNameForInterface(item), run?.ads_execution?.store ?? config?.source_account_ref].filter(Boolean).join(" · ")
      : taskNameForInterface(item),
    module: moduleForInterface(item),
    autoSync: config?.schedule_enabled ?? false,
    frequency: config?.schedule_cron ?? "手动任务",
    nextRunAt: config?.next_run_at ?? undefined,
    lastStatus: dispatchStatus === "已调度"
      ? syncProgress(run?.wfs_batch_reports ?? run?.wfs_reports ?? []) : dispatchStatus,
    lastRunAt: run?.started_at ?? run?.queued_at ?? null,
    lastRunFinishedAt: run?.finished_at ?? null,
    todaySuccess: 0,
    todayFailed: 0,
    todayRuns: 0,
    workItemsPlanned: run?.work_items_total ?? 0,
    workItemsSucceeded: run?.work_items_succeeded ?? 0,
    workItemsFailed: run?.work_items_failed ?? 0,
    recordsSeen: run?.records_seen ?? 0,
    recordsWritten: run?.records_written ?? 0,
    errorCode: run?.error_code ?? null,
    dryRun: null,
    updatedAt: config?.updated_at ?? run?.created_at ?? null,
    description: descriptionForInterface(item),
    cycle: config?.schedule_enabled ? "日任务" : "手动任务",
    dailyRunCount: null,
    runTimes: [],
    weekDays: [],
    timeoutSeconds: null,
    maxFailureTimes: config?.max_attempts ?? null,
    duplicatePolicy: null,
    retryEnabled: (config?.max_attempts ?? 1) > 1,
    retryTimes: config ? Math.max(config.max_attempts - 1, 0) : null,
    retryInterval: null,
    notificationScenes: [],
    notificationChannels: [],
    notificationTargets: null,
  };
}

let wooSyncLabelCache: {expiresAt:number; values:Map<string,string>} | undefined;
async function wooSyncLabels() {
  if (wooSyncLabelCache && wooSyncLabelCache.expiresAt > Date.now()) return wooSyncLabelCache.values;
  try {
    const response = await backendRequest<Array<{value:string;label:string}>>("/api/woocommerce/products/sync-stores");
    const values = new Map(response.data.map(item=>[item.value,item.label]));
    wooSyncLabelCache = {expiresAt:Date.now()+60000,values};
    return values;
  } catch { return new Map<string,string>(); }
}

export function wooTaskDisplayName(task: SyncTaskRow, labels: ReadonlyMap<string, string>) {
  if (task.provider === "woocommerce" && task.interfaceKey === "woocommerceAutoPublish") {
    return "WooCommerce商品自动上架";
  }
  if (task.provider === "woocommerce" && task.interfaceKey === "woocommerceProducts" && task.source?.startsWith("woo:")) {
    return `WooCommerce商品同步 · ${labels.get(task.source) ?? task.source.slice(4, 12)}`;
  }
  return task.taskName;
}

export async function listIntegrationSyncTasks() {
  async function fetchAllPages<T>(endpoint: string): Promise<T[]> {
    const items: T[] = [];
    for (let page = 1; page <= 1000; page += 1) {
      const response = await backendRequest<{ items: T[] }>(
        `${endpoint}?page=${page}&page_size=100`,
      );
      items.push(...response.data.items);
      if (response.data.items.length < 100) return items;
    }
    throw new Error("SYNC_TASK_CONFIG_LIST_TOO_LARGE");
  }
  const [interfacesList, configsList, dashboard] = await Promise.all([
    fetchAllPages<InterfaceDto>("/api/integrations/interfaces"),
    fetchAllPages<ConfigDto>("/api/integrations/sync-configs"),
    backendRequest<{ latest_runs: RunDto[]; today_stats: Array<{
      interface_id: string; source_account_ref: string;
      runs: number; success: number; failed: number;
    }> }>("/api/integrations/sync-tasks/dashboard"),
  ]);
  const runs = { data: { items: dashboard.data.latest_runs } };
  const todayStats = dashboard.data.today_stats;
  const interfaceById = new Map(interfacesList.map((item) => [item.id, item]));
  const rows = configsList.flatMap((config) => {
    const item = interfaceById.get(config.interface_id);
    return item ? [row(item, config, newestRun(runs.data.items, item.id, config.source_account_ref))] : [];
  });
  for (const item of interfacesList) {
    if (rows.some((candidate) => candidate.interfaceId === item.id)) continue;
    rows.push(row(item, undefined, newestRun(runs.data.items, item.id)));
  }
  const todayTotals = new Map(todayStats.map((stat) => [
    `${stat.interface_id}:${stat.source_account_ref}`,
    { success: stat.success, failed: stat.failed, runs: stat.runs },
  ]));
  const withTodayCounts = rows.map((task) => {
    const counts = todayTotals.get(`${task.interfaceId}:${task.source ?? ""}`);
    return { ...task, todaySuccess: counts?.success ?? 0, todayFailed: counts?.failed ?? 0, todayRuns: counts?.runs ?? 0 };
  });
  const wooLabels = withTodayCounts.some(task => task.interfaceKey === "woocommerceProducts")
    ? await wooSyncLabels() : new Map<string, string>();
  const namedRows = withTodayCounts.map(task => ({
    ...task, taskName: wooTaskDisplayName(task, wooLabels),
  }));
  const visibleRows = foldProductDetailDependencyRows(namedRows).filter(shouldDisplayTaskRow);
  const logs: SyncTaskLog[] = runs.data.items.map((run) => ({
    id: run.id,
    taskId: run.config_id ?? run.id,
    runAt: run.started_at ?? run.queued_at,
    triggerType: run.ads_execution && run.trigger_type === "import" ? "导入" : trigger(run.trigger_type),
    adsExecution: run.ads_execution ?? undefined,
    status: integrationRunDisplayStatus(run),
    wfsReports: run.wfs_reports ?? undefined,
    wfsBatchReports: run.wfs_batch_reports ?? undefined,
    duration: run.finished_at && run.started_at
      ? `${Math.max(Date.parse(run.finished_at) - Date.parse(run.started_at), 0)}ms`
      : null,
    total: run.records_seen,
    recordsWritten: run.records_written,
    success: run.work_items_succeeded,
    failed: run.work_items_failed,
    requestId: run.request_id,
    errorSummary: run.error_code,
  }));
  const schedules: SyncScheduleItem[] = visibleRows.flatMap((task) => task.autoSync && task.nextRunAt ? [{
    id: task.id,
    time: task.nextRunAt,
    taskName: task.taskName,
    module: task.module,
    frequency: task.frequency,
    status: task.lastStatus,
  }] : []);
  return { rows: visibleRows, logs, schedules };
}


export async function listIntegrationSyncRunLogPage(params: {
  page: number;
  pageSize: number;
  sourceAccount?: string | null;
  interfaceKey?: string;
  includeProductDetail?: boolean;
  createdFrom?: string;
  createdTo?: string;
  status?: string;
  triggerType?: string;
}): Promise<{ items: SyncTaskLog[]; total: number }> {
  const query = new URLSearchParams({
    page: String(params.page),
    page_size: String(params.pageSize),
  });
  if (params.sourceAccount) query.set("source_account_ref", params.sourceAccount);
  if (params.interfaceKey) query.set("interface_key", params.interfaceKey);
  if (params.includeProductDetail) query.set("include_product_detail", "true");
  if (params.createdFrom) query.set("created_from", params.createdFrom);
  if (params.createdTo) query.set("created_to", params.createdTo);
  if (params.status) query.set("status", params.status);
  if (params.triggerType) query.set("trigger_type", params.triggerType);
  const response = await backendRequest<{ items: RunDto[] }, { total?: number }>(
    `/api/integrations/sync-runs?${query}`,
  );
  return {
    total: response.meta.total ?? response.data.items.length,
    items: response.data.items.map((run): SyncTaskLog => ({
      id: run.id,
      taskId: run.config_id ?? run.id,
      runAt: run.started_at ?? run.queued_at,
      triggerType: run.ads_execution && run.trigger_type === "import" ? "导入" : trigger(run.trigger_type),
      adsExecution: run.ads_execution ?? undefined,
      status: integrationRunDisplayStatus(run),
      wfsReports: run.wfs_reports ?? undefined,
      wfsBatchReports: run.wfs_batch_reports ?? undefined,
      duration: run.finished_at && run.started_at
        ? `${Math.max(Date.parse(run.finished_at) - Date.parse(run.started_at), 0)}ms`
        : null,
      total: run.records_seen,
      recordsWritten: run.records_written,
      success: run.work_items_succeeded,
      failed: run.work_items_failed,
      requestId: run.request_id,
      errorSummary: run.error_code,
    })),
  };
}

function workItem(item: WorkItemDto): SyncTaskWorkItem {
  return {
    id: item.id,
    runId: item.run_id,
    ordinal: item.ordinal,
    requestKind: item.request_kind,
    status: item.status,
    attemptCount: item.attempt_count,
    requestSafeParams: item.request_safe_params,
    responseCount: item.response_count,
    errorCode: item.error_code,
    errorMessage: item.error_message,
    httpStatus: item.http_status ?? null,
    providerCode: item.provider_code ?? null,
    providerMessage: item.provider_message ?? null,
    startedAt: item.started_at,
    finishedAt: item.finished_at,
    createdAt: item.created_at,
  };
}

function rawRequestRef(item: RawRequestMetadataDto): SyncTaskRawRequestRef {
  return {
    id: item.id,
    runId: item.run_id,
    workItemId: item.work_item_id,
    rawBlobId: item.raw_blob_id,
    requestKind: item.request_kind,
    attemptNo: item.attempt_no,
    requestSafeParams: item.request_safe_params,
    httpStatus: item.http_status,
    providerCode: item.provider_code,
    isSuccess: item.is_success,
    responseCount: item.response_count,
    responseHash: item.response_hash,
    payloadBytes: item.payload_bytes,
    storageMode: item.storage_mode,
    archivePresent: item.archive_present,
    requestedAt: item.requested_at,
    receivedAt: item.received_at,
  };
}

export async function listIntegrationSyncRunWorkItems(runId: string) {
  const response = await backendRequest<{ items: WorkItemDto[] }>(
    `/api/integrations/sync-runs/${runId}/work-items?page_size=100`,
  );
  return response.data.items.map(workItem);
}

export async function listIntegrationSyncRunRawRequestRefs(runId: string) {
  const response = await backendRequest<{ items: RawRequestMetadataDto[] }>(
    `/api/integrations/sync-runs/${runId}/raw-request-refs?page_size=100`,
  );
  return response.data.items.map(rawRequestRef);
}

const idempotencyKey = (operation: string, id: string) => (
  `frontend:${operation}:${id}:${Date.now()}`
);

export async function createIntegrationSyncManualRun(configId: string, reason: string, dates?: [string, string], offsite?: { store: string; revisit: boolean }) {
  if (offsite && (!dates || !offsite.store.trim())) throw new Error("请选择店铺及完整账期");
  const action = dates ? "backfill" : "run";
  const response = await backendRequest<SyncRunCreatedDto>(
    `/api/integrations/sync-configs/${configId}/${action}`,
    {
      method: "POST",
      body: JSON.stringify({
        reason,
        ...(offsite && dates ? {
          offsite_store: offsite.store.trim(), revisit: offsite.revisit,
          window_start: dates[0] + "T00:00:00Z", window_end: dates[1] + "T23:59:59Z",
        } : dates ? adBackfillWindow(dates) : {}),
        idempotency_key: idempotencyKey(offsite ? "offsite" : dates ? "ad-backfill" : "manual-run", configId),
      }),
    },
  );
  return response.data;
}

export async function retryIntegrationSyncRun(runId: string, reason: string) {
  const response = await backendRequest<SyncRunCreatedDto>(
    `/api/integrations/sync-runs/${runId}/retry`,
    {
      method: "POST",
      body: JSON.stringify({
        reason,
        idempotency_key: idempotencyKey("retry-run", runId),
      }),
    },
  );
  return response.data;
}

export async function updateIntegrationSyncConfig(
  configId: string,
  payload: SyncConfigUpdatePayload,
) {
  const response = await backendRequest<ConfigDto>(
    `/api/integrations/sync-configs/${configId}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    },
  );
  return response.data;
}

export interface RefundMartPendingDay {
  source_account_ref: string;
  business_date: string;
  run_id: string;
}

export async function listRefundMartPendingDays(): Promise<RefundMartPendingDay[]> {
  const response = await backendRequest<{ items: RefundMartPendingDay[] }>(
    "/api/integrations/sync-tasks/refund-mart-pending",
  );
  return response.data.items;
}
