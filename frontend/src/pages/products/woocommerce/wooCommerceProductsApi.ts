import { backendRequest } from "@/api/backendApi";
import type { WooProductRow } from "./wooCommerceProductTypes";

export type WooOption = { value: string; label: string };
export type WooStoreOption = WooOption & { brands: WooOption[]; categories: WooOption[] };
export type WalmartStoreOption = { account: string; storeId: string; label: string };
export type BrandRule = { source_brand: string; target_store_id: string; target_brand_id: string; target_category_id: string; enabled: boolean };
export type SubmissionRule = { source_account_ref: string; source_store_id: string; submission_store_id: string };
export type Rules = {
  version: number; auto_publish_enabled: boolean; listing_status: "active" | "review";
  price_mode: "original" | "fixed" | "percent"; price_markup: string;
  stock_quantity: number | null; retry_enabled: boolean; retry_limit: number;
  submission_interval_days: number; mappings: BrandRule[]; submission_stores: SubmissionRule[];
};
export type RulesData = { rules: Rules; stores: WooStoreOption[]; walmart_stores: WalmartStoreOption[] };
const base = "/api/woocommerce/products";
export type WooCatalog = { items: WooProductRow[]; total: number; summary: Record<string, number>; stores: WooOption[]; brands: string[] };
export async function fetchWooProducts(query: URLSearchParams, signal?: AbortSignal) {
  return (await backendRequest<WooCatalog>(`${base}?${query.toString()}`, { signal })).data;
}
export async function fetchWooRules(signal?: AbortSignal) {
  return (await backendRequest<RulesData>(`${base}/rules`, { signal })).data;
}
export async function saveWooRules(rules: Rules) {
  return (await backendRequest<RulesData>(`${base}/rules`, { method: "PUT", body: JSON.stringify(rules) })).data;
}

export type WooDescription = { points: string[]; shortDescription: string; longDescription: string };
export async function fetchWooDescription(storeId: string, productId: string, signal?: AbortSignal, platform?: WooProductRow["platform"]) {
  return (await backendRequest<WooDescription>(`${platform === "shopify" ? shopifyBase : base}/description/${encodeURIComponent(storeId)}/${encodeURIComponent(productId)}`, { signal })).data;
}

export async function updateWooProductPrice(storeId: string, productId: string, price: string, expectedPrice: string, currency: string) {
  return (await backendRequest<{ price: string; currency: string; changed: boolean }>(
    `${base}/${encodeURIComponent(storeId)}/${encodeURIComponent(productId)}/price`,
    { method: "PUT", body: JSON.stringify({ price, expected_price: expectedPrice, currency }) }
  )).data;
}

export type WooPublishRecord = {
  claim_id: string;
  item_id: string; state: string; retail_price: string | number | null;
  error_code: string | null; woo_product_id: number | null;
  updated_at: string; store_url: string | null;
};
export async function fetchWooPublishRecords(page: number, pageSize: number, signal?: AbortSignal) {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  return (await backendRequest<{ total: number; items: WooPublishRecord[] }>(
    `${base}/publish-records?${params.toString()}`, { signal },
  )).data;
}

const shopifyBase = "/api/shopify/products";
export async function fetchShopifyProducts(query: URLSearchParams, signal?: AbortSignal): Promise<WooCatalog> {
  const data = (await backendRequest<WooCatalog>(shopifyBase + "?" + query.toString(), { signal })).data;
  // Fail closed if a partial response lacks the variant identity. Never route to Woo.
  return { ...data, items: data.items.map(row => ({
    ...row, platform: "shopify" as const, canEditPrice: Boolean(row.variantId && row.canEditPrice),
  })) };
}

export async function updateShopifyPrice(row: WooProductRow, price: string, expectedPrice: string) {
  if (row.platform !== "shopify" || !row.variantId) throw new Error("Missing Shopify variant");
  const path = [row.storeId, row.id, "variants", row.variantId, "price"].map(encodeURIComponent).join("/");
  return (await backendRequest<{price: string}>(shopifyBase + "/" + path, {
    method: "PUT", body: JSON.stringify({price, expected_price: expectedPrice, currency: row.currency}),
  })).data;
}
