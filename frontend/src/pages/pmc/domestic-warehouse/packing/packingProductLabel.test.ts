// @vitest-environment jsdom
import { afterEach, expect, test, vi } from "vitest";
import { backendFile, backendRequest, BackendRequestError } from "@/api/backendApi";
import { labelError, openProductLabel, recordPrints } from "./packingWarehouseApi";

vi.mock("@/api/backendApi", () => ({
  backendRequest: vi.fn(),
  backendFile: vi.fn(),
  BackendRequestError: class extends Error {
    status: number; code?: string;
    constructor(status: number, code: string) { super(code); this.status = status; this.code = code; }
  },
}));

afterEach(() => { vi.mocked(backendRequest).mockReset(); vi.mocked(backendFile).mockReset(); vi.restoreAllMocks(); });

test("label PDF is fetched with the login header, shown in the opened tab, then counted once", async () => {
  vi.mocked(backendFile).mockResolvedValue(new Blob(["%PDF"], { type: "application/pdf" }));
  vi.mocked(backendRequest).mockResolvedValue({ data: { batch_id: "b", kind: "product_label", items: [] } } as never);
  const createObjectURL = vi.fn().mockReturnValue("blob:label");
  Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() });
  const target = { closed: false, location: { href: "" } } as unknown as Window;

  await expect(openProductLabel("o1", target)).resolves.toBe(true);

  expect(backendFile).toHaveBeenCalledWith("/api/pmc/domestic/packing-warehouse/orders/o1/product-label.pdf", "application/pdf");
  expect(target.location.href).toBe("blob:label");
  const [url, init] = vi.mocked(backendRequest).mock.calls[0];
  expect(url).toBe("/api/pmc/domestic/packing-warehouse/print-logs");
  expect(JSON.parse(String(init?.body))).toEqual({ order_ids: ["o1"], kind: "product_label" });
});

test("a label that opened but could not be counted reports false instead of failing", async () => {
  vi.mocked(backendFile).mockResolvedValue(new Blob(["%PDF"], { type: "application/pdf" }));
  vi.mocked(backendRequest).mockRejectedValue(new Error("down"));
  Object.assign(URL, { createObjectURL: vi.fn().mockReturnValue("blob:x"), revokeObjectURL: vi.fn() });
  const target = { closed: false, location: { href: "" } } as unknown as Window;
  await expect(openProductLabel("o1", target)).resolves.toBe(false);
  expect(target.location.href).toBe("blob:x");
});

test("packing-slip prints keep the old request body", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: { batch_id: "b", items: [] } } as never);
  await recordPrints(["o1", "o2"]);
  expect(JSON.parse(String(vi.mocked(backendRequest).mock.calls[0][1]?.body))).toEqual({ order_ids: ["o1", "o2"] });
});

test("422 label codes become plain reasons", () => {
  const Err = BackendRequestError as unknown as new (status: number, code: string) => Error;
  expect(labelError(new Err(422, "PACKING_LABEL_LISTING_MISMATCH"))).toContain("Listing");
  expect(labelError(new Err(422, "PACKING_LABEL_TEXT_INVALID"))).toContain("英文品名");
  expect(labelError(new Err(422, "PACKING_LABEL_MSKU_INVALID"))).toContain("MSKU 含特殊字符");
  expect(labelError(new Err(404, "NOT_FOUND"))).toContain("未审批");
});
