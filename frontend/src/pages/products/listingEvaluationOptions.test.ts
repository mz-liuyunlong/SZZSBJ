import { describe, expect, it } from "vitest";
import { makeEvaluationOptions, evaluationFormDefaults } from "./listingEvaluationOptions";
import { listingGradeTone, stageTone } from "./components/listingStatusPalette";

describe("Listing V3 local presentation", () => {
  it("defaults to the confirmed 30 days and 0.3 units", () => {
    expect(evaluationFormDefaults(null)).toEqual({ startup_observation_days: 30, low_turnover_daily_qty: "0.3", forced_clearance_methods: [] });
  });
  it("preserves undecided policies as null", () => {
    expect(makeEvaluationOptions(evaluationFormDefaults())).toEqual({ startup_observation_days: 30, low_turnover_daily_qty: "0.3", max_inferred_stock_days: null, startup_long_stockout: null, mixed_profit_policy: null, forced_clearance_methods: [] });
  });
  it("preserves previous policy settings and exact decimal input", () => {
    const previous = { ...makeEvaluationOptions(evaluationFormDefaults()), max_inferred_stock_days: 0, startup_long_stockout: "resume_startup" as const, mixed_profit_policy: "any_loss" as const };
    expect(makeEvaluationOptions({ startup_observation_days: 45, low_turnover_daily_qty: "0.125" }, previous)).toEqual({ ...previous, startup_observation_days: 45, low_turnover_daily_qty: "0.125" });
  });
  it.each([0, -1, 366, 1.5, "30", null])("rejects invalid startup days %s", (days) => {
    expect(() => makeEvaluationOptions({ startup_observation_days: days, low_turnover_daily_qty: "0.3" })).toThrow();
  });
  it.each([0, -1, 10001, "", "abc", Infinity, null, true])("rejects invalid turnover %s", (qty) => {
    expect(() => makeEvaluationOptions({ startup_observation_days: 30, low_turnover_daily_qty: qty })).toThrow();
  });
  it("saves only selected existing clearance methods", () => {
    expect(makeEvaluationOptions({ ...evaluationFormDefaults(), forced_clearance_methods: ["降价"] }).forced_clearance_methods).toEqual(["降价"]);
  });
  it("preserves existing methods when the field is omitted", () => {
    const previous = makeEvaluationOptions({ ...evaluationFormDefaults(), forced_clearance_methods: ["广告清货"] });
    expect(makeEvaluationOptions({ startup_observation_days: 30, low_turnover_daily_qty: "0.3" }, previous).forced_clearance_methods).toEqual(["广告清货"]);
  });
  it.each([["降价", "降价"], ["销毁"], ["降价", "广告清货", "其他"]])("rejects unknown or duplicate methods %s", (...methods) => {
    expect(() => makeEvaluationOptions({ ...evaluationFormDefaults(), forced_clearance_methods: methods })).toThrow();
  });
  it("keeps all four grade colors and adds a distinct E", () => {
    expect(listingGradeTone).toMatchObject({ A: "green", B: "blue", C: "orange", D: "red", E: "purple" });
  });
  it("distinguishes slow turnover from decline, stockout and clearance", () => {
    expect(stageTone("滞销期")).toBe("slow");
    expect(new Set([stageTone("滞销期"), stageTone("下滑期"), stageTone("断货期"), stageTone("清货期")]).size).toBe(4);
  });
});
