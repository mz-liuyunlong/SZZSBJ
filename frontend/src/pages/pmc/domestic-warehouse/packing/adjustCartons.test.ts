import { it, expect } from "vitest";
import { adjustCartons } from "./adjustCartons";
import type { BoxInput } from "./packingWarehouseTypes";

it("实装总量只调整末行，尾箱重新称重", () => {
  const line = { boxes: 4, units_per_box: 25, gross_weight_kg: 8 } as BoxInput;
  expect(adjustCartons([line], 98)).toEqual([{...line, boxes: 3}, {boxes: 1, units_per_box: 23, gross_weight_kg: ""}]);
  expect(adjustCartons([line], 125)).toEqual([{...line, boxes: 5}]);
  expect(adjustCartons([line,line], 99)).toBeUndefined();
  expect(adjustCartons([{...line, boxes:1}], 23)?.[0].units_per_box).toBe(23);
});
