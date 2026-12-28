import { describe, it, expect } from "vitest";
import {
  STORAGE_FIELDS,
  decimalUnits,
  money,
  compareValue,
} from "./storageModel";

describe("Walmart storage fee official fields", () => {
  it("retains all twenty unique provider headers", () => {
    expect(STORAGE_FIELDS).toHaveLength(20);
    expect(new Set(STORAGE_FIELDS.map((f) => f.source)).size).toBe(20);
    expect(STORAGE_FIELDS.find((f) => f.key === "original_amount")?.title).toBe(
      "优惠前仓储费($)",
    );
  });
  it("rounds the precise official total only after summing", () => {
    expect(money(decimalUnits("5232.643513427216316538"))).toBe("$5,232.64");
    expect(money(decimalUnits("0.0049") + decimalUnits("0.0049"))).toBe(
      "$0.01",
    );
    expect(money(decimalUnits("-0.005"))).toBe("-$0.01");
  });
  it("sorts decimals without converting IDs or numbers to floats", () => {
    expect(
      compareValue("0.000000000000000000001", "0.000000000000000000002", true),
    ).toBe(-1);
    expect(compareValue("00450106237211", "00450106237212", false)).toBe(-1);
    expect(() => decimalUnits("invalid")).toThrow();
  });
});
