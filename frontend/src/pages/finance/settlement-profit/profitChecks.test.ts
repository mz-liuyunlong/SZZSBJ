import { describe, expect, it } from "vitest";
import { adCheck, adText, countText, expectedPeriods, keyOf, wfsCounts } from "./profitChecks";
import type { ApiReconcileRow } from "./settlementProfitApi";
import type { Period } from "../wfs-fees/PeriodBoard";

const snapshot = (extra = {}) => ({ detail: {
  ad_period_coverage_gaps: [], ads: "observed", offsite_pending_debits: 0, ad_unresolved_rows: 0,
  ad_spend_by_type: { sp: "2", sb: "3", sv: "4" }, offsite_ad_bill_usd: "-10",
  sem_bill_usd: "-3", sem_spend: "4", sem_pending_charges: [], ...extra,
} }) satisfies Pick<ApiReconcileRow, "detail">;

describe("数据核对", () => {
  it("同账期不串店，过滤账期和店铺", () => {
    const stores = ["1","2"].map(store_id => ({ store_id, store_name: null, has_periods: true,
      periods: ["a","b"].map(value => ({ value, label: value, period_key: value })) }));
    expect(expectedPeriods(stores, ["2"], "a")).toEqual([{ store: "2", name: "2", key: "a", label: "a" }]);
    expect(keyOf("1","a")).not.toBe(keyOf("2","a"));
  });
  it("已审核不能覆盖审核后变动和缺失", () => {
    const final = { review_status: "final_passed" } as Period;
    expect(countText([wfsCounts(final), wfsCounts({ ...final, changed_after_review: true }), {}], "期"))
      .toBe("已审核 1期 · 审核后有变更 1期 · 无记录 1期");
  });
  it("两类广告各算各的，差额不可抵消", () => {
    const ads = adCheck(snapshot(), false);
    const sem = adCheck(snapshot(), true);
    expect(ads?.difference).toBe(1);
    expect(sem?.difference).toBe(-1);
    expect(adText([ads, sem, null])).toBe("差异 $2.00 · 待核对 1期");
  });
  it("缺少覆盖、只有店铺归属、待分配都不能视为对平", () => {
    expect(adCheck(snapshot({ ad_store_only_usd: { sp: "1" } }), false)).toBeNull();
    expect(adCheck(snapshot({ ad_period_coverage_gaps: ["sv"] }), false)).toBeNull();
    expect(adCheck(snapshot({ sem_pending_charges: [{}] }), true)).toBeNull();
    expect(adText([adCheck(snapshot({ sem_bill_usd: "-4" }), true)])).toBe("已对平");
    expect(adCheck(undefined, true)).toBeNull();
  });
});
