import { useMemo, useState } from "react";

type StoreRow = { store_id: string; store_name: string | null };

/** 把本次返回的店铺并进已见过的店铺；没有新店、名称也没变就原样返回（不触发重渲染）。 */
export function mergeStores(seen: Record<string, string>, rows: StoreRow[] | undefined): Record<string, string> {
  if (!rows?.length) return seen;
  let next: Record<string, string> | null = null;
  for (const row of rows) {
    const name = row.store_name ?? row.store_id;
    if ((next ?? seen)[row.store_id] === name) continue;
    next ??= { ...seen };
    next[row.store_id] = name;
  }
  return next ?? seen;
}

/**
 * 店铺下拉选项：从接口返回的行里攒（店铺名来自统一店铺表 dim_lingxing_stores，后端已经换好）。
 * 选了店铺后返回的行只剩这几家，所以已经见过的店铺要保留，不能跟着缩。
 * 在渲染时按新数据调整状态（React 推荐的写法），不在 effect 里 setState。
 */
export function useStoreOptions(rows: StoreRow[] | undefined): [string, string][] {
  const [seen, setSeen] = useState<Record<string, string>>(() => mergeStores({}, rows));
  const [lastRows, setLastRows] = useState(rows);
  let current = seen;
  if (rows !== lastRows) {
    current = mergeStores(seen, rows);
    setLastRows(rows);
    if (current !== seen) setSeen(current);
  }
  return useMemo(() => Object.entries(current).sort((a, b) => a[1].localeCompare(b[1], "zh-CN")), [current]);
}
