import { BackendRequestError } from "@/api/backendApi";
import { fetchShopifyProducts, fetchWooProducts, type WooCatalog } from "./wooCommerceProductsApi";

export type Platform = "all" | "WooCommerce" | "Shopify";
export type SiteCatalog = WooCatalog & { warning?: string };

type Reader = typeof fetchWooProducts;

// Interleave both sorted streams until one is exhausted. A page can then
// straddle two backend pages, so never zip two equal-numbered pages.
export function platformOffsets(offset: number, woo: number, shop: number) {
  const pairs = Math.min(woo, shop, Math.floor(offset / 2));
  const tail = offset - pairs * 2;
  const left = pairs + Math.min(woo - pairs, tail);
  return [left, Math.min(shop, offset - left)];
}

export async function fetchSiteCatalog(platform: Platform, query: URLSearchParams, signal: AbortSignal): Promise<SiteCatalog> {
  if (platform === "WooCommerce") return fetchWooProducts(query, signal);
  const brands = query.getAll("brand");
  const unsupported = (brands.length && !brands.includes("LYLHZRMDGC")) || query.has("link_status");
  const shopQuery = new URLSearchParams(query);
  shopQuery.delete("brand");
  const wooOnlyStatus = ["pending", "private"].includes(query.get("status") ?? "");
  if (wooOnlyStatus) shopQuery.set("status", "all");
  const shopReader: Reader = async (params, abort) => {
    const data = await fetchShopifyProducts(params, abort);
    return { ...data, brands: ["LYLHZRMDGC"], ...(wooOnlyStatus ? { items: [], total: 0 } : {}) };
  };
  if (platform === "Shopify") return shopReader(shopQuery, signal);
  if (unsupported) return fetchWooProducts(query, signal);
  const size = Number(query.get("page_size"));
  const start = (Number(query.get("page")) - 1) * size;
  const initial = Math.floor(start / (2 * size)) + 1;
  function stream(reader: Reader, params: URLSearchParams) {
    const cache = new Map<number, Promise<WooCatalog>>();
    function get(page: number) {
      const existing = cache.get(page);
      if (existing) return existing;
      const q = new URLSearchParams(params);
      q.set("page", String(page));
      const promise = reader(q, signal);
      cache.set(page, promise);
      return promise;
    }
    async function slice(from: number, to: number) {
      if (from >= to) return [];
      const first = Math.floor(from / size) + 1;
      const last = Math.ceil(to / size);
      const pages = await Promise.all(first === last ? [get(first)] : [get(first),get(last)]);
      return pages.flatMap(p => p.items).slice(from % size, from % size + to - from);
    }
    return { get, slice };
  }
  const woo = stream(fetchWooProducts, query);
  const shop = stream(shopReader, shopQuery);
  const [a,b] = await Promise.allSettled([woo.get(initial),shop.get(initial)]);
  const fallback = async (other: typeof woo, name: string, reason: unknown) => {
    const data = await other.get(Number(query.get("page")));
    const denied = reason instanceof BackendRequestError && reason.status === 403;
    return {...data, warning: denied ? undefined : name + " 读取失败，当前仅展示另一平台的数据"};
  };
  if (a.status === "rejected" && b.status === "rejected") throw a.reason;
  if (a.status === "rejected") return fallback(shop,"WooCommerce",a.reason);
  if (b.status === "rejected") return fallback(woo,"Shopify",b.reason);
  const w = a.value, s = b.value;
  const [wi,si] = platformOffsets(start,w.total,s.total);
  const [we,se] = platformOffsets(start+size,w.total,s.total);
  const [wr,sr] = await Promise.allSettled([woo.slice(wi,we),shop.slice(si,se)]);
  if (wr.status === "rejected") return fallback(shop,"WooCommerce",wr.reason);
  if (sr.status === "rejected") return fallback(woo,"Shopify",sr.reason);
  const items = [];
  for (let i=start; i<Math.min(start+size,w.total+s.total); i++) {
    const [x,y] = platformOffsets(i,w.total,s.total);
    const row = x < w.total && (x <= y || y === s.total) ? wr.value[x-wi] : sr.value[y-si];
    if (row) items.push(row);
  }
  const summary = {...w.summary};
  for (const [key,count] of Object.entries(s.summary)) summary[key] = (summary[key] ?? 0) + count;
  return {items, total:w.total+s.total, summary, stores:w.stores, brands:[...new Set([...w.brands,...s.brands])]};
}
