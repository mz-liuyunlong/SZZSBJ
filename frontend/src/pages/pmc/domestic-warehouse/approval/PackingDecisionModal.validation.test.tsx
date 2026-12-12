// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ApprovalCandidate } from "./packingApprovalApi";
import PackingDecisionModal from "./PackingDecisionModal";

vi.mock("./packingApprovalApi", async () => {
  const actual = await vi.importActual<typeof import("./packingApprovalApi")>("./packingApprovalApi");
  return { ...actual, searchPackingListings: vi.fn().mockResolvedValue({ success: true, data: { items: [] }, error: null, meta: {}, request_id: "test" }) };
});

beforeEach(() => {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
});

afterEach(cleanup);

test("empty reject reason shows a Chinese message", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <PackingDecisionModal
        row={{ inbound_order_sn: "IB991020012", sku: "TT01280", pk: "PK991015120" } as ApprovalCandidate}
        kind="reject"
        busy={false}
        scope="test"
        onCancel={vi.fn()}
        onSubmit={vi.fn()}
      />
    </QueryClientProvider>,
  );

  fireEvent.submit(document.querySelector("form")!);

  expect(screen.getByText("驳回 · PK991015120 · TT01280")).toBeInTheDocument();
  await waitFor(() => {
    expect(screen.getByText("请填写驳回原因")).toBeInTheDocument();
  });
  expect(screen.queryByText("口令")).not.toBeInTheDocument();
  expect(screen.queryByText("姓名")).not.toBeInTheDocument();
  expect(screen.queryByText("'note' is required")).not.toBeInTheDocument();
});

test("edit dialog does not ask for warehouse, name, or passcode", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <PackingDecisionModal
          row={{ inbound_order_sn: "IB991020003", sku: "TT00364", pk: "PK990915043" } as ApprovalCandidate}
          kind="approve"
          busy={false}
          scope="test"
          onCancel={vi.fn()}
          onSubmit={vi.fn()}
        />
      </QueryClientProvider>
    </MemoryRouter>,
  );

  expect(screen.getByText("修改打包单 PK990915043")).toBeInTheDocument();
  expect(screen.queryByText("收货仓")).not.toBeInTheDocument();
  expect(screen.queryByText("姓名")).not.toBeInTheDocument();
  expect(screen.queryByText("口令")).not.toBeInTheDocument();
  expect(screen.queryByText("美中1号仓TX")).not.toBeInTheDocument();
});
