import { describe, expect, it } from "vitest";
import {
  defaultAnchorDate,
  describePerformanceRange,
  monthRangeForDate,
  performanceRangeForAnchor,
  todayInLosAngeles,
  weekRangeForDate,
} from "@/pages/sales/performance-report/performanceReportPeriod";

describe("LA business date helpers", () => {
  it("uses America/Los_Angeles calendar date, not UTC", () => {
    expect(todayInLosAngeles(new Date("2026-12-25T07:30:00Z"))).toBe("2026-12-24");
    expect(todayInLosAngeles(new Date("2026-12-25T08:30:00Z"))).toBe("2026-12-25");
  });

  it("maps any day in a week to the complete Saturday-Friday window", () => {
    const expected = { startDate: "2026-12-19", endDate: "2026-12-25" };
    expect(weekRangeForDate("2026-12-19")).toEqual(expected); // Saturday
    expect(weekRangeForDate("2026-12-20")).toEqual(expected); // Sunday
    expect(weekRangeForDate("2026-12-21")).toEqual(expected); // Monday
    expect(weekRangeForDate("2026-12-25")).toEqual(expected); // Friday
  });

  it("maps a date to the complete natural month", () => {
    expect(monthRangeForDate("2026-12-15")).toEqual({
      startDate: "2026-12-01",
      endDate: "2026-12-31",
    });
    expect(monthRangeForDate("2026-02-10")).toEqual({
      startDate: "2026-02-01",
      endDate: "2026-02-28",
    });
  });

  it("computes day, week and month request windows from an anchor date", () => {
    expect(performanceRangeForAnchor("day", "2026-12-25")).toEqual({
      startDate: "2026-12-25",
      endDate: "2026-12-25",
    });
    expect(performanceRangeForAnchor("week", "2026-12-25")).toEqual({
      startDate: "2026-12-19",
      endDate: "2026-12-25",
    });
    expect(performanceRangeForAnchor("month", "2026-12-25")).toEqual({
      startDate: "2026-12-01",
      endDate: "2026-12-31",
    });
  });

  it("defaults to the latest complete period", () => {
    expect(defaultAnchorDate("day", "2026-12-25")).toBe("2026-12-24");
    // 2026-12-25 is Friday; the latest complete week is 12-12..12-18.
    expect(defaultAnchorDate("week", "2026-12-25")).toBe("2026-12-18");
    expect(performanceRangeForAnchor("week", defaultAnchorDate("week", "2026-12-25")))
      .toEqual({ startDate: "2026-12-12", endDate: "2026-12-18" });
    // On Saturday, the just-ended Friday closes a complete week.
    expect(defaultAnchorDate("week", "2026-12-26")).toBe("2026-12-25");
    expect(defaultAnchorDate("month", "2026-12-25")).toBe("2026-11-01");
    expect(performanceRangeForAnchor("month", defaultAnchorDate("month", "2026-12-25")))
      .toEqual({ startDate: "2026-11-01", endDate: "2026-11-30" });
  });

  it("describes the selected period for the toolbar hint", () => {
    expect(describePerformanceRange("day", { startDate: "2026-12-24", endDate: "2026-12-24" }))
      .toBe("2026-12-24（单日）");
    expect(describePerformanceRange("week", { startDate: "2026-12-12", endDate: "2026-12-18" }))
      .toBe("2026-12-12 ~ 2026-12-18（周六至周五）");
    expect(describePerformanceRange("month", { startDate: "2026-11-01", endDate: "2026-11-30" }))
      .toBe("2026-11-01 ~ 2026-11-30（自然月）");
  });
});
