/** Visible warehouse-packing columns, kept per user in the browser like the batch board. */
import { readUserPreference, writeUserPreference } from "@/shared/preferences/userPreferenceCache";
import { packingWarehouseDefaultKeys, packingWarehouseFields, packingWarehouseFixedKeys, type PackingWarehouseFilters } from "./packingWarehouseTypes";

export const packingWarehouseColumnPreferenceKey = "pmc-domestic-packing-warehouse:columns";
export const packingWarehouseColumnPreferenceVersion = 1;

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
