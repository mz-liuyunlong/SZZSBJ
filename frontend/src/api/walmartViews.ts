import { backendRequest } from "@/api/backendApi";

// Limit parallelism across stores. The backend resolves the allowed stores again on every read.
export async function loadStores<T>(
  view: "products" | "storage-fees",
  signal: AbortSignal,
  load: (path: string, store: string) => Promise<T>,
) {
  const path = "/api/walmart-views/" + view;
  const { data } = await backendRequest<{ stores: string[] }>(path, {
    signal,
    cache: "no-store",
  });
  const stores = data.stores;
  const loaded = new Map<string, T>();
  const failed: string[] = [];
  const pending = [...stores];
  async function worker() {
    while (!signal.aborted) {
      const store = pending.shift();
      if (!store) return;
      try {
        loaded.set(
          store,
          await load(path + "?store=" + encodeURIComponent(store), store),
        );
      } catch (error) {
        if (signal.aborted) throw error;
        failed.push(store);
      }
    }
  }
  await Promise.all([worker(), worker()]);
  signal.throwIfAborted();
  if (!loaded.size)
    throw new Error("没有可读取的数据，请检查店铺权限、网关和已完成报表。");
  return { stores, loaded, failed };
}
