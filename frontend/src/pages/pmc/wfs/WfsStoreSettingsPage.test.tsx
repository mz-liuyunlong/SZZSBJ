// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { backendRequest } from "@/api/backendApi";
import type { NavigationPage } from "@/config/navigation";
import WfsStoreSettingsPage from "./WfsStoreSettingsPage";
import { sourceLabel, type StoreDefaultsList, type StoreDefaultsRow } from "./storeSettingsApi";

vi.mock("@/api/backendApi", () => ({ backendRequest: vi.fn(), BackendRequestError: class extends Error {} }));

beforeEach(() => {
  window.matchMedia ??= vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() });
});
afterEach(() => { cleanup(); vi.mocked(backendRequest).mockReset(); });

const page = { key: "pmc_wfs_store_settings", title: "WFS 店铺设置", path: "/pmc/settings/wfs/stores" } as unknown as NavigationPage;
const row = (overrides: Partial<StoreDefaultsRow> = {}): StoreDefaultsRow => ({
  store_id: "9900000001", store_name: "测试店 A", source_account_ref: "acct-test", transport: "LTL", ship_date_offset: 15,
  pallet_boxes: 16, mixed_boxes: 0, carrier_opt: "own", its: false, return_address: null, level: "default", updated_by: null, updated_by_name: null, updated_at: null,
  ...overrides,
});
const list = (canManage: boolean): StoreDefaultsList => ({
  common: [row({ store_id: "*", store_name: "全部店铺通用", level: "common", return_address: { address_line1: "100 Test Way", city: "Testville", state_code: "CA", postal_code: "90000", country_code: "US" }, updated_by: "7", updated_by_name: "张三", updated_at: "2026-12-08T01:00:00Z" })],
  items: [row({ level: "common" }), row({ store_id: "9900000002", store_name: "测试店 B", level: "store", transport: "SMALL_PARCEL", its: true })],
  can_manage: canManage,
});
const renderPage = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><WfsStoreSettingsPage page={page} /></QueryClientProvider>);

test("source label tells store / common / system default apart", () => {
  expect(sourceLabel(row({ store_id: "*", level: "default" })).text).toBe("系统默认");
  expect(sourceLabel(row({ store_id: "*", level: "common" })).text).toBe("已设置");
  expect(sourceLabel(row({ level: "store" })).text).toBe("本店铺");
  expect(sourceLabel(row({ level: "common" })).text).toBe("沿用通用");
  expect(sourceLabel(row({ level: "default" })).text).toBe("沿用通用（系统默认）");
});

test("lists the common row first, then the stores; read-only without the manage permission", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: list(false), meta: {} } as never);
  renderPage();
  expect(await screen.findByText("全部店铺通用")).toBeInTheDocument();
  expect(vi.mocked(backendRequest).mock.calls[0][0]).toBe("/api/pmc/wfs/store-settings");
  const rows = screen.getAllByRole("row").slice(1);
  expect(within(rows[0]).getByText("全部店铺通用")).toBeInTheDocument();
  expect(within(rows[0]).getByText("100 Test Way, Testville, CA 90000")).toBeInTheDocument();
  expect(within(rows[0]).getByText("张三")).toBeInTheDocument(); // 姓名，不是账号编号
  expect(within(rows[0]).queryByText("7")).not.toBeInTheDocument();
  expect(within(rows[1]).getByText("沿用通用")).toBeInTheDocument();
  expect(within(rows[2]).getByText("本店铺")).toBeInTheDocument();
  expect(within(rows[2]).getByText("小包裹")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^编\s*辑$/ })).not.toBeInTheDocument();
  expect(screen.getAllByText("只读")).toHaveLength(3);
  expect(screen.getByText(/只能查看/)).toBeInTheDocument();
});

test("editing a store saves its own row with the full address", async () => {
  vi.mocked(backendRequest).mockResolvedValue({ data: list(true), meta: {} } as never);
  renderPage();
  await screen.findByText("测试店 A");
  fireEvent.click(screen.getAllByRole("button", { name: /^编\s*辑$/ })[1]);
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("街道地址"), { target: { value: "200 Sample Rd" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
  expect(await within(dialog).findByText("请填写城市")).toBeInTheDocument(); // 填了一项就要填全
  fireEvent.change(within(dialog).getByLabelText("城市"), { target: { value: "Sampletown" } });
  fireEvent.change(within(dialog).getByLabelText("州代码"), { target: { value: "tx" } });
  fireEvent.change(within(dialog).getByLabelText("邮编"), { target: { value: "75000" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
  await vi.waitFor(() => expect(vi.mocked(backendRequest).mock.calls.some(([, init]) => init?.method === "PUT")).toBe(true));
  const [url, init] = vi.mocked(backendRequest).mock.calls.find(([, i]) => i?.method === "PUT")!;
  expect(url).toBe("/api/pmc/wfs/store-settings/9900000001");
  expect(JSON.parse(String(init?.body))).toMatchObject({
    transport: "LTL", ship_date_offset: 15, pallet_boxes: 16, mixed_boxes: 0, carrier_opt: "own", its: false,
    return_address: { address_line1: "200 Sample Rd", city: "Sampletown", state_code: "TX", postal_code: "75000", country_code: "US" },
  });
  expect(JSON.parse(String(init?.body))).not.toHaveProperty("source_account_ref"); // only the common row sends it
});
