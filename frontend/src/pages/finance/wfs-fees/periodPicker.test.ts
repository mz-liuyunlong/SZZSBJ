import { expect, it } from "vitest";
import { expandPeriodValues } from "../order-review/orderReviewView";
import { wfsPeriodPicker } from "./periodPicker";

const one = {
  store_id: "1", store_code: "S1", store_name: "S1-甲", report_date: "2026-04-21",
  report_key: "a", period_start_date: "2026-03-25", period_end_date: "2026-03-28",
};
const two = { ...one, store_id: "2", store_name: "S2-乙", report_key: "b" };

it("单期只显示实际账期，选中值可取消", () => {
  const result = wfsPeriodPicker([one, two], ["1"], ["1|a"]);
  expect(result.choices).toHaveLength(1);
  expect(result.choices[0].label).toContain("2026-03-25 至 2026-03-28");
  expect(result.chosen).toEqual([result.choices[0].value]);
});

it("同日跨店可全选，范围不同时不合成日期", () => {
  const result = wfsPeriodPicker([one, { ...two, period_start_date: "2026-03-01" }], [], ["1|a","2|b"]);
  expect(result.choices).toHaveLength(3);
  expect(result.choices[0].label).toContain("各期范围见下方");
  expect(expandPeriodValues(result.chosen, result.options, [])).toEqual(["1|a","2|b"]);
  expect(wfsPeriodPicker([one, two], [], []).choices[0].label).toContain("2026-03-25 至 2026-03-28");
});
