/**
 * 销售 → 评价加速器接口层（/api/sales/review-accelerator，Rocky 2026-12-14）。只读；导出要单独的导出权限。
 * 金额后端给字符串（美元）。
 */
import { useQuery } from "@tanstack/react-query";
import dayjs from "dayjs";
import { backendDownload, backendRequest, BackendRequestError } from "@/api/backendApi";

const BASE = "/api/sales/review-accelerator";
export const RA_ROOT_KEY = ["sales-review-accelerator"] as const;
export const RA_VIEW = "page:sales:review-accelerator:view";
export const RA_EXPORT = "action:sales:review-accelerator:export";

export interface RaFilter {
  start: string;
  end: string;
  storeIds: string[];
  owner?: string;
  status?: string;
  skuOrItem?: string;
}
export interface RaPagedFilter extends RaFilter { page: number; pageSize: number }

export interface ApiRaRow {
  snapshot_date: string; store_id: string; store_name: string | null; item_id: string; matched: boolean;
  msku: string | null; local_sku: string | null; product_name: string | null; owner: string | null;
  status: string | null; enrolled_at: string | null; reviews_collected: number | null; price_usd: string | null;
}
export interface ApiRaList { page: number; page_size: number; total: number; rows: ApiRaRow[] }
export interface ApiRaSummary {
  latest_snapshot_date: string | null; enrolled_items: number; week_new_reviews: number;
  month: string; month_new_reviews: number; month_fee_usd: string;
}
export interface ApiRaOptions { stores: { store_id: string; store_name: string | null }[]; statuses: string[] }

/** 默认：最近 8 周（含今天） */
export const defaultRaFilter = (today = dayjs()): RaFilter => ({
  start: today.subtract(55, "day").format("YYYY-MM-DD"),
  end: today.format("YYYY-MM-DD"),
  storeIds: [],
});

export function raQuery(filter: RaFilter | RaPagedFilter, paged = true): string {
  const search = new URLSearchParams();
  search.set("start", filter.start);
  search.set("end", filter.end);
  for (const id of filter.storeIds) search.append("store_id", id);
  if (filter.owner?.trim()) search.set("owner", filter.owner.trim());
  if (filter.status) search.set("status", filter.status);
  if (filter.skuOrItem?.trim()) search.set("sku_or_item", filter.skuOrItem.trim());
  if (paged && "page" in filter) {
    search.set("page", String(filter.page));
    search.set("page_size", String(filter.pageSize));
  }
  return `?${search.toString()}`;
}

export function useRaItems(filter: RaPagedFilter) {
  return useQuery({
    queryKey: [...RA_ROOT_KEY, "items", filter],
    queryFn: async () => (await backendRequest<ApiRaList>(`${BASE}/items${raQuery(filter)}`)).data,
    retry: false,
  });
}

export function useRaSummary(filter: RaFilter) {
  return useQuery({
    queryKey: [...RA_ROOT_KEY, "summary", filter],
    queryFn: async () => (await backendRequest<ApiRaSummary>(`${BASE}/summary${raQuery(filter, false)}`)).data,
    retry: false,
  });
}

export function useRaOptions() {
  return useQuery({
    queryKey: [...RA_ROOT_KEY, "options"],
    queryFn: async () => (await backendRequest<ApiRaOptions>(`${BASE}/options`)).data,
    staleTime: 300_000,
    retry: false,
  });
}

export const exportRaItems = (filter: RaFilter) =>
  backendDownload(`${BASE}/items/export${raQuery(filter, false)}`, "评价加速器.xlsx");

export const STATUS_TEXT: Record<string, string> = {
  ENROLLED: "报名中",
  COMPLETED: "已完成",
  EXPIRED: "已过期",
  UNENROLLED: "已退出",
  CANCELLED: "已取消",
};
export const statusText = (value: string | null | undefined) => (value ? STATUS_TEXT[value] ?? value : "—");

const CODE_TEXT: Record<string, string> = {
  REVIEW_ACC_RANGE_INVALID: "日期区间不合格：结束日期不能早于开始日期，区间不超过 3 年",
  REVIEW_ACC_PAGE_INVALID: "分页参数不合格",
  REVIEW_ACC_STORE_INVALID: "店铺参数不合格",
};

export function raErrorText(error: unknown): string {
  if (!(error instanceof BackendRequestError)) return "加载失败，请稍后重试";
  if (error.code && CODE_TEXT[error.code]) return CODE_TEXT[error.code];
  if (error.status === 401) return "登录已过期，请重新登录";
  if (error.status === 403) return "没有权限：评价加速器页面暂时只开放给超级管理员";
  return "加载失败，请稍后重试";
}
