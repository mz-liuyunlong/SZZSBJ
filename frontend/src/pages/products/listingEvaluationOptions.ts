/** Versioned V3 options, separate from the currently active V2 settings. */
export interface ListingEvaluationOptions {
  startup_observation_days: number;
  low_turnover_daily_qty: string;
  max_inferred_stock_days: number | null;
  startup_long_stockout: "resume_startup" | "repair" | null;
  mixed_profit_policy: "any_loss" | "weighted_amount" | null;
  forced_clearance_methods?: Array<"降价" | "广告清货">;
}

export function evaluationFormDefaults(previous?: ListingEvaluationOptions | null) {
  return {
    startup_observation_days: previous?.startup_observation_days ?? 30,
    low_turnover_daily_qty: previous?.low_turnover_daily_qty ?? "0.3",
    forced_clearance_methods: previous?.forced_clearance_methods ?? [],
  };
}

/** Do not choose pending policies on behalf of the owner or discard stored values. */
export function makeEvaluationOptions(
  values: Record<string, unknown>, previous?: ListingEvaluationOptions | null,
): ListingEvaluationOptions {
  const days = values.startup_observation_days;
  const qty = values.low_turnover_daily_qty;
  const parsed = typeof qty === "string" && /^\d+(?:\.\d+)?$/.test(qty)
    ? Number(qty) : typeof qty === "number" ? qty : NaN;
  if (typeof days !== "number" || !Number.isInteger(days) || days < 1 || days > 365 ||
      !Number.isFinite(parsed) || parsed <= 0 || parsed > 10000) {
    throw new Error("V3_OPTIONS_INVALID");
  }
  const methods = values.forced_clearance_methods ?? previous?.forced_clearance_methods ?? [];
  if (!Array.isArray(methods) || methods.length > 2 || new Set(methods).size !== methods.length ||
      !methods.every((method) => method === "降价" || method === "广告清货")) {
    throw new Error("V3_CLEARANCE_METHODS_INVALID");
  }
  return {
    forced_clearance_methods: methods as Array<"降价" | "广告清货">,
    startup_observation_days: days,
    low_turnover_daily_qty: String(qty),
    max_inferred_stock_days: previous?.max_inferred_stock_days ?? null,
    startup_long_stockout: previous?.startup_long_stockout ?? null,
    mixed_profit_policy: previous?.mixed_profit_policy ?? null,
  };
}
