// Verify WFS display estimates against both sample-only and updated responses.
import { expect, it, vi } from "vitest";
import { fetchWfsFeeAlerts } from "./wfsFeeAlertApi";
import { getWfsFeeAlertSummary } from "./wfsFeeAlertTypes";

const request = vi.hoisted(() => vi.fn());
vi.mock("@/api/backendApi", () => ({ backendRequest: request }));

const item = {
  source_kind: "future_lingxing_profit_order", currency_code: "USD",
  estimate_formula: "verified_order_sample_overcharge", affected_units: 29,
  actual_unit_fee: "6.2200", manual_unit_fee: "3.4500",
  estimated_recover_amount: "2.77", theoretical_overcharge_amount: "2.77",
  recovered_amount: "0",
};

async function getRows(...items: object[]) {
  request.mockResolvedValueOnce({ data: { items }, meta: { total: items.length } });
  return fetchWfsFeeAlerts();
}

it("旧接口按销量估算，结算样本原值保留，待追回逐案扣减", async () => {
  const rows = await getRows(
    { ...item, recovered_amount: "90" },
    { ...item, actual_unit_fee: "9.82", manual_unit_fee: "4.95", affected_units: 463 },
  );
  expect(rows[0]).toMatchObject({ overFee: 80.33, theoreticalOvercharge: 2.77, sampleRecoveryEstimate: false });
  expect(rows[1].overFee).toBe(2254.81);
  expect(getWfsFeeAlertSummary(rows).pendingAmount).toBe(2254.81);
});

it("新接口沿用后端估算，手动、无销量、非美元和缺单价均不外推", async () => {
  const rows = await getRows(
    { ...item, estimate_formula: "unit_excess_x_affected_units", estimated_recover_amount: "79.99" },
    { ...item, source_kind: "manual" }, { ...item, affected_units: 0 },
    { ...item, currency_code: "CAD" }, { ...item, manual_unit_fee: null },
    { ...item, source_kind: "legacy_mirror" },
  );
  expect(rows.map(row => row.overFee)).toEqual([79.99, 2.77, 2.77, 2.77, 2.77, 2.77]);
  expect(rows[2].sampleRecoveryEstimate).toBe(true);
});

it("低价附加费已计入应收，按四位单价计算后取分，最低为零", async () => {
  const rows = await getRows(
    { ...item, affected_units: 10, manual_unit_fee: "4.45", actual_unit_fee: "4.45" },
    { ...item, affected_units: 10, manual_unit_fee: "4.45", actual_unit_fee: "4.4505" },
    { ...item, actual_unit_fee: "2.95" },
  );
  expect(rows.map(row => row.overFee)).toEqual([0, 0.01, 0]);
});
