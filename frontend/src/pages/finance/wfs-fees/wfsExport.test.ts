import { expect, it, vi } from "vitest";
import * as XLSX from "xlsx";
import { KIND_TEXT } from "../settlement-profit/reviewApi";
import { walmartFeeName } from "../walmartFeeNames";
import type { Row } from "./FinanceWfsFeesPage";
import { exportLines } from "./wfsExport";

vi.mock("xlsx", async (importOriginal) => ({
  ...await importOriginal<typeof import("xlsx")>(),
  writeFile: vi.fn(),
}));

it("ITS 审核与 Excel 中文列一致，保留代码和金额", () => {
  const codes = ["InventoryTransferFee", "WFS InventoryTransferFee", "InboundTransportationFee"];
  const names = new Map([["InventoryTransferFee", "库存调拨费"], ["InboundTransportationFee", "入库运输费"]]);
  const rows = codes.map((fee_type) => ({ fee_type, amount: -1.25, reason_code: "", detail: "" } as Row));
  exportLines(rows, names);
  const book = vi.mocked(XLSX.writeFile).mock.calls[0][0];
  const sheet = book.Sheets[book.SheetNames[0]];
  expect(KIND_TEXT.transfer_fee).toBe("ITS调拨费");
  expect([sheet.E2.v, sheet.E3.v, sheet.E4.v]).toEqual(["ITS调拨费", "ITS调拨费", "入库运输费"]);
  expect([sheet.F2.v, sheet.F3.v, sheet.F4.v]).toEqual(codes);
  expect(sheet.P2.v).toBe(-1.25);
  expect(walmartFeeName("InternalTransfer", "调拨费")).toBe("调拨费");
});
