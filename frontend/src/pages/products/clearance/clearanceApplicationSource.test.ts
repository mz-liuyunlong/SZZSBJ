import { describe, expect, it } from "vitest";
import { isSystemClearance, splitClearanceApplications, systemClearanceReason } from "./clearanceApplicationSource";

const marker = (event: string) => `LISTING_V3_FORCED:${event}:${"a".repeat(64)}`;
const row = (id: string, applicant_ref: string, note: string, reason = "库存积压") => ({ id, applicant_ref, note, reason });
describe("system clearance source partition", () => {
  it.each([["testing_fail", "测评失败"], ["promotion_fail", "打品失败"], ["infringement", "侵权产品"]])("maps %s", (event, label) => {
    expect(systemClearanceReason(row("1", "system", marker(event)))).toBe(label);
  });
  it("does not classify a manual reason or a copied marker as automatic", () => {
    expect(isSystemClearance(row("1", "operator", marker("promotion_fail"), "打品失败"))).toBe(false);
    expect(isSystemClearance(row("2", "system", "ordinary note"))).toBe(false);
    expect(isSystemClearance(row("3", "system", marker("other")))).toBe(false);
  });
  it("keeps all records in exactly one tab, preserving the original rows", () => {
    const a = row("1", "system", marker("testing_fail"));
    const b = row("2", "operator", "");
    const c = row("3", "system", marker("infringement"));
    expect(splitClearanceApplications([a, b, c])).toEqual({ system: [a, c], manual: [b] });
    expect(splitClearanceApplications([])).toEqual({ system: [], manual: [] });
  });
});
