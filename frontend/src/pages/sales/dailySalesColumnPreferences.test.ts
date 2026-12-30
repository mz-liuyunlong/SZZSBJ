// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { loadColumns, saveColumns } from "./dailySalesColumnPreferences";
import { fixedDailySalesColumnKeys as fixed } from "./dailySalesTypes";

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

it("isolates accounts and normalizes obsolete, duplicate and missing fixed columns", () => {
  const keys = ["platform", "obsolete", "platform", "image"];
  expect(saveColumns("a", { applied: keys, templates: [{ name: "A", keys }, { name: "B", keys: ["obsolete"] }] })).toBe(true);
  const normalized = [...fixed, "platform"];
  expect(loadColumns("a", [])).toEqual({ applied: normalized, templates: [{ name: "A", keys: normalized }] });
  expect(loadColumns("b", fixed)).toEqual({ applied: fixed, templates: [] });
});

it("reports blocked writes and falls back to defaults", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
  expect(saveColumns("a", { applied: fixed, templates: [] })).toBe(false);
  expect(loadColumns("a", fixed)).toEqual({ applied: fixed, templates: [] });
});
