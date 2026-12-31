// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import { wfsFeeAlertRows } from "./wfsFeeAlertMockData";
import { useWfsFeeDetail } from "./useWfsFeeDetail";

it("opens a loaded case, respects manual selection and close, and follows a different link", () => {
  const [first, second] = wfsFeeAlertRows;
  const { result, rerender } = renderHook(
    ({ id, loading }) => useWfsFeeDetail([...wfsFeeAlertRows], id, loading),
    { initialProps: { id: first.id, loading: true } },
  );
  expect(result.current[0]).toBeUndefined();
  rerender({ id: first.id, loading: false });
  expect(result.current[0]).toBe(first);
  act(() => result.current[1](second));
  expect(result.current[0]).toBe(second);
  act(() => result.current[1](undefined));
  rerender({ id: first.id, loading: false });
  expect(result.current[0]).toBeUndefined();
  rerender({ id: second.id, loading: false });
  expect(result.current[0]).toBe(second);
  rerender({ id: "missing", loading: false });
  expect(result.current[0]).toBeUndefined();
});
