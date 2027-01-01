// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { navigation } from "@/config/navigation";
import { removePageStateCache, writePageStateCache } from "@/shared/page-state/pageStateCache";
import AdsCampaignsPage from "@/pages/ads/campaigns/AdsCampaignsPage";


vi.mock("@/api/backendApi", () => ({
  backendRequest: vi.fn(async () => ({
    data: {items: [{id: "7", name: "接口活动-7", type: "SP", status: "enabled"}],
      total: 1, summary: {}, facets: {account: {}, type: {}, status: {}}},
    meta: {coverage: "complete"},
  })),
}));

beforeAll(() => {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

afterEach(() => {
  cleanup();
  removePageStateCache("ads-campaigns:ads_campaigns:main-tab");
});

const adsCampaignsPage = navigation
  .find((group) => group.key === "ads")
  ?.children.find((page) => page.key === "ads_campaigns");

describe("AdsCampaignsPage", () => {
  it("shows only delivery management with the campaign table", () => {
    if (!adsCampaignsPage) throw new Error("ads_campaigns page not found");

    const { container } = render(<AdsCampaignsPage page={adsCampaignsPage} />);

    expect(screen.getByRole("tab", { name: "投放管理" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "数据报表" })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "系统能力" })).not.toBeInTheDocument();

    expect(screen.getByRole("button", { name: /创建广告活动/ })).toBeInTheDocument();
    expect(container).toHaveTextContent("广告活动");
    return screen.findByText("接口活动-7").then(element => {
      expect(element).toBeInTheDocument();
      expect(container).not.toHaveTextContent("YC00002-手动-ZMS-0803");
    });
  });

  it.each(["reports", "system"])("ignores the hidden cached tab %s", (tab) => {
    if (!adsCampaignsPage) throw new Error("ads_campaigns page not found");
    writePageStateCache("ads-campaigns:ads_campaigns:main-tab", tab);

    render(<AdsCampaignsPage page={adsCampaignsPage} />);

    expect(screen.getByRole("tab", { name: "投放管理", selected: true })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /创建广告活动/ })).toBeInTheDocument();
    expect(screen.queryByText("今日广告活动数据")).not.toBeInTheDocument();
    expect(screen.queryByText("推荐清单")).not.toBeInTheDocument();
    expect(screen.queryByText("快照任务")).not.toBeInTheDocument();
  });
});
