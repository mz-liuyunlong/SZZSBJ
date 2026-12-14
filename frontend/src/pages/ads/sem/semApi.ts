/**
 * 广告 → SEM 接口层（/api/ads/sem，PR-SEM-1 后端）。只读，暂时只给超管（Rocky 2026-12-01）。
 * 金额后端给字符串；人民币换不了的月份金额为 null（页面显示「—」并提示缺汇率的月份）。
 * 账单扣费 / 返还以沃尔玛账单为准；接口扣费 / 返还只用于核对。返还是公司收入，不分摊到产品。
 */
import { useQuery } from "@tanstack/react-query";
import dayjs from "dayjs";
import { backendDownload, backendRequest, BackendRequestError } from "@/api/backendApi";

const BASE = "/api/ads/sem";
export const SEM_ROOT_KEY = ["ads-sem"] as const;
/** 导出权限：每页单独一个（Rocky 2026-12-14）；现在 SEM 页面只有超管能看，所以实际也只有超管能导 */
export const SEM_CAMPAIGNS_EXPORT = "action:ads:sem-campaigns:export";
export const SEM_BILLING_EXPORT = "action:ads:sem-billing:export";

export type Granularity = "day" | "week" | "month" | "year";
export type Currency = "USD" | "CNY";

export const GRANULARITY_TEXT: Record<Granularity, string> = { day: "按日", week: "按周", month: "按月", year: "按年" };
export const CURRENCY_TEXT: Record<Currency, string> = { USD: "美元", CNY: "人民币" };

export interface SemBaseFilter {
  granularity: Granularity;
  start: string;
  end: string;
  currency: Currency;
  storeIds: string[];
}
export interface SemCampaignFilter extends SemBaseFilter {
  campaign?: string;
  skuOrItem?: string;
  owner?: string;
  page: number;
  pageSize: number;
}

export interface ApiBillingRow {
  period: string; store_id: string; store_name: string | null;
  bill_charge: string | null; bill_refund: string | null; bill_net: string | null;
  api_charge: string | null; api_refund: string | null; charge_diff: string | null; refund_diff: string | null;
}
export interface ApiBillingList {
  granularity: Granularity; currency: Currency; start: string; end: string;
  rows: ApiBillingRow[]; totals: ApiBillingRow | null; fx_missing_months: string[];
}
export interface ApiMetrics { impressions: number; clicks: number; ctr: string | null; ad_spend: string | null; sales: string | null; roas: string | null }
/**
 * 一行 = 时间 × 店铺 × 广告活动 × 一个商品 ID（Rocky 2026-12-14）。商品信息按「店铺 + 商品 ID」取自 Listing 管理；
 * matched = false：Listing 里对不上，msku 是报表自带的 SKU，品名、负责人显示「未匹配」。
 */
export interface ApiCampaignRow {
  period: string; store_id: string; store_name: string | null; campaign_id: string; campaign_name: string | null;
  item_id: string; matched: boolean; msku: string | null; local_sku: string | null; product_name: string | null; owner: string | null;
  metrics: ApiMetrics;
}
export interface ApiCampaignList {
  granularity: Granularity; currency: Currency; start: string; end: string; page: number; page_size: number;
  total: number; totals: ApiMetrics; rows: ApiCampaignRow[]; fx_missing_months: string[];
}
export interface ApiStore { store_id: string; store_name: string | null }
export interface ApiFreshness { latest_report_date: string | null; latest_invoice_date: string | null; last_synced_at: string | null }

/** 页面默认：按日、当月 1 日到今天（Rocky 2026-12-01）。 */
export const defaultBaseFilter = (today = dayjs()): SemBaseFilter => ({
  granularity: "day",
  start: today.startOf("month").format("YYYY-MM-DD"),
  end: today.format("YYYY-MM-DD"),
  currency: "USD",
  storeIds: [],
});

/** 查询串：空值不传；店铺可重复（store_id=a&store_id=b）。导出（paged = false）不带分页。 */
export function semQuery(filter: SemBaseFilter | SemCampaignFilter, paged = true): string {
  const search = new URLSearchParams();
  search.set("granularity", filter.granularity);
  search.set("start", filter.start);
  search.set("end", filter.end);
  search.set("currency", filter.currency);
  for (const id of filter.storeIds) search.append("store_id", id);
  if ("page" in filter) {
    if (filter.campaign?.trim()) search.set("campaign", filter.campaign.trim());
    if (filter.skuOrItem?.trim()) search.set("sku_or_item", filter.skuOrItem.trim());
    if (filter.owner?.trim()) search.set("owner", filter.owner.trim());
    if (paged) {
      search.set("page", String(filter.page));
      search.set("page_size", String(filter.pageSize));
    }
  }
  return `?${search.toString()}`;
}

export const num = (value: string | null | undefined): number | null => (value == null || value === "" ? null : Number(value));

/*
 * 不保留上一轮数据占位（PR #383 审核 P2）：换店铺 / 日期 / 币种 / 分页后，新数据回来前表格清空、显示加载中，
 * 不把上一轮的金额当作当前结果展示。
 */
export function useSemBilling(filter: SemBaseFilter) {
  return useQuery({
    queryKey: [...SEM_ROOT_KEY, "billing", filter],
    queryFn: async () => (await backendRequest<ApiBillingList>(`${BASE}/billing${semQuery(filter)}`)).data,
    retry: false,
  });
}

export function useSemCampaigns(filter: SemCampaignFilter) {
  return useQuery({
    queryKey: [...SEM_ROOT_KEY, "campaigns", filter],
    queryFn: async () => (await backendRequest<ApiCampaignList>(`${BASE}/campaigns${semQuery(filter)}`)).data,
    retry: false,
  });
}

/** 导出 Excel：同页面筛选、全部行（后端最多 5 万行）；文件名后端给 */
export const exportSemCampaigns = (filter: SemCampaignFilter) =>
  backendDownload(`${BASE}/campaigns/export${semQuery(filter, false)}`, "SEM广告活动.xlsx");
export const exportSemBilling = (filter: SemBaseFilter) =>
  backendDownload(`${BASE}/billing/export${semQuery(filter, false)}`, "SEM账单.xlsx");

/** 店铺下拉：有 SEM 数据的店（后端从店铺维表取名），不随日期区间变；维表没有的店显示店铺 ID */
export function useSemStores() {
  return useQuery({
    queryKey: [...SEM_ROOT_KEY, "stores"],
    queryFn: async () => (await backendRequest<{ items: ApiStore[] }>(`${BASE}/stores`)).data.items,
    staleTime: 300_000,
    retry: false,
  });
}

export const storeOptions = (items: ApiStore[] | undefined): [string, string][] =>
  (items ?? []).map((s) => [s.store_id, s.store_name ?? `${s.store_id}（店铺维表无此店）`]);

/** 后端点击率是比率（0.0123），PercentCell 要百分数（1.23） */
export const ctrPercent = (value: string | null): number | null => {
  const n = num(value);
  return n == null ? null : n * 100;
};

/** 表格空态文案：加载中 / 有筛选没数据 / 区间里没数据 */
export function emptyCopy(pending: boolean, filtered: boolean, noun: { title: string; filtered: string; empty: string }) {
  if (pending) return { title: "正在加载", text: "正在按当前筛选取数，请稍候" };
  return { title: noun.title, text: filtered ? noun.filtered : noun.empty };
}

export function useSemFreshness() {
  return useQuery({
    queryKey: [...SEM_ROOT_KEY, "freshness"],
    queryFn: async () => (await backendRequest<ApiFreshness>(`${BASE}/freshness`)).data,
    staleTime: 300_000,
    retry: false,
  });
}

const CODE_TEXT: Record<string, string> = {
  SEM_RANGE_INVALID: "日期区间不合格：结束日期不能早于开始日期，区间不超过 3 年",
  SEM_PAGE_INVALID: "分页参数不合格",
  SEM_STORE_INVALID: "店铺参数不合格",
};

export function semErrorText(error: unknown): string {
  if (!(error instanceof BackendRequestError)) return "加载失败，请稍后重试";
  if (error.code && CODE_TEXT[error.code]) return CODE_TEXT[error.code];
  if (error.status === 401) return "登录已过期，请重新登录";
  if (error.status === 403) return "没有权限：SEM 页面暂时只开放给超级管理员";
  return "加载失败，请稍后重试";
}

/** 数据新鲜度提示：从没同步过 → 提示去任务中心；否则写到哪天、效果报表晚约 2 天。 */
export function freshnessText(data: ApiFreshness | undefined): string {
  if (!data) return "";
  if (!data.last_synced_at) return "还没有同步过 SEM 数据：在「数据中心 → 任务中心」里打开「沃尔玛 SEM 广告同步」";
  const parts = [];
  if (data.latest_invoice_date) parts.push(`扣费记录到 ${data.latest_invoice_date}`);
  parts.push(data.latest_report_date ? `效果报表到 ${data.latest_report_date}（约晚 2 天）` : "效果报表还没下载（下一次同步下载）");
  parts.push(`最后同步 ${dayjs(data.last_synced_at).format("YYYY-MM-DD HH:mm")}`);
  return parts.join(" · ");
}

/** 时间列：按日原样；按周写「起始日 起一周」；按月写「YYYY-MM」；按年写「YYYY」。 */
export function periodText(period: string, granularity: Granularity): string {
  if (granularity === "month") return period.slice(0, 7);
  if (granularity === "year") return period.slice(0, 4);
  if (granularity === "week") return `${period} 起一周`;
  return period;
}
