import { runWithoutBackendRequestBusy } from "@/shared/network/backendRequestBusy";
import { useEffect, useState } from "react";
import { backendRequest } from "@/api/backendApi";
import type { AdsCampaign, CampaignDetailTab, CampaignFilters } from "./adsCampaignTypes";

interface Page<T> {
  items: T[];
  total: number;
  summary: Partial<AdsCampaign>;
  facets: Record<"account" | "owner" | "status" | "type", Record<string, number>>;
}
interface Meta {
  coverage: "complete" | "partial";
  itemRollup: boolean;
  asOf: string | null;
}

export function campaignQuery(filters: CampaignFilters) {
  if (!filters.dateRange) return "";
  const [start_date, end_date] = filters.dateRange;
  const params = new URLSearchParams({
    start_date, end_date, search: filters.searchField, keyword: filters.keyword,
  });
  filters.accounts.forEach(x => params.append("account", x));
  filters.owners?.forEach(x => params.append("owner", x));
  filters.adTypes.forEach(x => params.append("ad_type", x));
  filters.statuses.forEach(x => params.append("status", x));
  return "/api/ads/campaigns?" + params;
}

export function detailQuery(row: AdsCampaign | undefined, tab: CampaignDetailTab,
  range: [string, string] | undefined, search: string, keyword: string) {
  if (!row || !range || !row.campaignId || !row.sourceAccount || !row.storeId ||
      !row.advertiserId || tab === "placements" || tab === "negatives" ||
      (tab === "searchTerms" && row.type !== "SP")) return "";
  if (tab !== "adGroups" && tab !== "adItems") return "";
  const params = new URLSearchParams({
    source_account_ref: row.sourceAccount, store_id: row.storeId, advertiser_id: row.advertiserId,
    ad_type: row.type, start_date: range[0], end_date: range[1],
    search: search === "id" ? "entityId" : "name", keyword,
  });
  return "/api/ads/campaigns/" + encodeURIComponent(row.campaignId) + "/" + tab + "?" + params;
}

interface Result<T> {
  path: string;
  data?: Page<T>;
  meta?: Meta;
  error?: string;
  warning?: string;
}

// Overview returns one sorted page and full filtered totals. Details are scoped to one campaign.
// Never mix two snapshots, or display the previous advertiser while switching.
export function useDeliveryRead<T extends {id: string}>(path: string) {
  const [result, setResult] = useState<Result<T>>({path: ""});
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    const {signal} = controller;
    let timeout = setTimeout(() => controller.abort(), 18000);
    let disposed = false;
    async function read() {
      if (path.startsWith("/api/ads/campaigns?")) {
        // Fetch one consistent page including its owner facets. Retry without the
        // optional owner join only on a source error and never broaden a filter.
        try {
          const {data,meta}=await backendRequest<Page<T>,Meta>(path,{signal});
          if (!signal.aborted) setResult({path,data,meta});
        } catch (error) {
          const status=(error as {status?:number})?.status;
          if (signal.aborted || status !== 503 ||
            new URLSearchParams(path.split("?")[1]).has("owner")) throw error;
          clearTimeout(timeout);
          timeout = setTimeout(() => controller.abort(), 16000);
          const {data,meta}=await runWithoutBackendRequestBusy(() =>
            backendRequest<Page<T>,Meta>(path + "&include_owners=false",{signal}));
          if (!signal.aborted) setResult({path,data,meta,warning:"负责人查询超时或失败，活动数据已保留"});
        }
        return;
      }
      const items: T[] = [];
      const ids = new Set<string>();
      let version: string | undefined;
      for (let page = 1; !signal.aborted; page++) {
        const {data, meta} = await backendRequest<Page<T>, Meta>(
          path + "&page_size=6000&page=" + page, {signal},
        );
        if (signal.aborted) return;
        const nextVersion = JSON.stringify([meta, data.summary, data.total]);
        if (version && version !== nextVersion) throw Error("changed");
        version = nextVersion;
        for (const row of data.items) {
          if (ids.has(row.id)) throw Error("duplicate");
          ids.add(row.id);
          items.push(row);
        }
        if (items.length === data.total) {
          setResult({path, data: {...data, items}, meta});
          return;
        }
        if (!data.items.length || items.length > data.total || page >= 200) throw Error("size");
      }
    }
    // Avoid submitting the abandoned StrictMode mount to the database.
    void Promise.resolve().then(() => disposed ? undefined : read()).catch(() => {
      if (disposed) return;
      setResult({path,error:signal.aborted ? "广告查询超时，请重试或缩短日期范围" :
        "广告查询失败，请检查权限或缩小日期范围后重试"});
    }).finally(() => clearTimeout(timeout));
    return () => { disposed=true; clearTimeout(timeout); controller.abort(); };
  }, [path]);
  const current = result.path === path ? result : undefined;
  const data = current?.data;
  return {
    data,
    loading: Boolean(path && !current),
    notice: current?.error || current?.warning || (current?.meta?.coverage === "partial"
      ? current.meta.itemRollup ? "按已发布商品日报汇总，店铺待确认的账号仅按广告主统计"
        : "仅展示已发布的商品日报，最近日期可能有延迟" : ""),
    empty: !path ? "该维度暂无已核实的数据来源" : current?.error ||
      (current?.meta?.coverage === "partial" ? "尚未同步完整数据" : "暂无匹配数据"),
  };
}
