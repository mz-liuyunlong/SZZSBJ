import { backendRequest } from "@/api/backendApi";

export interface ShopifyStore {
  id: string;
  host: string;
  version: number;
  enabled: boolean;
  domain: string | null;
  publication: string | null;
  last_test_code: string | null;
  tested_at: string | null;
  synced_at: string | null;
}
export interface ShopifySettings {
  shops: ShopifyStore[];
  woo_id: string | null;
  schedules: Record<string, boolean>;
  count: number;
  reviews: {item_id: string; state: string}[];
}
export interface Credentials {
  host: string;
  client_id?: string;
  client_secret?: string;
}

const base = "/api/system-config/shopify/stores";
export async function loadSettings() {
  return (await backendRequest<ShopifySettings>(base)).data;
}
export function saveShop(store: ShopifyStore | undefined, values: Credentials, enabled = false) {
  return backendRequest<ShopifyStore>(store ? base + "/" + store.id : base, {
    method: store ? "PUT" : "POST",
    body: JSON.stringify({
      host: values.host.trim().toLowerCase(),
      client_id: values.client_id || undefined,
      client_secret: values.client_secret || undefined,
      enabled, version: store?.version ?? 0,
    }),
  });
}
export function testShop(id: string) {
  return backendRequest<ShopifyStore>(base + "/" + id + "/test", { method: "POST" });
}
export function bindWoo(previous: string | null, store_id: string | null, store_url: string | null) {
  return backendRequest<boolean>(base + "/woo-binding", {
    method: "PUT", body: JSON.stringify({ previous, store_id, store_url }),
  });
}
