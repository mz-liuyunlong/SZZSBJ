import { afterEach, describe, expect, it, vi } from "vitest";
import { randomId } from "./safeUuid";

afterEach(() => vi.unstubAllGlobals());

describe("randomId", () => {
  it("falls back to crypto.getRandomValues when crypto.randomUUID is absent (plain HTTP)", () => {
    const getRandomValues = vi.fn((bytes: Uint8Array) => bytes.fill(1));
    vi.stubGlobal("crypto", { getRandomValues });

    expect(randomId()).toBe("01010101-0101-4101-8101-010101010101");
    expect(getRandomValues).toHaveBeenCalledTimes(1);
  });

  it("uses crypto.randomUUID when the context exposes it", () => {
    vi.stubGlobal("crypto", { randomUUID: () => "11111111-1111-4111-8111-111111111111" });

    expect(randomId()).toBe("11111111-1111-4111-8111-111111111111");
  });
});
