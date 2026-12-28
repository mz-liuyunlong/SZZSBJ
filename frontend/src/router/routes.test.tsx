// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AppErrorBoundary from "@/components/errors/AppErrorBoundary";
import ErrorFallbackPage from "@/pages/errors/ErrorFallbackPage";
import {
  TAB_WORKSPACE_STORAGE_KEY,
  TAB_WORKSPACE_VERSION,
} from "@/layouts/useTabWorkspace";
import AppRoutes from "@/router/routes";
import { DEFAULT_BUSINESS_PATH, resolveRoute } from "@/router/routeResolver";
import { DEFAULT_AUTH_USER, type AuthUser } from "@/pages/auth/authTypes";

vi.mock("@/pages/auth/LoginPage", () => ({
  default: ({ onLogin }: { onLogin: (user: AuthUser) => void }) => (
    <button type="button" onClick={() => onLogin(DEFAULT_AUTH_USER)}>
      模拟登录
    </button>
  ),
}));

vi.mock("@/pages/auth/ForgotPasswordPage", () => ({
  default: () => <h1>模拟忘记密码页</h1>,
}));

vi.mock("@/pages/dashboard/DashboardHomePage", () => ({
  default: ({ page }: {
    page: { key: string; title: string };
  }) => (
    <section aria-label="工作台页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
    </section>
  ),
}));

vi.mock("@/pages/ComingSoonPage", () => ({
  default: ({ page }: { page: { status: string; title: string } }) => (
    <section aria-label="统一占位页">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
      <span>功能建设中</span>
    </section>
  ),
}));

vi.mock("@/pages/products/ProductManagementPage", () => ({
  default: ({ page }: { page: { key: string; status: string; title: string } }) => (
    <section aria-label="产品管理页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
    </section>
  ),
}));

vi.mock("@/pages/products/ListingManagementPage", () => ({
  default: ({ page }: { page: { key: string; status: string; title: string } }) => (
    <section aria-label="Listing 管理页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
    </section>
  ),
}));

vi.mock("@/pages/sales/DailySalesPage", () => ({
  default: ({ page }: { page: { key: string; status: string; title: string } }) => (
    <section aria-label="每日销售页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
    </section>
  ),
}));


vi.mock("@/pages/sales/OrderProfitPage", () => ({
  default: ({ page }: { page: { key: string; status: string; title: string } }) => (
    <section aria-label="订单利润页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
    </section>
  ),
}));

vi.mock("@/pages/sales/performance-report/PerformanceReportPage", () => ({
  default: ({ page }: { page: { key: string; status: string; title: string } }) => (
    <section aria-label="运营业绩报表页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
    </section>
  ),
}));



vi.mock("@/pages/operations/OperationLogPage", () => ({
  default: ({ page }: { page: { key: string; status: string; title: string } }) => (
    <section aria-label="运营日志页面壳">
      <h1 aria-label="当前页面">{page.title}</h1>
      <span>{page.key}</span>
      <span aria-label={`页面状态：${page.status}`}>{page.status}</span>
    </section>
  ),
}));


vi.mock("@/layouts/MainLayout", () => ({
  default: function MockMainLayout({
    onLogout,
    renderPage,
  }: {
    onLogout: () => void;
    renderPage: (page: { status: string; title: string }) => ReactNode;
  }) {
    const resolution = resolveRoute(useLocation().pathname);
    return (
      <main aria-label="业务布局">
        <button type="button" onClick={onLogout}>
          模拟退出
        </button>
        {resolution.kind === "allowed" && renderPage(resolution.route.page)}
      </main>
    );
  },
}));

let renderCount = 0;

function ThrowingFixture(): ReactNode {
  renderCount += 1;
  throw new Error(
    "token=secret-token user=private-user env=production stack=internal-stack",
  );
}

beforeEach(() => {
  renderCount = 0;
  sessionStorage.clear();
  localStorage.clear();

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
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
  localStorage.clear();
});

function LocationProbe() {
  return <output aria-label="当前路径">{useLocation().pathname}</output>;
}

function RoutesHarness({ initialLoggedIn }: { initialLoggedIn: boolean }) {
  const [mockLoggedIn, setMockLoggedIn] = useState(initialLoggedIn);
  const [currentUser, setCurrentUser] = useState<AuthUser | undefined>(
    initialLoggedIn ? DEFAULT_AUTH_USER : undefined,
  );
  return (
    <AppRoutes
      mockLoggedIn={mockLoggedIn}
      currentUser={currentUser}
      onLogin={(user) => {
        setCurrentUser(user);
        setMockLoggedIn(true);
      }}
      onLogout={() => {
        setCurrentUser(undefined);
        setMockLoggedIn(false);
      }}
    />
  );
}

const renderRoutes = (path: string, initialLoggedIn = false) =>
  render(
    <MemoryRouter initialEntries={[path]} useTransitions={false}>
      <RoutesHarness initialLoggedIn={initialLoggedIn} />
      <LocationProbe />
    </MemoryRouter>,
  );

describe("AppRoutes", () => {
  it("renders login inside the shared auth layout", () => {
    renderRoutes("/login");

    expect(screen.getByRole("button", { name: "模拟登录" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "掌上便捷" })).toBeVisible();
    expect(screen.getByRole("img", { name: "掌上便捷标识" })).toHaveAttribute(
      "src",
      "/favicon.ico",
    );
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/login");
    expect(sessionStorage.getItem(TAB_WORKSPACE_STORAGE_KEY)).toBeNull();
  });

  it("renders forgot-password inside the same auth layout", () => {
    renderRoutes("/forgot-password");

    expect(screen.getByRole("heading", { name: "模拟忘记密码页" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "掌上便捷" })).toBeVisible();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/forgot-password");
    expect(sessionStorage.getItem(TAB_WORKSPACE_STORAGE_KEY)).toBeNull();
  });

  it("routes a successful mock login to the default business entry", async () => {
    renderRoutes("/login");

    fireEvent.click(screen.getByRole("button", { name: "模拟登录" }));
    await waitFor(() => {
      expect(screen.getByLabelText("当前路径")).toHaveTextContent(DEFAULT_BUSINESS_PATH);
    });
    expect(screen.getByRole("main", { name: "业务布局" })).toBeVisible();
  });

  it("opens the dashboard after login instead of restoring the previous page", async () => {
    const previousPath = "/sales/daily-sales";

    sessionStorage.setItem(
      TAB_WORKSPACE_STORAGE_KEY,
      JSON.stringify({
        version: TAB_WORKSPACE_VERSION,
        openPaths: [DEFAULT_BUSINESS_PATH, previousPath],
        activePath: previousPath,
      }),
    );

    renderRoutes(previousPath);

    expect(
      await screen.findByRole("button", { name: "模拟登录" }),
    ).toBeVisible();

    fireEvent.click(
      screen.getByRole("button", { name: "模拟登录" }),
    );

    await waitFor(() => {
      expect(screen.getByLabelText("当前路径")).toHaveTextContent(
        DEFAULT_BUSINESS_PATH,
      );
    });

    expect(
      screen.getByRole("heading", { name: "当前页面" }),
    ).toHaveTextContent("工作台");

    expect(sessionStorage.getItem(TAB_WORKSPACE_STORAGE_KEY))
      .toBeNull();
  });


it("redirects unauthenticated business visits to login", async () => {
    renderRoutes("/finance/ad-bill");

    expect(await screen.findByRole("button", { name: "模拟登录" })).toBeVisible();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/login");
  });

  it("does not restore mock auth in a new runtime", async () => {
    const { unmount } = renderRoutes(DEFAULT_BUSINESS_PATH, true);
    expect(screen.getByRole("main", { name: "业务布局" })).toBeVisible();

    unmount();
    renderRoutes(DEFAULT_BUSINESS_PATH);
    expect(await screen.findByRole("button", { name: "模拟登录" })).toBeVisible();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/login");
  });

  it("renders the default route and rejects hidden business routes", async () => {
  const { unmount } = renderRoutes(DEFAULT_BUSINESS_PATH, true);
  expect(screen.getByRole("main", { name: "业务布局" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent(
    "工作台",
  );
  expect(screen.getByText("dashboard_today_sales")).toBeVisible();

  unmount();
  renderRoutes("/data-center/documentation", true);
  await waitFor(() => {
    expect(screen.getByLabelText("当前路径")).toHaveTextContent(
      "/dashboard",
    );
  });
  expect(screen.getByRole("main", { name: "业务布局" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent(
    "工作台",
  );
  expect(screen.queryByLabelText("页面状态：hidden")).not.toBeInTheDocument();
});

it("uses the approved product page shells for their resolved navigation pages", () => {
    const { unmount } = renderRoutes("/products/management", true);

    expect(screen.getByRole("region", { name: "产品管理页面壳" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent(
      "产品管理",
    );
    expect(screen.getByText("products_product_management")).toBeVisible();
    expect(screen.getByLabelText("页面状态：planned")).toHaveTextContent(
      "planned",
    );
    expect(screen.queryByRole("region", { name: "统一占位页" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent(
      "/products/management",
    );

    unmount();
    renderRoutes("/products/listing-management", true);
    expect(screen.getByRole("region", { name: "Listing 管理页面壳" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent("Listing管理");
    expect(screen.getByText("products_listing_management")).toBeVisible();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/products/listing-management");
  });

  it("uses the approved sales page shells for their resolved navigation pages", () => {
    const { unmount } = renderRoutes("/sales/daily-sales", true);

    expect(screen.getByRole("region", { name: "每日销售页面壳" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent("每日销售");
    expect(screen.getByText("sales_daily_sales")).toBeVisible();
    expect(screen.getByLabelText("页面状态：planned")).toHaveTextContent("planned");
    expect(screen.queryByRole("region", { name: "统一占位页" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/sales/daily-sales");

    unmount();
    const profitView = renderRoutes("/sales/order-profit", true);
    expect(screen.getByRole("region", { name: "订单利润页面壳" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent("订单利润");
    expect(screen.getByText("sales_order_profit")).toBeVisible();
    expect(screen.getByLabelText("页面状态：planned")).toHaveTextContent("planned");
    expect(screen.queryByRole("region", { name: "统一占位页" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "每日销售页面壳" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/sales/order-profit");

    profitView.unmount();
    renderRoutes("/sales/performance-report", true);
    expect(screen.getByRole("region", { name: "运营业绩报表页面壳" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent("运营业绩报表");
    expect(screen.getByText("sales_performance_report")).toBeVisible();
    expect(screen.getByLabelText("页面状态：building")).toHaveTextContent("building");
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/sales/performance-report");
  });

  it("guards direct 运营业绩报表 route with both report and order-profit page permissions", () => {
    const renderForPermissions = (permissions: string[]) => render(
      <MemoryRouter initialEntries={["/sales/performance-report"]} useTransitions={false}>
        <AppRoutes
          mockLoggedIn
          currentUser={{ ...DEFAULT_AUTH_USER, permissions }}
          onLogin={vi.fn()}
          onLogout={vi.fn()}
        />
        <LocationProbe />
      </MemoryRouter>,
    );

    const reportOnly = renderForPermissions(["page:sales:performance-report:view"]);
    expect(screen.queryByRole("region", { name: "运营业绩报表页面壳" }))
      .not.toBeInTheDocument();
    expect(screen.getByLabelText("当前路径")).not.toHaveTextContent("/sales/performance-report");
    reportOnly.unmount();

    const orderProfitOnly = renderForPermissions(["page:sales:order-profit:view"]);
    expect(screen.queryByRole("region", { name: "运营业绩报表页面壳" }))
      .not.toBeInTheDocument();
    expect(screen.getByLabelText("当前路径")).not.toHaveTextContent("/sales/performance-report");
    orderProfitOnly.unmount();

    renderForPermissions([
      "page:sales:performance-report:view",
      "page:sales:order-profit:view",
    ]);
    expect(screen.getByRole("region", { name: "运营业绩报表页面壳" })).toBeVisible();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/sales/performance-report");
  });


  it("uses the operations log page shell for its resolved navigation page", () => {
    renderRoutes("/operations/log", true);

    expect(screen.getByRole("region", { name: "运营日志页面壳" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "当前页面" })).toHaveTextContent("运营日志");
    expect(screen.getByText("operations_log")).toBeVisible();
    expect(screen.getByLabelText("页面状态：planned")).toHaveTextContent("planned");
    expect(screen.queryByRole("region", { name: "统一占位页" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/operations/log");
  });


  it("redirects logged-in auth routes to the default business entry", async () => {
    const { unmount } = renderRoutes("/login", true);
    await waitFor(() => {
      expect(screen.getByLabelText("当前路径")).toHaveTextContent(DEFAULT_BUSINESS_PATH);
    });

    unmount();
    renderRoutes("/forgot-password", true);
    await waitFor(() => {
      expect(screen.getByLabelText("当前路径")).toHaveTextContent(DEFAULT_BUSINESS_PATH);
    });
  });

  it("shows a 404 for unknown paths and returns to the default business entry", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderRoutes("/unknown", true);

    expect(screen.getByRole("main", { name: "404错误页面" })).toBeVisible();
    expect(screen.getByText("页面不存在")).toBeVisible();
    expect(screen.getByLabelText("当前路径")).toHaveTextContent("/unknown");

    fireEvent.click(screen.getByRole("button", { name: "返回首页" }));

    await waitFor(() =>
      expect(screen.getByLabelText("当前路径")).toHaveTextContent(DEFAULT_BUSINESS_PATH),
    );
    expect(screen.getByRole("main", { name: "业务布局" })).toBeVisible();
    expect(sessionStorage.getItem(TAB_WORKSPACE_STORAGE_KEY)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("AppErrorBoundary", () => {
  it.each(["/login", DEFAULT_BUSINESS_PATH])(
    "shows the same safe fallback for a render error at %s",
    (path) => {
      const fetchMock = vi.fn();
      vi.stubGlobal("fetch", fetchMock);
      vi.spyOn(console, "error").mockImplementation(() => undefined);
      const view = render(
        <MemoryRouter initialEntries={[path]}>
          <AppErrorBoundary>
            <ThrowingFixture />
          </AppErrorBoundary>
        </MemoryRouter>,
      );

      expect(screen.getByRole("main", { name: "500错误页面" })).toBeVisible();
      expect(screen.getByText("页面暂时无法显示")).toBeVisible();
      expect(document.body).not.toHaveTextContent("secret-token");
      expect(document.body).not.toHaveTextContent("private-user");
      expect(document.body).not.toHaveTextContent("production");
      expect(document.body).not.toHaveTextContent("internal-stack");
      expect(sessionStorage.getItem(TAB_WORKSPACE_STORAGE_KEY)).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();

      const settledRenderCount = renderCount;
      view.rerender(
        <MemoryRouter initialEntries={[path]}>
          <AppErrorBoundary>
            <ThrowingFixture />
          </AppErrorBoundary>
        </MemoryRouter>,
      );
      expect(renderCount).toBe(settledRenderCount);
    },
  );

  it("returns the 500 fallback to the safe default entry without a request", () => {
    const fetchMock = vi.fn();
    const onReset = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    render(
      <MemoryRouter initialEntries={["/unknown"]}>
        <ErrorFallbackPage onReset={onReset} />
        <LocationProbe />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByRole("button", { name: "返回首页" }));

    expect(screen.getByLabelText("当前路径")).toHaveTextContent(DEFAULT_BUSINESS_PATH);
    expect(onReset).toHaveBeenCalledOnce();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
