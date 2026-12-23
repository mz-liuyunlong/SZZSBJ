// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import NotificationPilotPanel from "./NotificationPilotPanel";

const api = vi.hoisted(() => ({
  getNotificationPilot: vi.fn(),
  getPilotDeliveries: vi.fn(),
  activateNotificationPilot: vi.fn(),
  pauseNotificationPilot: vi.fn(),
  queueNotificationPilotTest: vi.fn(),
}));
vi.mock("@/api/notificationRulesApi", () => api);

beforeEach(() => {
  vi.clearAllMocks();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }));
  api.getPilotDeliveries.mockResolvedValue([]);
  api.getNotificationPilot.mockResolvedValue({
    configured: false, rule_id: null, rule_version: null, activated_at: null,
  });
});
afterEach(cleanup);

it("keeps real trial delivery unavailable when the environment is disabled", async () => {
  render(<NotificationPilotPanel rules={[]} />);
  expect(await screen.findByText("当前环境未启用真实试点")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "试发一条" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "启用试点" })).toBeDisabled();
  expect(api.queueNotificationPilotTest).not.toHaveBeenCalled();
});

it("queues only after confirmation and shows a fresh provider receipt on refresh", async () => {
  api.getNotificationPilot.mockResolvedValue({ configured: true, rule_id: null });
  api.queueNotificationPilotTest.mockResolvedValue({ id: "test-delivery", status: "queued" });
  render(<NotificationPilotPanel rules={[]} />);
  await screen.findByText("试点环境已配置");
  fireEvent.click(screen.getByRole("button", { name: "试发一条" }));
  expect(api.queueNotificationPilotTest).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: /确\s*定|^OK$/ }));
  await waitFor(() => expect(api.queueNotificationPilotTest).toHaveBeenCalledWith(expect.any(String)));
  await screen.findByText("试发已入队，请刷新发送记录查看结果。");
  api.getPilotDeliveries.mockResolvedValue([{
    id: "test-delivery", source_run_id: null, status: "sent", attempts: 1,
    provider_message_id: "om_synthetic_receipt", reason: null,
  }]);
  const refresh = screen.getByRole("button", { name: "刷新发送记录" });
  await waitFor(() => expect(refresh).toHaveAttribute("aria-busy", "false"));
  fireEvent.click(refresh);
  expect(await screen.findByText("om_synthetic_receipt")).toBeInTheDocument();
  expect(screen.getByText("已发送")).toBeInTheDocument();
});
