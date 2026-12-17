/** Visible warehouse-packing columns, kept per user in the browser like the batch board. */
import { readUserPreference, writeUserPreference } from "@/shared/preferences/userPreferenceCache";
import { packingWarehouseDefaultKeys, packingWarehouseFields, packingWarehouseFixedKeys, type PackingWarehouseFilters } from "./packingWarehouseTypes";

export const packingWarehouseColumnPreferenceKey = "pmc-domestic-packing-warehouse:columns";
// v2（2026-11-05）：新增「已打印」列；v3（2026-12-12）：新增「数量」列（中台）。版本变了旧的列配置回到默认，免得新列被藏起来。
// 「产品标签」列 2026-12-18 改为显示标签打开次数（列本身早已存在，版本不变）。
export const packingWarehouseColumnPreferenceVersion = 3;

export function readPackingWarehouseColumns(scope: string): string[] {
  const stored = readUserPreference<string[]>(scope, packingWarehouseColumnPreferenceKey, packingWarehouseColumnPreferenceVersion);
  const allowed = new Set<string>(packingWarehouseFields.map(({ key }) => key));
  const keys = (Array.isArray(stored) ? stored : packingWarehouseDefaultKeys).filter((key) => allowed.has(key));
  const fixed: string[] = packingWarehouseFixedKeys;
  return [...new Set([fixed[0], ...keys.filter((key) => !fixed.includes(key)), ...fixed.slice(1)])];
}

export function writePackingWarehouseColumns(scope: string, keys: string[]) {
  writeUserPreference(scope, packingWarehouseColumnPreferenceKey, packingWarehouseColumnPreferenceVersion, withFixedKeys(keys));
}

function withFixedKeys(keys: string[]): string[] {
  const fixed: string[] = packingWarehouseFixedKeys;
  return [fixed[0], ...keys.filter((key) => !fixed.includes(key)), ...fixed.slice(1)];
}

export type PackingWarehouseCardKey = "todo" | "packed" | "overpack" | "unpacked";

/** Which summary card the current filters correspond to (highlighted card). */
export const activePackingWarehouseCard = (filters: PackingWarehouseFilters): PackingWarehouseCardKey | "" =>
  filters.exception === "overpack" ? "overpack" : filters.status === "todo" ? "todo" : filters.status === "packed" ? "packed" : "";
