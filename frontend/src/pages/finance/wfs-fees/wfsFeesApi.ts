/**
 * WFS 费用明细接口层（/api/finance/wfs-fees）。金额后端给字符串（我方视角：正 = Walmart 付我们，负 = 扣费），
 * 这里转数字只用来显示和合计；写操作全部走接口。店铺代码 / 账单期从沃尔玛账单接口取（回款对账已有）。
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { backendRequest, BackendRequestError } from "@/api/backendApi";

const BASE = "/api/finance/wfs-fees";
export const ROOT_KEY = ["finance-wfs-fees"] as const;
export const MAX_UPLOAD_BYTES = 16 * 1024 * 1024;

export type FeeSource = "settlement" | "storage" | "inbound";
export type Attribution = "matched" | "unmatched" | "allocated" | "allocated_check" | "unallocated" | "company";

export interface ApiFeeType { code: string; name: string; source: FeeSource }
export interface ApiLine {
  report_amount_usd: string; edit_version: number; edited: boolean; edit_conflict: boolean;
  id: string; store_id: string; fee_source: FeeSource; fee_type: string; reason_code: string; detail: string; source_ref: string;
  transaction_date: string; date_charged: string; period_start: string | null; period_end: string | null;
  report_key: string | null; report_date: string | null; bill_match: string; po_number: string; customer_order_no: string | null; partner_id: string;
  gtin: string; item_id: string; msku: string; local_sku: string; quantity: string | null; amount_usd: string;
  original_amount: string | null; discount_savings: string | null; attribution: Attribution; allocation_basis: string;
  parent_line_id: string | null; missing_since: string | null; superseded_by_file_id?: string | null; raw_file_id: string; adjusted: boolean; children: ApiLine[];
}
export interface ApiLineList { items: ApiLine[]; total: number; page: number; page_size: number }
export interface ApiSummaryRow { store_id: string; report_key: string | null; report_date: string | null; fee_type: string; rows: number; amount_usd: string }
export interface ApiAttributionTotal { attribution: Attribution; rows: number; amount_usd: string }
export interface ApiSummary { items: ApiSummaryRow[]; total_amount_usd: string; total_quantity: string; by_attribution?: ApiAttributionTotal[] }
export interface ApiCheck {
  store_id: string; report_key: string; fee_type: string; report_date: string | null; lingxing_amount: string | null; lingxing_rows: number;
  report_amount: string | null; report_rows: number; status: "ok" | "diff" | "lx_only" | "report_only";
  verified_reason: string | null; verified_by: string | null; verified_at: string | null; refreshed_at: string;
}
export interface ApiFile {
  id: string; store_id: string; fee_source: FeeSource; origin: string; file_name: string; period_start: string | null; period_end: string | null;
  declared_total: string | null; row_count: number; rows_new: number; rows_duplicate: number; status: "parsed" | "rejected" | "empty";
  reject_reason: string | null; actor: string; created_at: string;
}
export interface ApiImport {
  file_id: string; file_name: string; store_id: string; fee_source: FeeSource; period_start: string | null; period_end: string | null;
  status: "parsed" | "rejected" | "empty"; rows_parsed: number; rows_new: number; rows_duplicate: number; duplicate_of_file: boolean;
  reject_reason: string | null; warnings: string[]; needs_store: boolean;
}
export interface ApiBillPeriod { storage_start_date?: string | null; storage_end_date?: string | null; store_id: string; store_code: string; store_name: string | null; report_key: string | null; report_date: string | null; period_start_date: string | null; period_end_date: string | null }

export interface LineFilter {
  store_id?: string; report_key?: string; fee_type?: string; fee_source?: string; attribution?: string; split?: string;
  unassigned?: boolean; date_from?: string; date_to?: string; q?: string; include_missing?: boolean; page: number; page_size: number;
}
/** 归属筛选按三档传给后端（逗号分隔多个细分码） */
export const attributionParam = (groups: AttributionGroup[]) => (groups.length ? groups.flatMap((g) => ATTRIBUTION_GROUP_CODES[g]).join(",") : undefined);

const qs = (params: object) => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params as Record<string, unknown>)) if (value !== undefined && value !== "" && value !== null) search.set(key, String(value));
  const text = search.toString();
  return text ? `?${text}` : "";
};

export const num = (value: string | null | undefined) => (value == null || value === "" ? null : Number(value));

export const SOURCE_TEXT: Record<FeeSource, string> = { settlement: "结算报表", storage: "仓储费报表", inbound: "入库运输报告" };
/** 页面上归属只分三档（Rocky 11-13：不要那么复杂）；细分原因放「依据」列。 */
export type AttributionGroup = "done" | "todo" | "company";
export const ATTRIBUTION_GROUP: Record<Attribution, AttributionGroup> = {
  matched: "done", allocated: "done", allocated_check: "todo", unmatched: "todo", unallocated: "todo", company: "company",
};
export const SPLIT_TEXT: Record<"yes" | "no", string> = { yes: "有分摊", no: "无分摊" };
export const ATTRIBUTION_GROUP_TEXT: Record<AttributionGroup, string> = { done: "已到商品", todo: "待处理", company: "记公司" };
export const ATTRIBUTION_GROUP_CODES: Record<AttributionGroup, Attribution[]> = {
  done: ["matched", "allocated"], todo: ["unmatched", "unallocated", "allocated_check"], company: ["company"],
};
/** 细分原因（依据列 / 导出用） */
export const ATTRIBUTION_TEXT: Record<Attribution, string> = {
  matched: "条码对上商品", unmatched: "条码对不上商品", allocated: "按规则分摊", allocated_check: "已分摊，基数待核", unallocated: "等货件明细，未分摊", company: "记公司",
};
export const CHECK_TEXT: Record<ApiCheck["status"], string> = { ok: "一致", diff: "不一致", lx_only: "报表缺", report_only: "领星缺" };

export function useFeeTypes() {
  return useQuery({ queryKey: [...ROOT_KEY, "types"], queryFn: async () => (await backendRequest<ApiFeeType[]>(`${BASE}/fee-types`)).data, staleTime: 3_600_000, retry: false });
}
export function useLines(filter: LineFilter, enabled = true) {
  return useQuery({ enabled, queryKey: [...ROOT_KEY, "lines", filter], queryFn: async () => (await backendRequest<ApiLineList>(`${BASE}/lines${qs(filter)}`)).data, retry: false, placeholderData: (previous) => previous });
}
/** 合计和明细同一套筛选（复审 P2-7），只是不分页。 */
export function useSummary(filter: LineFilter, enabled = true) {
  const params = { ...filter, page: undefined, page_size: undefined };
  return useQuery({ enabled, queryKey: [...ROOT_KEY, "summary", params], queryFn: async () => (await backendRequest<ApiSummary>(`${BASE}/summary${qs(params)}`)).data, retry: false });
}
export function useChecks(filter: { store_id?: string; report_key?: string }) {
  return useQuery({ queryKey: [...ROOT_KEY, "checks", filter], queryFn: async () => (await backendRequest<{ items: ApiCheck[] }>(`${BASE}/checks${qs({ ...filter, only_problem: true })}`)).data.items, retry: false });
}
export function useFiles(enabled: boolean) {
  return useQuery({ queryKey: [...ROOT_KEY, "files"], queryFn: async () => (await backendRequest<{ items: ApiFile[] }>(`${BASE}/files`)).data.items, enabled, retry: false });
}
/** 店铺代码和账单期来自领星同步的沃尔玛账单（本模块自己的接口，同一个查看权限）。 */
export function useBillPeriods() {
  return useQuery({
    queryKey: [...ROOT_KEY, "bill-periods"],
    queryFn: async () => (await backendRequest<{ items: ApiBillPeriod[] }>(`${BASE}/periods`)).data.items,
    retry: false, staleTime: 600_000,
  });
}
export function useWfsRefresh() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: ROOT_KEY });
}

const post = async <T,>(path: string, body?: unknown) =>
  (await backendRequest<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) })).data;

export async function uploadReport(file: File, options: { storeId?: string; periodStart?: string; periodEnd?: string }): Promise<ApiImport[]> {
  const headers: Record<string, string> = { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) };
  if (options.storeId) headers["X-Store-Id"] = options.storeId;
  if (options.periodStart) headers["X-Period-Start"] = options.periodStart;
  if (options.periodEnd) headers["X-Period-End"] = options.periodEnd;
  // CSV 返回一条；卖家后台下载的 ZIP 按里面每个 CSV 各一条
  return (await backendRequest<{ items: ApiImport[] }>(`${BASE}/imports`, { method: "POST", body: file, headers })).data.items;
}
export const adjustLine = (lineId: string, body: { kind: "realloc" | "company"; reason: string; payload?: Record<string, unknown> }) =>
  post<ApiLine>(`${BASE}/lines/${lineId}/adjust`, body);
export const verifyCheck = (check: Pick<ApiCheck, "store_id" | "report_key" | "fee_type">, reason: string) =>
  post<ApiCheck>(`${BASE}/checks/verify`, { ...check, reason });

// ---------------------------------------------------------------- 自动拉取（WF-2）

export type ReportType = "SETTLEMENT" | "WFS_STORAGE_FEE" | "REVIEW_ACCELERATOR";
export type JobStatus = "queued" | "submitted" | "imported" | "empty" | "failed" | "pii_blocked";
export interface ApiTypeCount { report_type: ReportType; count: number }
export interface ApiReportSyncStatus {
  enabled: boolean; schedule_enabled: boolean; stores: string[]; planned: ApiTypeCount[]; skipped_today: ApiTypeCount[]; unfinished: number; running: boolean;
  last_run: { run_id: string; status: string; trigger_type: string; queued_at: string | null; finished_at: string | null; error_code: string | null; error_message: string | null } | null;
  active_jobs: number; failed_7d: number; not_ready: { store_code: string; error_code: string; since: string }[]; started?: boolean;
}
export interface ApiReportJob {
  id: string; store_code: string; report_type: ReportType; period_start: string; period_end: string; origin: string; requested_by: string; requested_by_name?: string | null;
  status: JobStatus; walmart_status: string | null; error_code: string | null; warnings: string[]; file_count: number;
  created_at: string; updated_at: string; finished_at: string | null;
}
export interface JobFilter { store_code?: string; report_type?: string; status?: string; page: number; page_size: number }

export const REPORT_TYPE_TEXT: Record<ReportType, string> = { SETTLEMENT: "结算报表", WFS_STORAGE_FEE: "仓储费报表", REVIEW_ACCELERATOR: "评价加速器" };
export const JOB_STATUS_TEXT: Record<JobStatus, string> = {
  queued: "排队中", submitted: "等沃尔玛生成", imported: "已导入", empty: "空报告", failed: "失败", pii_blocked: "个人信息拦下",
};
/** 拉取记录里常见的错误码（没列到的照原文显示） */
export const JOB_ERROR_TEXT: Record<string, string> = {
  WFS_REPORT_PAUSED: "已暂停：任务中心关了或这家店不在白名单",
  WFS_STORAGE_DAYS_MISMATCH: "仓储费报表天数和账期对不上，没导入，要人看",
  WFS_REPORT_PII_BLOCKED: "报表里疑似有个人信息列，没导入，要人看",
  WFS_REPORT_NOT_GENERATED: "沃尔玛报表生成超时",
  WFS_REPORT_WALMART_ERROR: "沃尔玛生成报表出错",
  WFS_REPORT_TOO_LARGE: "报表超过通道体积上限，请查看拉取记录",
  WFS_REPORT_IMPORT_REJECTED: "报表导入被拒收（原因见提示）",
  WFS_REPORT_SUBMIT_EXHAUSTED: "下单连续失败，已停",
  WFS_REPORT_RATE_LIMITED: "沃尔玛限流，自动顺延",
};
export const jobErrorText = (code: string | null) => {
  if (!code) return "";
  if (JOB_ERROR_TEXT[code]) return JOB_ERROR_TEXT[code];
  if (code.startsWith("WFS_REPORT_ROUTE_")) return "店铺子服务器线路未就绪（每 15 分钟自动重试，不计失败）";
  return code;
};
const REPORT_SYNC = `${BASE}/report-sync`;
export function useReportSync() {
  // 拿不到（没权限等）不重试、不再轮询
  return useQuery({
    queryKey: [...ROOT_KEY, "report-sync"],
    queryFn: async () => (await backendRequest<ApiReportSyncStatus>(REPORT_SYNC)).data,
    retry: false,
    refetchInterval: (query) => (query.state.error ? false : 30_000),
  });
}
export function useReportJobs(filter: JobFilter, enabled: boolean) {
  return useQuery({
    queryKey: [...ROOT_KEY, "report-jobs", filter],
    queryFn: async () => (await backendRequest<{ items: ApiReportJob[]; total: number; page: number; page_size: number }>(`${REPORT_SYNC}/jobs${qs(filter)}`)).data,
    enabled, retry: false, placeholderData: (previous) => previous,
  });
}
export const startReportSync = () => post<ApiReportSyncStatus>(REPORT_SYNC);
export const reportTypeTotal = (items: ApiTypeCount[]) => items.reduce((sum, c) => sum + c.count, 0);
/** 按钮为什么不能点（null = 能点） */
export function pullBlockedReason(status: ApiReportSyncStatus | undefined): string | null {
  if (!status) return "正在读取拉取状态";
  if (!status.enabled) return "任务中心「沃尔玛 WFS 费用报表自动拉取」还没打开";
  if (!status.stores.length) return "没有能拉的店（白名单 / 店铺子服务器没配好）";
  if (status.running) return "正在拉取，稍等";
  // 没有新排的、但还有未完成的任务：照样能点，用来推进它们（终审 P1）
  if (!status.planned.length && !status.unfinished) return `现在没有要新拉的报表，也没有未完成的任务（今天已排过 ${reportTypeTotal(status.skipped_today)} 份；仓储费没有待补的结算账期）`;
  return null;
}


const CODE_TEXT: Record<string, string> = {
  DATA_SCOPE_DENIED: "来源或店铺不在授权范围内，请联系管理员核对 primary 来源和店铺权限。",
  WFS_APPROVAL_REQUIRED: "撤销须有独立审批凭据，该操作暂未开放。",
  WFS_HANDLER_CONFLICT: "您经办过该账期，请交由其他审核人处理。",
  SAME_REVIEWER: "初审和终审必须由不同人员完成。",
  STALE_VERSION: "预览已过期，请重新打开费用核对后再提交。",
  SOURCE_INCOMPLETE: "请先补齐账单和报表并确认归期。",
  MONTH_CLOSED: "本月已结账，无法修改。",
  NO_CHANGE: "调整后金额与当前金额相同。",
  ALLOCATION_PENDING: "分摊金额无法守恒，请先核实。",
  REVIEWED_LOCKED: "该账期已审核，金额和归属已锁定。撤审暂未开放。",
  EDIT_LOCKED: "该费用已有金额编辑，归属已锁定。撤销暂未开放。",
  WFS_REPORT_TASK_DISABLED: "任务中心「沃尔玛 WFS 费用报表自动拉取」还没打开，请找管理员",
  WFS_REPORT_NO_STORES: "没有能拉的店（白名单 / 店铺子服务器没配好），请找管理员",
  WFS_REPORT_NOTHING_TO_PULL: "现在没有要新拉的报表，也没有未完成的任务（结算报表今天已排过；仓储费没有待补的结算账期）",
  WFS_REPORT_DISPATCH_UNAVAILABLE: "任务队列暂时不可用，请稍后再试",
  WFS_FEE_STORE_MISMATCH: "文件里的 Partner ID 和选的店铺不一致",
  WFS_FEE_LINE_NOT_FOUND: "这笔费用不存在，或者它是分摊子行（请调整原行）",
  WFS_FEE_REASON_REQUIRED: "要写原因",
  WFS_FEE_SHARES_REQUIRED: "要给出分到哪些商品、各多少",
  WFS_FEE_SHARES_SUM: "分摊合计和原行金额不相等",
  WFS_FEE_CHECK_NOT_FOUND: "没有这条核对记录",
  WFS_FEE_STORAGE_NOT_CONFIGURED: "原件存储目录没有配置，请联系管理员",
  WFS_FEE_UPLOAD_TOO_LARGE: "文件超过 16MB",
  WFS_FEE_EMPTY_UPLOAD: "文件是空的",
};
export function wfsErrorText(error: unknown): string {
  if (!(error instanceof BackendRequestError)) return "操作失败，请稍后重试";
  if (error.code && CODE_TEXT[error.code]) return CODE_TEXT[error.code];
  if (error.status === 401) return "登录已过期，请重新登录";
  if (error.status === 403) return "没有这个操作的权限（导入 / 调整 / 同步分开授权）";
  if (error.status === 413) return "文件超过 16MB";
  if (error.status === 422) return "填写的内容不符合要求，请检查后再提交";
  return "操作失败，请稍后重试";
}
export const isForbidden = (error: unknown) => error instanceof BackendRequestError && error.status === 403;

/** Reason Code 中文（按 2026-10 报表里出现过的；没列到的照原文显示）。分号前是退货原因、分号后 Standard 是标准处理。 */
const REASON_TEXT: Record<string, string> = {
  Standard: "标准", Parcel: "包裹", LTL: "零担", Store: "门店", UnplannedBag: "未计划装袋",
  StorageFeeDispute: "仓储费争议", InboundTransportationShippingRefund: "入库运费多收退款", LostReturnAdjustment: "退货丢失调整",
  ProductDimensionsAdjustment: "商品尺寸调整", InboundQuantityDispute: "入库数量争议", WalmartFaultReturnRestocked: "沃尔玛责任退货重上架",
  FoundReturnAdjustment: "退货找回调整",
  "No Longer Wanted": "不想要了", "Not as described/pictured": "与描述 / 图片不符", "Defective/Broken": "有缺陷 / 损坏",
  "Difficult to setup/not compatible": "难安装 / 不兼容", "Bought Somewhere Else": "在别处买了", "Missing parts or instructions": "缺配件或说明书",
  "Too big/large/loose": "太大 / 太松", "Too small/short/tight": "太小 / 太紧", "Received different size than ordered": "收到的尺寸不对",
};
export const reasonText = (code: string) => code.split(";").map((part) => REASON_TEXT[part.trim()] ?? part.trim()).filter(Boolean).join("；");

/** 说明（Detail）里的固定英文短语 → 中文；数字、单号原样保留。按 2026-10 报表里出现过的写，没列到的照原文。 */
const DETAIL_PHRASES: [RegExp, string][] = [
  [/Item price \(recharged\)/gi, "商品价（再次扣回）"], [/fulfillment fee \(reimbursed\)/gi, "配送费（退回）"], [/referral fee \(reimbursed\)/gi, "佣金（退回）"],
  [/Item Price/g, "商品价"], [/Fulfillment Fee/gi, "配送费"], [/Commission Discount/g, "佣金折扣"], [/Commission/g, "佣金"],
  [/Partner payable amount/g, "应付卖家金额"], [/Removal Order\s*:/g, "移除单："], [/Completed On\s*:/g, "完成于："],
  [/Refunded on:/g, "退款日："], [/Proc Date:/g, "处理日："], [/Delivered on:/g, "送达日："],
  [/Fee Recalculation until/g, "费用重算至"], [/Original Fees/g, "原费用"], [/less Recalculated Fees/g, "减 重算后费用"], [/less Prior Discount/g, "减 之前折扣"],
  [/Unit Price/g, "单价"], [/Refund for/g, "退款：货件"], [/overcharge/g, "多收"], [/RMA:/g, "退货单："],
];
export const detailText = (detail: string) => DETAIL_PHRASES.reduce((text, [pattern, zh]) => text.replace(pattern, zh), detail);
