import { readUserPreference, writeUserPreference } from "@/shared/preferences/userPreferenceCache";
import { dailySalesColumnFields, fixedDailySalesColumnKeys } from "./dailySalesTypes";

export interface Template { name: string; keys: string[] }
interface Columns { applied: string[]; templates: Template[] }

const preference = "sales.daily.columns";
const allowed = new Set<string>(dailySalesColumnFields.map(({ key }) => key));

function normalize(value: unknown) {
  if (!Array.isArray(value)) return;
  const keys = value.filter((key): key is string => typeof key === "string" && allowed.has(key));
  if (keys.length) return [...new Set([...fixedDailySalesColumnKeys, ...keys])];
}

export function loadColumns(scope: string, defaults: string[]): Columns {
  const stored = readUserPreference<Columns>(scope, preference, 1);
  const templates: Template[] = [];
  if (Array.isArray(stored?.templates)) {
    for (const item of stored.templates) {
      const keys = normalize(item?.keys);
      const name = typeof item?.name === "string" ? item.name.trim() : "";
      if (keys && name && !templates.some((t) => t.name === name)) templates.push({ name, keys });
    }
  }
  return { applied: normalize(stored?.applied) ?? defaults, templates };
}

export function saveColumns(scope: string, columns: Columns) {
  writeUserPreference(scope, preference, 1, columns);
  // The shared cache silently ignores blocked storage and quota failures.
  return JSON.stringify(readUserPreference(scope, preference, 1)) === JSON.stringify(columns);
}
