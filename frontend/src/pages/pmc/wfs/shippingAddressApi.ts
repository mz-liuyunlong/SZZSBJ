import { backendRequest } from "@/api/backendApi";
import { pendingPrefix } from "./pendingCreationApi";
import type { Candidate } from "./ShippingAddressSelect";

const url = pendingPrefix + "/shipping-addresses";
export type Page = { items: Candidate[]; total: number; synced_at: string | null; first_used_at: string | null; last_used_at: string | null };

export async function readAddresses(account: string, store: string, signal: AbortSignal) {
  const items: Candidate[] = [];
  for (let page = 1; ; page++) {
    const query = new URLSearchParams({ source_account_ref: account, store_id: store, page: String(page), page_size: "100" });
    const { data } = await backendRequest<Page>(url + "?" + query, { signal });
    items.push(...data.items);
    if (items.length >= data.total || !data.items.length) return { ...data, items };
  }
}
