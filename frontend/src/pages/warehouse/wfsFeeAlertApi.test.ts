import { describe, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import { fetchWfsFeeAlerts } from "./wfsFeeAlertApi";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn() }));

const sample = {
  source_kind: "future_lingxing_profit_order",
  currency_code: "USD",
  actual_unit_fee: "4.0025",
  manual_unit_fee: "4.0000",
  affected_units: 2,
  estimated_recover_amount: "1.75",
  estimate_formula: "verified_order_sample_overcharge",
};

async function readCase(fields: Partial<typeof sample> = {}) {
  vi.mocked(backendRequest).mockResolvedValueOnce({
    success: true,
    data: { items: [{ ...sample, ...fields }] },
    error: null,
    meta: { total: 1 },
    request_id: "wfs-estimate-test",
  });
  const [row] = await fetchWfsFeeAlerts();
  return row;
}

describe("WFS case recovery estimates", () => {
  it("multiplies the four-decimal unit difference by sales before rounding half a cent up", async () => {
    expect(await readCase()).toMatchObject({ overFee: 0.01, sampleRecoveryEstimate: false });
    expect(await readCase({ actual_unit_fee: "6", affected_units: 10 })).toMatchObject({ overFee: 20 });
    expect(await readCase({ actual_unit_fee: "3" })).toMatchObject({ overFee: 0 });
  });

  it.each([
    { source_kind: "legacy" }, { currency_code: "CNY" },
    { affected_units: 0 }, { affected_units: 1.5 },
    { actual_unit_fee: "0" }, { manual_unit_fee: "0" },
    { actual_unit_fee: "10000000000000" },
  ])("retains the API sample estimate when the sales estimate cannot be used (%j)", async (fields) => {
    expect(await readCase(fields)).toMatchObject({ overFee: 1.75, sampleRecoveryEstimate: true });
  });
});
