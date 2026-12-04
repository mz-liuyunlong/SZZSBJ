// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import PackingApprovalSummaryCards from "./PackingApprovalSummaryCards";

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(cleanup);

test("approval cards sum approved and rejected into 已审 and report clicks", () => {
  const onCardClick = vi.fn();
  render(<PackingApprovalSummaryCards summary={{ pending: 4, overdue: 1, blocked: 2, approved: 5, rejected: 2 } as never}
    overdueActive={false} onCardClick={onCardClick} />);
  expect(screen.getByText("7")).toBeInTheDocument();
  fireEvent.click(screen.getByText("审批超时"));
  expect(onCardClick).toHaveBeenCalledWith("overdue");
  fireEvent.click(screen.getByText("已审"));
  expect(onCardClick).toHaveBeenCalledWith("decided");
});
