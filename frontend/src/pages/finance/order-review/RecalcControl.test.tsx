// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import RecalcControl from "./RecalcControl";

vi.mock("@/api/backendApi", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/api/backendApi")>()), backendRequest: vi.fn() }));

const status = (paused: boolean) => ({
  paused, paused_by: "u1", paused_at: "2026-12-09T03:00:00Z", reason: null,
  queued: 3, running: 1, failed: 0, oldest_requested_at: "2026-12-09T02:00:00Z",
});

const show = (canChange: boolean) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <RecalcControl canChange={canChange} />
  </QueryClientProvider>,
);

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
    })),
  });
});
beforeEach(() => vi.mocked(backendRequest).mockReset());
afterEach(cleanup);

describe("自动重算开关", () => {
  it("显示暂停中和排队期数；有重算权限点「恢复」二次确认后发 resume，带 Idempotency-Key", async () => {
    let paused = true;
    vi.mocked(backendRequest).mockImplementation((async (_url: string, init?: { method?: string; body?: string }) => {
      if (init?.method === "POST") paused = JSON.parse(String(init.body)).action === "pause";
      return { data: status(paused) };
    }) as never);
    show(true);
    expect(await screen.findByText("自动重算：暂停中 · 排队 4 期")).toBeTruthy();
    // antd 会在两个汉字的按钮文字中间自动加空格（「恢 复」），按正则找
    fireEvent.click(screen.getByRole("button", { name: /^恢\s*复$/ }));
    const confirm = await screen.findAllByRole("button", { name: /^恢\s*复$/ });
    fireEvent.click(confirm[confirm.length - 1]);
    await waitFor(() => expect(screen.getByText("自动重算：运行中 · 排队 4 期")).toBeTruthy());
    const post = vi.mocked(backendRequest).mock.calls.find(([, init]) => (init as { method?: string } | undefined)?.method === "POST");
    expect(post?.[0]).toMatch(/\/recalc-control$/);
    const init = post?.[1] as { body: string; headers: Record<string, string> };
    expect(JSON.parse(init.body)).toEqual({ action: "resume", reason: null });
    expect(init.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("没有重算权限只看状态，不出按钮；拿不到状态时什么都不显示", async () => {
    vi.mocked(backendRequest).mockResolvedValue({ data: status(false) } as never);
    show(false);
    expect(await screen.findByText("自动重算：运行中 · 排队 4 期")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    cleanup();
    vi.mocked(backendRequest).mockResolvedValue({ data: { items: [] } } as never);
    const { container } = show(true);
    await waitFor(() => expect(vi.mocked(backendRequest)).toHaveBeenCalled());
    expect(container.textContent).toBe("");
  });
});
