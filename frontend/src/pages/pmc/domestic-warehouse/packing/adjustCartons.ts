import type { BoxInput } from "./packingWarehouseTypes";

// Keep earlier specifications fixed. A partial last carton must be weighed separately.
export function adjustCartons(lines: BoxInput[], target: number): BoxInput[] | undefined {
  const last = lines.at(-1);
  if (!last || !Number.isInteger(target) || target < 1 || target > 1000000) return;
  const prior = lines.slice(0,-1);
  const rest = target - prior.reduce((n,l) => n + Number(l.boxes) * Number(l.units_per_box),0);
  if (!Number.isInteger(rest) || rest < 1 || !last.units_per_box) return;
  if (last.boxes === 1 && rest <= 100000) return [...prior, { ...last, units_per_box: rest }];
  const full = Math.floor(rest / last.units_per_box);
  const loose = rest % last.units_per_box;
  if (full > 9999) return;
  if (full) prior.push({ ...last, boxes: full });
  if (loose) prior.push({ ...last, boxes: 1, units_per_box: loose, gross_weight_kg: "" });
  return prior;
}
