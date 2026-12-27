/**
 * ALERT-03B offline Playwright evidence.
 *
 * Runs against the local Vite dev server with all `/api/**` calls intercepted;
 * no real backend, database, external API, or network access is used.
 * Screenshots are written to `docs/delivery/alert-03b-screenshots/`.
 */
import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const VIEW = "page:sales:performance-report:view";
const ORDER = "page:sales:order-profit:view";
const VIEW_ALL = "action:sales:performance-report:view-all";
const GROSS = "field:sales:order-profit:gross-profit";
const MARGIN = "field:sales:order-profit:profit-margin";

const SHOTS_DIR = path.resolve(process.cwd(), "..", "docs", "delivery", "alert-03b-screenshots");

type Totals = {
  rows: number;
  sales: string | null;
  order_profit: string | null;
  margin_pct: string | null;
  ads: string | null;
  sem: string | null;
  ads_including_sem: string | null;
  missing: Record<string, number>;
  warnings: string[];
};

type Rank = { rank: number; key: string | null; totals: Totals };
type TrendPoint = { date_la: string; totals: Totals };
type Currency = {
  currency_code: string;
  current: Totals | null;
  previous: Totals | null;
  change_pct: { sales: string | null; order_profit: string | null; ads_including_sem: string | null };
  trend: TrendPoint[];
  stores: Rank[];
  owners: Rank[];
};
type ReportData = {
  period: "day" | "week" | "month";
  start_date_la: string;
  end_date_la: string;
  previous_start_date_la: string;
  previous_end_date_la: string;
  can_view_all: boolean;
  can_view_profit: boolean;
  can_view_margin: boolean;
  options: { stores: { store_id: string; store_name: string | null }[]; owners: string[] };
  warnings: string[];
  currencies: Currency[];
};

const totals = (patch: Partial<Totals> = {}): Totals => ({
  rows: 12,
  sales: "54196.90",
  order_profit: "9739.38",
  margin_pct: "17.9704",
  ads: "4600.00",
  sem: "447.43",
  ads_including_sem: "5047.43",
  missing: {},
  warnings: [],
  ...patch,
});

const previousTotals = (patch: Partial<Totals> = {}): Totals => totals({
  rows: 10,
  sales: "48000.00",
  order_profit: "8500.00",
  margin_pct: "17.7083",
  ads: "3900.00",
  sem: "400.00",
  ads_including_sem: "4300.00",
  ...patch,
});

const storeA = totals({
  rows: 7,
  sales: "32100.00",
  order_profit: "5900.10",
  margin_pct: "18.3807",
  ads: "2800.00",
  sem: "200.00",
  ads_including_sem: "3000.00",
  missing: { incomplete_cost: 1 },
  warnings: ["1 行成本不完整"],
});

const storeB = totals({
  rows: 5,
  sales: "22096.90",
  order_profit: "3839.28",
  margin_pct: "17.3747",
  ads: "1800.00",
  sem: "247.43",
  ads_including_sem: "2047.43",
  missing: { gross_profit_amount: 1 },
  warnings: ["本币种有 1 行缺少订单利润，汇总仅计入已知金额。"],
});

const usdCurrency = (patch: Partial<Currency> = {}): Currency => ({
  currency_code: "USD",
  current: totals({
    missing: { gross_profit_amount: 1, incomplete_cost: 1 },
    warnings: [
      "本币种有 1 行缺少订单利润，汇总仅计入已知金额。",
      "1 行成本不完整",
    ],
  }),
  previous: previousTotals(),
  change_pct: {
    sales: "12.91020833",
    order_profit: "14.58094118",
    ads_including_sem: "17.38116279",
  },
  trend: [
    {
      date_la: "2026-12-24",
      totals: totals({
        missing: { gross_profit_amount: 1, incomplete_cost: 1 },
        warnings: [
          "本币种有 1 行缺少订单利润，汇总仅计入已知金额。",
          "1 行成本不完整",
        ],
      }),
    },
  ],
  stores: [
    { rank: 1, key: "9001", totals: storeA },
    { rank: 2, key: "9002", totals: storeB },
  ],
  owners: [
    { rank: 1, key: "张三", totals: storeA },
    { rank: 2, key: "李四", totals: storeB },
  ],
  ...patch,
});

const baseReport = (patch: Partial<ReportData> = {}): ReportData => ({
  period: "day",
  start_date_la: "2026-12-24",
  end_date_la: "2026-12-24",
  previous_start_date_la: "2026-12-23",
  previous_end_date_la: "2026-12-23",
  can_view_all: true,
  can_view_profit: true,
  can_view_margin: true,
  options: {
    stores: [
      { store_id: "9001", store_name: "美国一店" },
      { store_id: "9002", store_name: "美国二店" },
    ],
    owners: ["张三", "李四"],
  },
  warnings: [
    "当期有 2 行币种异常，仅统计美元指标。",
    "上期有 1 行币种异常，仅统计美元指标。",
  ],
  currencies: [usdCurrency()],
  ...patch,
});

const restrictedTotals = (patch: Partial<Totals> = {}): Totals => totals({
  rows: 1,
  sales: "80.00",
  order_profit: null,
  margin_pct: null,
  ads: null,
  sem: null,
  ads_including_sem: null,
  missing: {},
  warnings: [],
  ...patch,
});

const restrictedReport = (patch: Partial<ReportData> = {}): ReportData => {
  const current = restrictedTotals();
  return baseReport({
    can_view_all: false,
    can_view_profit: false,
    can_view_margin: false,
    options: {
      stores: [{ store_id: "9001", store_name: "美国一店" }],
      owners: [],
    },
    warnings: [],
    currencies: [usdCurrency({
      current,
      previous: null,
      change_pct: { sales: null, order_profit: null, ads_including_sem: null },
      trend: [{ date_la: "2026-12-24", totals: current }],
      stores: [{ rank: 1, key: "9001", totals: current }],
      owners: [],
    })],
    ...patch,
  });
};

const marginRevokedReport = (): ReportData => {
  const current = totals({
    rows: 2,
    sales: "80.00",
    order_profit: "10.00",
    margin_pct: null,
    ads: "2.00",
    sem: "0.50",
    ads_including_sem: "2.50",
    missing: {},
    warnings: [],
  });
  return baseReport({
    can_view_all: true,
    can_view_profit: true,
    can_view_margin: false,
    options: baseReport().options,
    warnings: [],
    currencies: [usdCurrency({
      current,
      previous: null,
      change_pct: { sales: null, order_profit: null, ads_including_sem: null },
      trend: [{ date_la: "2026-12-24", totals: current }],
      stores: [{ rank: 1, key: "9001", totals: current }],
      owners: [{ rank: 1, key: "张三", totals: current }],
    })],
  });
};

const longChartTotals = (patch: Partial<Totals> = {}): Totals => totals({
  rows: 5,
  sales: "1234567.89",
  order_profit: "234567.89",
  margin_pct: "18.9974",
  ads: "40000.00",
  sem: "5000.00",
  ads_including_sem: "45000.00",
  missing: {},
  warnings: [],
  ...patch,
});

const longChartReport: ReportData = baseReport({
  period: "week",
  start_date_la: "2026-12-12",
  end_date_la: "2026-12-18",
  previous_start_date_la: "2026-12-05",
  previous_end_date_la: "2026-12-11",
  warnings: [],
  currencies: [usdCurrency({
    current: longChartTotals(),
    previous: longChartTotals({
      sales: "987654.32",
      order_profit: "200000.00",
      margin_pct: "20.25",
      ads: "35000.00",
      sem: "4000.00",
      ads_including_sem: "39000.00",
    }),
    change_pct: {
      sales: "25.00",
      order_profit: "17.28",
      ads_including_sem: "15.38",
    },
    trend: [
      "2026-12-12",
      "2026-12-13",
      "2026-12-14",
      "2026-12-15",
      "2026-12-16",
    ].map((date, index) => ({
      date_la: date,
      totals: longChartTotals({
        rows: 1,
        sales: `${120000 + index * 50000}.12`,
        order_profit: `${20000 + index * 9000}.34`,
        margin_pct: `${15 + index}.25`,
        ads: "8000.00",
        sem: "1000.00",
        ads_including_sem: "9000.00",
      }),
    })),
    stores: [
      { rank: 1, key: "9001", totals: longChartTotals({ rows: 3, sales: "700000.00" }) },
      { rank: 2, key: "9002", totals: longChartTotals({ rows: 2, sales: "534567.89" }) },
    ],
    owners: [
      { rank: 1, key: "张三", totals: longChartTotals({ rows: 3, sales: "700000.00" }) },
      { rank: 2, key: "李四", totals: longChartTotals({ rows: 2, sales: "534567.89" }) },
    ],
  })],
});

const hiddenChartReport: ReportData = restrictedReport({
  can_view_all: false,
  options: baseReport().options,
  warnings: [],
  currencies: [usdCurrency({
    current: longChartTotals({
      sales: "1234567.89",
      order_profit: null,
      margin_pct: null,
      ads: null,
      sem: null,
      ads_including_sem: null,
    }),
    previous: null,
    change_pct: { sales: null, order_profit: null, ads_including_sem: null },
    trend: [
      {
        date_la: "2026-12-24",
        totals: longChartTotals({
          rows: 1,
          sales: "1234567.89",
          order_profit: null,
          margin_pct: null,
          ads: null,
          sem: null,
          ads_including_sem: null,
        }),
      },
    ],
    stores: [{ rank: 1, key: "9001", totals: longChartTotals({ rows: 1, sales: "1234567.89", order_profit: null, margin_pct: null, ads: null, sem: null, ads_including_sem: null }) }],
    owners: [],
  })],
});

const authUser = (permissions: string[]) => ({
  id: 7,
  username: "synthetic-alert03b",
  display_name: "联调测试员",
  email: "synthetic@example.invalid",
  is_super_admin: false,
  role_keys: ["operator"],
  role_names: ["运营"],
  permissions,
});

interface MockOptions {
  permissions: string[];
  report?: ReportData;
  reportError?: { status: number; code: string; message: string };
}

async function mockApi(page: Page, options: MockOptions) {
  const reportRequests: { url: URL; method: string }[] = [];
  await page.addInitScript(() => {
    localStorage.setItem("szzsbj_auth_token", "synthetic-alert03b-token");
  });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) {
      await route.fallback();
      return;
    }
    if (url.pathname === "/api/auth/me") {
      await route.fulfill({
        json: {
          success: true,
          data: authUser(options.permissions),
          error: null,
          meta: null,
          request_id: "alert03b-auth",
        },
      });
      return;
    }
    if (url.pathname === "/api/sales/performance-report") {
      reportRequests.push({ url, method: route.request().method() });
      if (options.reportError) {
        await route.fulfill({
          status: options.reportError.status,
          json: {
            success: false,
            data: null,
            error: {
              code: options.reportError.code,
              message: options.reportError.message,
              details: {},
            },
            meta: null,
            request_id: "alert03b-error",
          },
        });
        return;
      }
      await route.fulfill({
        json: {
          success: true,
          data: options.report ?? baseReport(),
          error: null,
          meta: null,
          request_id: "alert03b-report",
        },
      });
      return;
    }
    await route.fulfill({
      json: { success: true, data: null, error: null, meta: null, request_id: "alert03b-other" },
    });
  });
  return reportRequests;
}

interface StatefulResponse {
  report?: ReportData;
  error?: { status: number; code: string; message: string };
  delayMs?: number;
}

interface StatefulAuthResponse {
  permissions?: string[];
  status?: number;
  delayMs?: number;
}

interface StatefulApiOptions {
  permissions?: string[];
  authRespond?: (url: URL) => StatefulAuthResponse;
  respond: (url: URL) => StatefulResponse;
}

async function mockStatefulApi(
  page: Page,
  options: StatefulApiOptions,
) {
  fs.mkdirSync(SHOTS_DIR, { recursive: true });
  const reportRequests: { url: URL; method: string }[] = [];
  const authRequests: URL[] = [];
  await page.addInitScript(() => {
    localStorage.setItem("szzsbj_auth_token", "synthetic-alert03b-token");
  });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) {
      await route.fallback();
      return;
    }
    if (url.pathname === "/api/auth/me") {
      authRequests.push(url);
      const authResponse = options.authRespond
        ? options.authRespond(url)
        : { permissions: options.permissions ?? [] };
      await new Promise((resolve) => setTimeout(resolve, authResponse.delayMs ?? 0));
      if (authResponse.status && authResponse.status >= 400) {
        await route.fulfill({
          status: authResponse.status,
          json: {
            success: false,
            data: null,
            error: { code: "INTERNAL_ERROR", message: "auth fixture failure", details: {} },
            meta: null,
            request_id: "alert03b-auth-error",
          },
        });
        return;
      }
      await route.fulfill({
        json: {
          success: true,
          data: authUser(authResponse.permissions ?? options.permissions ?? []),
          error: null,
          meta: null,
          request_id: "alert03b-auth",
        },
      });
      return;
    }
    if (url.pathname === "/api/sales/performance-report") {
      reportRequests.push({ url, method: route.request().method() });
      const response = options.respond(url);
      await new Promise((resolve) => setTimeout(resolve, response.delayMs ?? 80));
      if (response.error) {
        await route.fulfill({
          status: response.error.status,
          json: {
            success: false,
            data: null,
            error: {
              code: response.error.code,
              message: response.error.message,
              details: {},
            },
            meta: null,
            request_id: "alert03b-error",
          },
        });
        return;
      }
      await route.fulfill({
        json: {
          success: true,
          data: response.report ?? baseReport(),
          error: null,
          meta: null,
          request_id: "alert03b-report",
        },
      });
      return;
    }
    await route.fulfill({
      json: { success: true, data: null, error: null, meta: null, request_id: "alert03b-other" },
    });
  });
  return { reportRequests, authRequests };
}

async function openReport(page: Page) {
  await page.goto("/#/sales/performance-report");
  await expect(page.getByRole("heading", { level: 3, name: "运营业绩报表" })).toBeVisible();
  await expect(page.getByRole("search", { name: "运营业绩报表筛选" })).toBeVisible();
}

async function waitForChart(page: Page) {
  const chart = page.locator(".performance-report__chart canvas").first();
  await expect(chart).toBeVisible();
}

async function assertNoHorizontalOverflow(page: Page, width: number, height = 900) {
  await page.setViewportSize({ width, height });
  await page.waitForTimeout(150);
  const result = await page.evaluate(() => {
    const root = document.querySelector<HTMLElement>(".performance-report");
    const shellContent = document.querySelector<HTMLElement>(".page-shell__content");
    const pageShell = document.querySelector<HTMLElement>(".page-shell");
    const rootRect = root?.getBoundingClientRect();
    const clipped = Array.from(document.querySelectorAll<HTMLElement>(
      ".performance-report__page-header, .performance-report__toolbar-card, .performance-report__metric-card, .performance-report__card, .performance-report__summary",
    ))
      .filter((element) => {
        const rect = element.getBoundingClientRect();
        return Boolean(rootRect)
          && rect.width > 0
          && (rect.left < rootRect!.left - 1 || rect.right > rootRect!.right + 1);
      })
      .map((element) => element.className);
    const offenders = root && rootRect
      ? Array.from(root.querySelectorAll<HTMLElement>("*"))
          .map((element) => {
            const rect = element.getBoundingClientRect();
            return {
              tag: element.tagName,
              cls: typeof element.className === "string" ? element.className.slice(0, 90) : "",
              left: Math.round(rect.left),
              right: Math.round(rect.right),
              width: Math.round(rect.width),
              scrollWidth: element.scrollWidth,
              clientWidth: element.clientWidth,
            };
          })
          .filter((item) => item.width > 0
            && (item.right > rootRect.right + 1 || item.left < rootRect.left - 1))
          .slice(0, 15)
      : [];
    return {
      innerWidth: window.innerWidth,
      docScrollWidth: document.documentElement.scrollWidth,
      bodyScrollWidth: document.body.scrollWidth,
      rootScrollWidth: root?.scrollWidth ?? 0,
      rootClientWidth: root?.clientWidth ?? 0,
      shellScrollWidth: shellContent?.scrollWidth ?? 0,
      shellClientWidth: shellContent?.clientWidth ?? 0,
      pageShellScrollWidth: pageShell?.scrollWidth ?? 0,
      pageShellClientWidth: pageShell?.clientWidth ?? 0,
      clipped,
      offenders,
    };
  });
  expect(result.innerWidth, JSON.stringify(result)).toBe(width);
  expect(result.docScrollWidth, JSON.stringify(result)).toBeLessThanOrEqual(width + 1);
  expect(result.bodyScrollWidth, JSON.stringify(result)).toBeLessThanOrEqual(width + 1);
  expect(result.rootScrollWidth, JSON.stringify(result)).toBeLessThanOrEqual(result.rootClientWidth + 1);
  expect(result.shellScrollWidth, JSON.stringify(result)).toBeLessThanOrEqual(result.shellClientWidth + 1);
  expect(result.pageShellScrollWidth, JSON.stringify(result)).toBeLessThanOrEqual(result.pageShellClientWidth + 1);
  expect(result.clipped, JSON.stringify(result)).toEqual([]);
}

async function captureFull(page: Page, width: number, filename: string) {
  fs.mkdirSync(SHOTS_DIR, { recursive: true });
  await page.setViewportSize({ width, height: 900 });
  await page.waitForTimeout(150);
  const contentHeight = await page.evaluate(() => {
    const root = document.querySelector<HTMLElement>(".performance-report");
    return root ? root.scrollHeight : document.documentElement.scrollHeight;
  });
  const height = Math.max(900, Math.min(6000, contentHeight + 260));
  await page.setViewportSize({ width, height });
  await page.waitForTimeout(450);
  await page.evaluate(() => {
    const root = document.querySelector<HTMLElement>(".performance-report");
    if (root) root.scrollTop = 0;
    window.scrollTo(0, 0);
  });
  await page.screenshot({ path: path.join(SHOTS_DIR, filename) });
}

async function collapseSidebarForNarrowScreenshot(page: Page) {
  const collapseButton = page.getByRole("button", { name: "折叠侧边栏" });
  if (await collapseButton.count()) {
    await collapseButton.click();
    await page.waitForTimeout(400);
  }
}

async function assertSingleReadOnlyReportRequest(
  requests: { url: URL; method: string }[],
  expectedPeriod: string,
) {
  expect(requests.length).toBeGreaterThanOrEqual(1);
  const first = requests[0];
  expect(first.method).toBe("GET");
  expect(first.url.searchParams.get("period")).toBe(expectedPeriod);
  expect(first.url.searchParams.get("start_date_la")).toBeTruthy();
  expect(first.url.searchParams.get("end_date_la")).toBeTruthy();
  expect(first.url.searchParams.has("currency")).toBe(false);
  expect(first.url.searchParams.has("currency_code")).toBe(false);
  return first.url.searchParams;
}

test.describe.configure({ mode: "serial" });

test("授权人员全部视图：日报 KPI、趋势、店铺与负责人排名、数据质量、1280/375 无横向溢出", async ({ page }) => {
  const requests = await mockApi(page, {
    permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    report: baseReport(),
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await waitForChart(page);

  const firstParams = await assertSingleReadOnlyReportRequest(requests, "day");
  expect(firstParams.has("owner_ref")).toBe(false);
  expect(firstParams.has("store_id")).toBe(false);

  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "店铺" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "币种" })).toHaveCount(0);
  await expect(page.getByText("全部业绩视图").first()).toBeVisible();
  await expect(page.getByText("币种异常提示")).toBeVisible();
  await expect(page.getByText("当期有 2 行币种异常，仅统计美元指标。")).toBeVisible();
  await expect(page.getByText("上期有 1 行币种异常，仅统计美元指标。")).toBeVisible();

  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await expect(page.getByText("$9,739.38").first()).toBeVisible();
  await expect(page.getByText("$5,047.43").first()).toBeVisible();
  await expect(page.getByText("17.97%").first()).toBeVisible();
  await expect(page.getByText("环比 +12.91%")).toBeVisible();
  await expect(page.getByText("环比 +14.58%")).toBeVisible();
  await expect(page.getByText("环比 +17.38%")).toBeVisible();
  await expect(page.getByText("上期 $48,000.00")).toBeVisible();

  await expect(page.getByText("负责人业绩及排名（USD）")).toBeVisible();
  await expect(page.getByText("美国一店").first()).toBeVisible();
  await expect(page.getByText("张三").first()).toBeVisible();
  await expect(page.getByText("本币种有 1 行缺少订单利润，汇总仅计入已知金额。").first()).toBeVisible();
  await expect(page.getByText("1 行成本不完整").first()).toBeVisible();
  await expect(page.getByText("数据质量提示（USD）")).toBeVisible();

  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-view-all-1280.png");
  await assertNoHorizontalOverflow(page, 375);
  await collapseSidebarForNarrowScreenshot(page);
  await assertNoHorizontalOverflow(page, 375);
  for (const tagText of ["当期 2026-12-24 ~ 2026-12-24", "上期 2026-12-23 ~ 2026-12-23"]) {
    await expect(page.getByText(tagText, { exact: true })).toBeVisible();
    await expect(page.getByText(tagText, { exact: true })).toBeInViewport();
  }
  await captureFull(page, 375, "alert-03b-view-all-375.png");
});

test("普通运营本人视图：无负责人筛选和负责人排名，1280/375 无横向溢出", async ({ page }) => {
  const report = baseReport({
    can_view_all: false,
    options: {
      stores: baseReport().options.stores,
      owners: [],
    },
    currencies: [usdCurrency({
      owners: [{ rank: 1, key: "本人", totals: totals() }],
    })],
  });
  const requests = await mockApi(page, {
    permissions: [VIEW, ORDER, GROSS, MARGIN],
    report,
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await waitForChart(page);

  const firstParams = await assertSingleReadOnlyReportRequest(requests, "day");
  expect(firstParams.has("owner_ref")).toBe(false);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
  await expect(page.getByText("本人", { exact: true })).toHaveCount(0);
  await expect(page.getByText("本人数据视图").first()).toBeVisible();
  await expect(page.getByText("本人视图不展示负责人排名与他人数据；如需查看全部负责人业绩，请联系管理员授予「查看全部运营业绩」权限。").last()).toBeVisible();

  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-self-1280.png");
  await assertNoHorizontalOverflow(page, 375);
  await collapseSidebarForNarrowScreenshot(page);
  await assertNoHorizontalOverflow(page, 375);
  await captureFull(page, 375, "alert-03b-self-375.png");
});

test("空集仍展示顶层 warnings 与空状态，不显示 0 金额", async ({ page }) => {
  const warnings = [
    "当期有 2 行币种异常，仅统计美元指标。",
    "上期有 1 行币种异常，仅统计美元指标。",
  ];
  await mockApi(page, {
    permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    report: baseReport({ currencies: [], warnings }),
  });
  await openReport(page);
  await expect(page.getByText("当前筛选下暂无运营业绩数据")).toBeVisible();
  await expect(page.getByText("币种异常提示")).toBeVisible();
  for (const warning of warnings) {
    await expect(page.getByText(warning)).toBeVisible();
  }
  await expect(page.getByText("$0.00")).toHaveCount(0);
  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-empty-with-warnings-1280.png");
});

test("混币或不可比环比显示 —，不伪造 0 或美元金额", async ({ page }) => {
  const mixed = baseReport({
    warnings: ["当期有 1 行币种异常，仅统计美元指标。"],
    currencies: [usdCurrency({
      current: totals({
        rows: 1,
        sales: "25.00",
        order_profit: null,
        margin_pct: null,
        ads: null,
        sem: null,
        ads_including_sem: null,
        missing: { gross_profit_amount: 1, currency_mismatch: 1 },
        warnings: [],
      }),
      previous: totals({
        rows: 1,
        sales: "25.00",
        order_profit: "5.00",
        margin_pct: "20.00",
        ads: "6.00",
        sem: "0.00",
        ads_including_sem: "6.00",
        missing: {},
        warnings: [],
      }),
      change_pct: { sales: "0.00", order_profit: null, ads_including_sem: null },
      trend: [],
      stores: [],
      owners: [],
    })],
  });
  await mockApi(page, {
    permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    report: mixed,
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();

  const salesCard = page.getByRole("group", { name: "销售额指标" });
  await expect(salesCard.getByText("$25.00", { exact: true })).toBeVisible();
  await expect(salesCard.getByText("环比 0.00%")).toBeVisible();
  const profitCard = page.getByRole("group", { name: "订单利润指标" });
  await expect(profitCard.getByText("—").first()).toBeVisible();
  await expect(profitCard.getByText("环比 —")).toBeVisible();
  await expect(profitCard.getByText("上期 $5.00")).toBeVisible();
  await expect(profitCard.getByText("$0.00")).toHaveCount(0);
  const adsCard = page.getByRole("group", { name: "广告费（含 SEM）指标" });
  await expect(adsCard.getByText("环比 —")).toBeVisible();
  await expect(adsCard.getByText("$0.00")).toHaveCount(0);
  await expect(page.getByText("当期有 1 行币种异常，仅统计美元指标。")).toBeVisible();
  await expect(page.getByText("币种不一致", { exact: true })).toBeVisible();

  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-mixed-uncomparable-1280.png");
});

test("真实零值保留 $0.00，真实下降至零显示 -100.00%", async ({ page }) => {
  const zero = baseReport({
    warnings: [],
    currencies: [usdCurrency({
      current: totals({
        rows: 1,
        sales: "0.00",
        order_profit: "0.00",
        margin_pct: null,
        ads: "0.00",
        sem: "0.00",
        ads_including_sem: "0.00",
        missing: {},
        warnings: [],
      }),
      previous: totals({
        rows: 1,
        sales: "100.00",
        order_profit: "20.00",
        margin_pct: "20.00",
        ads: "10.00",
        sem: "0.00",
        ads_including_sem: "10.00",
        missing: {},
        warnings: [],
      }),
      change_pct: { sales: "-100", order_profit: "-100", ads_including_sem: "-100" },
      trend: [],
      stores: [],
      owners: [],
    })],
  });
  await mockApi(page, {
    permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    report: zero,
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await expect(page.getByText("环比 -100.00%")).toHaveCount(3);
  await expect(page.getByRole("group", { name: "销售额指标" }).getByText("$0.00", { exact: true })).toBeVisible();
  await expect(page.getByRole("group", { name: "订单利润指标" }).getByText("$0.00", { exact: true })).toBeVisible();
  await expect(page.getByRole("group", { name: "广告费（含 SEM）指标" }).getByText("$0.00", { exact: true })).toBeVisible();
  await expect(page.getByRole("group", { name: "利润率指标" }).getByText("—", { exact: true })).toBeVisible();
  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-real-zero-minus100-1280.png");
});

test("403 缺少页面权限展示 403 结果", async ({ page }) => {
  await mockApi(page, {
    permissions: [VIEW, ORDER],
    reportError: { status: 403, code: "FORBIDDEN", message: "缺少页面权限" },
  });
  await openReport(page);
  await expect(page.getByText("无权限查看运营业绩报表")).toBeVisible();
  await expect(page.getByRole("button", { name: "重试" })).toHaveCount(0);
  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-403-1280.png");
});

test("401 登录状态失效提示", async ({ page }) => {
  await mockApi(page, {
    permissions: [VIEW, ORDER],
    reportError: { status: 401, code: "UNAUTHORIZED", message: "未登录" },
  });
  await openReport(page);
  await expect(page.getByText("登录状态已失效")).toBeVisible();
  await assertNoHorizontalOverflow(page, 1280);
  await captureFull(page, 1280, "alert-03b-401-1280.png");
});

test("权限降级后旧周期缓存失效并重新鉴权，返回日报不展示旧负责人/利润数据", async ({ page }) => {
  let mode: "full" | "self" = "full";
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: mode === "self"
        ? [VIEW, ORDER]
        : [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    }),
    respond: () => ({
      report: mode === "self" ? restrictedReport() : baseReport(),
    }),
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByText("李四", { exact: true }).first()).toBeVisible();

  mode = "self";
  const callsBeforeWeek = api.reportRequests.length;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByRole("group", { name: "订单利润指标" }).getByText("无权限")).toBeVisible();
  expect(api.reportRequests.length).toBeGreaterThan(callsBeforeWeek);
  expect(api.authRequests.length).toBeGreaterThanOrEqual(1);

  // Return to day inside the old 30s stale window: must refetch under the
  // narrowed auth scope instead of painting the cached full day response.
  const callsBeforeDay = api.reportRequests.length;
  await page.locator(".performance-report").getByText("日报", { exact: true }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(callsBeforeDay);
  const lastParams = api.reportRequests.at(-1)!.url.searchParams;
  expect(lastParams.get("period")).toBe("day");
  expect(lastParams.has("owner_ref")).toBe(false);
  await page.waitForTimeout(150);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
  await expect(page.getByRole("group", { name: "订单利润指标" }).getByText("无权限")).toBeVisible();
});

test("403 拒绝后清除旧日报缓存，返回日报重新请求且不回落旧数据", async ({ page }) => {
  let mode: "all" | "deny" | "self" = "all";
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: mode === "self"
        ? [VIEW, ORDER]
        : [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    }),
    respond: (url) => {
      if (url.searchParams.has("owner_ref") && mode !== "all") {
        return {
          error: { status: 403, code: "DATA_SCOPE_DENIED", message: "数据范围不允许" },
        };
      }
      return { report: mode === "self" ? restrictedReport() : baseReport() };
    },
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();

  await page.getByRole("combobox", { name: "负责人" }).click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option")
    .filter({ hasText: "李四" })
    .click();
  await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.get("owner_ref"))
    .toBe("李四");
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();

  mode = "deny";
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("数据范围不足")).toBeVisible();
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);

  const callsBeforeDay = api.reportRequests.length;
  await page.locator(".performance-report").getByText("日报", { exact: true }).click();
  await expect(page.getByText("数据范围不足")).toBeVisible();
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(callsBeforeDay);
  expect(api.reportRequests.at(-1)!.url.searchParams.get("period")).toBe("day");
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);

  mode = "self";
  await page.getByRole("button", { name: "清除负责人筛选并重试" }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.has("owner_ref"))
    .toBe(false);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
});

test("375x812 侧栏展开/折叠趋势图图例不压轴标签与刻度，长金额可读", async ({ page }) => {
  await mockApi(page, {
    permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
    report: longChartReport,
  });
  await page.setViewportSize({ width: 375, height: 812 });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await waitForChart(page);
  await assertNoHorizontalOverflow(page, 375, 812);

  fs.mkdirSync(SHOTS_DIR, { recursive: true });
  await page.locator(".performance-report__chart-card").scrollIntoViewIfNeeded();
  await page.waitForTimeout(350);
  await expect(page.getByRole("list", { name: "趋势图例" }).getByRole("listitem"))
    .toHaveCount(3);
  const legendOpen = await page.locator(".performance-report__chart-legend").boundingBox();
  const canvasOpen = await page.locator(".performance-report__chart canvas").first().boundingBox();
  expect(legendOpen).not.toBeNull();
  expect(canvasOpen).not.toBeNull();
  expect(legendOpen!.y + legendOpen!.height).toBeLessThanOrEqual(canvasOpen!.y + 1);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-chart-375-open.png") });

  await page.getByRole("button", { name: "折叠侧边栏" }).click();
  await page.waitForTimeout(500);
  await page.locator(".performance-report__chart-card").scrollIntoViewIfNeeded();
  await page.waitForTimeout(350);
  const legendClosed = await page.locator(".performance-report__chart-legend").boundingBox();
  const canvasClosed = await page.locator(".performance-report__chart canvas").first().boundingBox();
  expect(legendClosed).not.toBeNull();
  expect(canvasClosed).not.toBeNull();
  expect(legendClosed!.y + legendClosed!.height).toBeLessThanOrEqual(canvasClosed!.y + 1);
  expect(canvasClosed!.width).toBeGreaterThan(canvasOpen!.width + 20);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-chart-375-closed.png") });
  await assertNoHorizontalOverflow(page, 375, 812);
});

test("375x812 趋势图隐藏字段只保留销售额图例，日周月切换均无旧数据与溢出", async ({ page }) => {
  const api = await mockStatefulApi(page, {
    permissions: [VIEW, ORDER],
    respond: () => ({ report: hiddenChartReport }),
  });
  await page.setViewportSize({ width: 375, height: 812 });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await waitForChart(page);
  const legend = page.getByRole("list", { name: "趋势图例" });
  await expect(legend.getByRole("listitem")).toHaveCount(1);
  await expect(legend).toContainText("销售额");
  await expect(legend).not.toContainText("订单利润");
  await expect(legend).not.toContainText("利润率");
  for (const label of ["订单利润指标", "利润率指标", "广告费（含 SEM）指标"]) {
    await expect(page.getByRole("group", { name: label }).getByText("无权限")).toBeVisible();
  }

  for (const [label, period] of [["周报", "week"], ["月报", "month"], ["日报", "day"]] as const) {
    await page.locator(".performance-report").getByText(label, { exact: true }).click();
    await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.get("period"))
      .toBe(period);
    await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
    await waitForChart(page);
    await expect(legend.getByRole("listitem")).toHaveCount(1);
  }
  await page.locator(".performance-report__chart-card").scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  fs.mkdirSync(SHOTS_DIR, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-chart-375-hidden.png") });
  await assertNoHorizontalOverflow(page, 375, 812);
});

test("B: 本人首次升为查看全部后切换周报，数据范围标签、金额、控件、排名与字段同步", async ({ page }) => {
  let mode: "self" | "all" = "self";
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: mode === "all"
        ? [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN]
        : [VIEW, ORDER],
      delayMs: 350,
    }),
    respond: () => ({
      report: mode === "all" ? baseReport() : restrictedReport(),
      delayMs: 80,
    }),
  });
  await openReport(page);
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect(page.getByText("本人数据视图").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);

  mode = "all";
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.locator('.performance-report [aria-busy="true"]')).toBeVisible();
  await expect(page.getByText("全部业绩视图").first()).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await expect(page.getByText("$9,739.38").first()).toBeVisible();
  await expect(page.getByText("$5,047.43").first()).toBeVisible();
  await expect(page.getByText("17.97%").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByText("负责人业绩及排名（USD）")).toBeVisible();
  await expect(page.getByText("李四", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("本人数据视图")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await expect(page.getByText("无权限")).toHaveCount(0);
  expect(api.authRequests.length).toBeGreaterThanOrEqual(1);
  const last = api.reportRequests.at(-1)!.url.searchParams;
  expect(last.get("period")).toBe("week");
  await assertNoHorizontalOverflow(page, 1280);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-promoted-full-1280.png") });
});

test("A1: 403 重鉴权降为本人后自动清除负责人筛选且不再重发 owner_ref", async ({ page }) => {
  let mode: "all" | "downgraded" = "all";
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: mode === "all"
        ? [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN]
        : [VIEW, ORDER],
      delayMs: 120,
    }),
    respond: (url) => {
      if (mode === "downgraded") {
        if (url.searchParams.has("owner_ref")) {
          return {
            error: { status: 403, code: "DATA_SCOPE_DENIED", message: "数据范围不允许" },
          };
        }
        return { report: restrictedReport(), delayMs: 80 };
      }
      return { report: baseReport(), delayMs: 80 };
    },
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await page.getByRole("combobox", { name: "负责人" }).click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option")
    .filter({ hasText: "李四" })
    .click();
  await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.get("owner_ref"))
    .toBe("李四");
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();

  mode = "downgraded";
  const requestsBefore = api.reportRequests.length;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("数据范围不足")).toHaveCount(0);
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(requestsBefore);
  const afterRequests = api.reportRequests.slice(requestsBefore).map((item) => item.url.searchParams);
  expect(afterRequests[0].get("owner_ref")).toBe("李四");
  expect(afterRequests[0].get("period")).toBe("week");
  expect(afterRequests.at(-1)?.has("owner_ref")).toBe(false);
  expect(afterRequests.at(-1)?.get("period")).toBe("week");
  expect(api.authRequests.length).toBeGreaterThanOrEqual(1);

  const beforeDay = api.reportRequests.length;
  await page.locator(".performance-report").getByText("日报", { exact: true }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(beforeDay);
  expect(api.reportRequests.at(-1)!.url.searchParams.has("owner_ref")).toBe(false);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-403-downgraded-self-1280.png") });
});

test("A2: 仍拥有全部权限的负责人单项越界保留筛选与清除/重试操作", async ({ page }) => {
  let denyOwner = false;
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
      delayMs: 100,
    }),
    respond: (url) => {
      if (denyOwner && url.searchParams.has("owner_ref")) {
        return {
          error: { status: 403, code: "DATA_SCOPE_DENIED", message: "数据范围不允许" },
          delayMs: 80,
        };
      }
      return { report: baseReport(), delayMs: 80 };
    },
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await page.getByRole("combobox", { name: "负责人" }).click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option")
    .filter({ hasText: "李四" })
    .click();
  await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.get("owner_ref"))
    .toBe("李四");
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();

  denyOwner = true;
  const callsBefore = api.reportRequests.length;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("数据范围不足")).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.locator(".performance-report__toolbar .ant-select-selection-item"))
    .toContainText("李四");
  await expect(page.getByRole("button", { name: "清除负责人筛选并重试" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^重\s*试$/ })).toBeVisible();
  await page.waitForTimeout(250);
  expect(api.reportRequests.length).toBe(callsBefore + 1);
  expect(api.authRequests.length).toBeGreaterThanOrEqual(1);

  const authBeforeRetry = api.authRequests.length;
  await page.getByRole("button", { name: /^重\s*试$/ }).click();
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(callsBefore + 1);
  await expect.poll(() => api.authRequests.length).toBeGreaterThan(authBeforeRetry);
  const last = api.reportRequests.at(-1)!.url.searchParams;
  expect(last.get("period")).toBe("week");
  expect(last.get("owner_ref")).toBe("李四");
  await page.waitForTimeout(120);
  await expect(page.getByText("数据范围不足")).toBeVisible();
  await expect(page.locator('.performance-report [aria-busy="true"]')).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^重\s*试$/ })).toBeVisible();
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-403-owner-retained-1280.png") });
});

test("C1: 重鉴权 503 时重试先重验身份，持续失败保持错误，恢复后按本人身份展示", async ({ page }) => {
  let reportMode: "full" | "self" = "full";
  let authFails = false;
  let currentAuthPermissions = [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN];
  const api = await mockStatefulApi(page, {
    authRespond: () => (
      authFails
        ? { status: 503, delayMs: 120 }
        : { permissions: currentAuthPermissions, delayMs: 120 }
    ),
    respond: () => ({
      report: reportMode === "self" ? restrictedReport() : baseReport(),
      delayMs: 80,
    }),
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  const authBaseline = api.authRequests.length;

  reportMode = "self";
  currentAuthPermissions = [VIEW, ORDER];
  authFails = true;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("重新验证登录与权限失败")).toBeVisible();
  expect(api.authRequests.length).toBe(authBaseline + 1);
  const reportCallsAfterFailure = api.reportRequests.length;
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-reauth-503-error-1280.png") });

  await page.getByRole("button", { name: /^重\s*试$/ }).click();
  await expect.poll(() => api.authRequests.length).toBe(authBaseline + 2);
  await expect(page.getByText("重新验证登录与权限失败")).toBeVisible();
  await page.waitForTimeout(180);
  expect(api.reportRequests.length).toBe(reportCallsAfterFailure);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);

  authFails = false;
  await page.getByRole("button", { name: /^重\s*试$/ }).click();
  await expect.poll(() => api.authRequests.length).toBe(authBaseline + 3);
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(reportCallsAfterFailure);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("重新验证登录与权限失败")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-reauth-recovered-self-1280.png") });
});

test("C2: 撤利润率后重鉴权 503 保持错误，重试成功按新字段权限展示", async ({ page }) => {
  let reportMode: "full" | "gross" = "full";
  let authFails = false;
  let currentAuthPermissions = [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN];
  const api = await mockStatefulApi(page, {
    authRespond: () => (
      authFails
        ? { status: 503, delayMs: 120 }
        : { permissions: currentAuthPermissions, delayMs: 120 }
    ),
    respond: () => ({
      report: reportMode === "gross" ? marginRevokedReport() : baseReport(),
      delayMs: 80,
    }),
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  const authBaseline = api.authRequests.length;

  reportMode = "gross";
  currentAuthPermissions = [VIEW, ORDER, VIEW_ALL, GROSS];
  authFails = true;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("重新验证登录与权限失败")).toBeVisible();
  expect(api.authRequests.length).toBe(authBaseline + 1);
  const reportCallsAfterFailure = api.reportRequests.length;
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await expect(page.getByText("$1,234.50")).toHaveCount(0);

  await page.getByRole("button", { name: /^重\s*试$/ }).click();
  await expect.poll(() => api.authRequests.length).toBe(authBaseline + 2);
  await expect(page.getByText("重新验证登录与权限失败")).toBeVisible();
  await page.waitForTimeout(180);
  expect(api.reportRequests.length).toBe(reportCallsAfterFailure);

  authFails = false;
  await page.getByRole("button", { name: /^重\s*试$/ }).click();
  await expect.poll(() => api.authRequests.length).toBe(authBaseline + 3);
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect(page.getByText("全部业绩视图").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByText("负责人业绩及排名（USD）")).toBeVisible();
  await expect(page.getByRole("group", { name: "订单利润指标" }).getByText("$10.00"))
    .toBeVisible();
  await expect(page.getByRole("group", { name: "利润率指标" }).getByText("无权限"))
    .toBeVisible();
  await expect(page.getByText("利润率未返回")).toBeVisible();
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("19.00%")).toHaveCount(0);
  await expect(page.getByText("重新验证登录与权限失败")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-reauth-recovered-gross-1280.png") });
});

test("竞态：降权后晚到旧全量响应不回写、不重绘旧金额或负责人控件", async ({ page }) => {
  let serverSelf = false;
  let heldFirstWeek = false;
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: serverSelf
        ? [VIEW, ORDER]
        : [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
      delayMs: 100,
    }),
    respond: (url) => {
      if (url.searchParams.get("period") === "week" && !heldFirstWeek) {
        heldFirstWeek = true;
        return { report: baseReport(), delayMs: 1600 };
      }
      return {
        report: serverSelf ? restrictedReport() : baseReport(),
        delayMs: 80,
      };
    },
  });
  await openReport(page);
  await expect(page.getByText("$54,196.90").first()).toBeVisible();

  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  serverSelf = true;
  await page.locator(".performance-report").getByText("月报", { exact: true }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await page.waitForTimeout(1900);
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);

  const beforeWeek = api.reportRequests.length;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("$80.00").first()).toBeVisible();
  await expect.poll(() => api.reportRequests.length).toBeGreaterThan(beforeWeek);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-race-self-1280.png") });
});

test("第三轮 A-timing: 403 慢鉴权期间快速切期与重置不重发 owner_ref，只按最新条件查询一次", async ({ page }) => {
  let mode: "all" | "downgraded" = "all";
  let slowAuth = false;
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: mode === "all"
        ? [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN]
        : [VIEW, ORDER],
      delayMs: slowAuth ? 1450 : 0,
    }),
    respond: (url) => {
      if (mode === "downgraded") {
        if (url.searchParams.has("owner_ref")) {
          return {
            error: { status: 403, code: "DATA_SCOPE_DENIED", message: "数据范围不允许" },
            delayMs: 80,
          };
        }
        return { report: restrictedReport(), delayMs: 80 };
      }
      return { report: baseReport(), delayMs: 80 };
    },
  });
  await openReport(page);
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await page.getByRole("combobox", { name: "负责人" }).click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option")
    .filter({ hasText: "李四" })
    .click();
  await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.get("owner_ref"))
    .toBe("李四");
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();

  mode = "downgraded";
  slowAuth = true;
  const authBefore = api.authRequests.length;
  const reportBefore = api.reportRequests.length;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect.poll(() => api.authRequests.length).toBe(authBefore + 1);
  await expect.poll(() => api.reportRequests.length).toBe(reportBefore + 1);
  const heldReportCount = api.reportRequests.length;
  await expect(page.locator('.performance-report [aria-busy="true"]')).toBeVisible();

  await page.locator(".performance-report").getByText("月报", { exact: true }).click();
  await page.locator(".performance-report").getByText("日报", { exact: true }).click();
  await page.locator(".report-table-reset-button").click();
  await page.waitForTimeout(300);
  expect(api.reportRequests.length).toBe(heldReportCount);
  expect(api.authRequests.length).toBe(authBefore + 1);

  await expect(page.getByText("$80.00").first()).toBeVisible({ timeout: 6000 });
  await expect(page.locator('.performance-report [aria-busy="true"]')).toHaveCount(0);
  const postAuthRequests = api.reportRequests.slice(heldReportCount);
  expect(postAuthRequests).toHaveLength(1);
  expect(postAuthRequests[0].url.searchParams.get("period")).toBe("day");
  expect(postAuthRequests[0].url.searchParams.has("owner_ref")).toBe(false);
  const ownerRequests = api.reportRequests.filter((item) => (
    item.url.searchParams.has("owner_ref")
  ));
  expect(ownerRequests).toHaveLength(2); // owner selection + denied week request only
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("数据范围不足")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-a-slow-auth-self-1280.png") });
});

test("第三轮 A-timing: 普通 FORBIDDEN 慢鉴权时切换周期不重发请求，重验后按新权限显示无权限", async ({ page }) => {
  let mode: "all" | "forbidden" = "all";
  let slowAuth = false;
  let slowOnce = false;
  const api = await mockStatefulApi(page, {
    authRespond: () => {
      const delayMs = slowAuth && !slowOnce ? 1450 : 0;
      if (slowAuth) slowOnce = true;
      return {
        permissions: mode === "forbidden"
          ? [VIEW]
          : [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
        delayMs,
      };
    },
    respond: () => {
      if (mode === "forbidden") {
        return {
          error: { status: 403, code: "FORBIDDEN", message: "缺少页面权限" },
          delayMs: 80,
        };
      }
      return { report: baseReport(), delayMs: 80 };
    },
  });
  await openReport(page);
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();
  await page.getByRole("combobox", { name: "负责人" }).click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option")
    .filter({ hasText: "李四" })
    .click();
  await expect.poll(() => api.reportRequests.at(-1)?.url.searchParams.get("owner_ref"))
    .toBe("李四");
  await expect(page.getByText("店铺业绩（USD）")).toBeVisible();

  mode = "forbidden";
  slowAuth = true;
  const authBefore = api.authRequests.length;
  const reportBefore = api.reportRequests.length;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect.poll(() => api.authRequests.length).toBe(authBefore + 1);
  await expect.poll(() => api.reportRequests.length).toBe(reportBefore + 1);
  const heldReportCount = api.reportRequests.length;
  await page.locator(".performance-report").getByText("月报", { exact: true }).click();
  await page.waitForTimeout(300);
  expect(api.reportRequests.length).toBe(heldReportCount);

  await expect(page.getByText("无权限查看运营业绩报表")).toBeVisible({ timeout: 6000 });
  await expect(page.locator('.performance-report [aria-busy="true"]')).toHaveCount(0);
  const postAuthRequests = api.reportRequests.slice(heldReportCount);
  expect(postAuthRequests).toHaveLength(1);
  expect(postAuthRequests[0].url.searchParams.get("period")).toBe("month");
  expect(postAuthRequests[0].url.searchParams.has("owner_ref")).toBe(false);
  expect(api.authRequests.length).toBe(authBefore + 1);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-a-forbidden-1280.png") });
});

test("第三轮 B-conflict: auth/me 旧本人 vs 报表新全员时阻止展示，有限重验后切日恢复", async ({ page }) => {
  let reportMode: "self" | "all" = "self";
  let authMode: "self" | "all" = "self";
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: authMode === "all"
        ? [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN]
        : [VIEW, ORDER],
      delayMs: 80,
    }),
    respond: () => ({
      report: reportMode === "all" ? baseReport() : restrictedReport(),
      delayMs: 80,
    }),
  });
  await openReport(page);
  await expect(page.getByText("$80.00").first()).toBeVisible();
  const authBefore = api.authRequests.length;
  const reportBefore = api.reportRequests.length;

  reportMode = "all";
  authMode = "self";
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("权限范围与报表数据不一致")).toBeVisible();
  await expect(page.locator('.performance-report [aria-busy="true"]')).toHaveCount(0);
  expect(api.authRequests.length - authBefore).toBe(2);
  expect(api.reportRequests.length - reportBefore).toBe(2);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await expect(page.getByText("李四", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-b-conflict-auth-old-1280.png") });

  reportMode = "all";
  authMode = "all";
  await page.locator(".performance-report").getByText("日报", { exact: true }).click();
  await expect(page.getByText("全部业绩视图").first()).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByText("负责人业绩及排名（USD）")).toBeVisible();
  await expect(page.getByText("权限范围与报表数据不一致")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-b-conflict-recovered-1280.png") });
});

test("第三轮 B-conflict: auth/me 新全员 vs 报表旧本人时阻止展示，有限重验后重置恢复", async ({ page }) => {
  let reportMode: "self" | "all" = "self";
  const api = await mockStatefulApi(page, {
    authRespond: () => ({
      permissions: [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN],
      delayMs: 80,
    }),
    respond: () => ({
      report: reportMode === "all" ? baseReport() : restrictedReport(),
      delayMs: 80,
    }),
  });
  await openReport(page);
  await expect(page.getByText("权限范围与报表数据不一致")).toBeVisible();
  await expect(page.locator('.performance-report [aria-busy="true"]')).toHaveCount(0);
  expect(api.reportRequests.length).toBe(2);
  expect(api.authRequests.length).toBe(3); // initial auth + two bounded auth rechecks
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await expect(page.getByText("负责人业绩及排名（USD）")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-b-conflict-auth-new-1280.png") });

  reportMode = "all";
  await page.locator(".report-table-reset-button").click();
  await expect(page.getByText("全部业绩视图").first()).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByText("负责人业绩及排名（USD）")).toBeVisible();
  await expect(page.getByText("权限范围与报表数据不一致")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-b-conflict-auth-new-recovered-1280.png") });
});

test("第三轮 B-conflict: 不一致重验 503 保持阻止展示，重试重验成功后按全员展示", async ({ page }) => {
  let reportMode: "self" | "all" = "self";
  let authFail = false;
  const api = await mockStatefulApi(page, {
    authRespond: () => (
      authFail
        ? { status: 503, delayMs: 80 }
        : {
          permissions: reportMode === "all"
            ? [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN]
            : [VIEW, ORDER],
          delayMs: 80,
        }
    ),
    respond: () => ({
      report: reportMode === "all" ? baseReport() : restrictedReport(),
      delayMs: 80,
    }),
  });
  await openReport(page);
  await expect(page.getByText("$80.00").first()).toBeVisible();
  const authBefore = api.authRequests.length;
  const reportBefore = api.reportRequests.length;

  reportMode = "all";
  authFail = true;
  await page.locator(".performance-report").getByText("周报", { exact: true }).click();
  await expect(page.getByText("重新验证登录与权限失败")).toBeVisible();
  await expect(page.locator('.performance-report [aria-busy="true"]')).toHaveCount(0);
  expect(api.authRequests.length - authBefore).toBe(1);
  expect(api.reportRequests.length - reportBefore).toBe(1);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await expect(page.getByText("$54,196.90")).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "负责人" })).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-b-reauth-failure-1280.png") });

  authFail = false;
  await page.getByRole("button", { name: /^重\s*试$/ }).click();
  await expect(page.getByText("全部业绩视图").first()).toBeVisible();
  await expect(page.getByText("$54,196.90").first()).toBeVisible();
  await expect(page.getByRole("combobox", { name: "负责人" })).toBeVisible();
  await expect(page.getByText("负责人业绩及排名（USD）")).toBeVisible();
  await expect(page.getByText("重新验证登录与权限失败")).toHaveCount(0);
  await expect(page.getByText("$80.00")).toHaveCount(0);
  await page.screenshot({ path: path.join(SHOTS_DIR, "alert-03b-third-b-reauth-recovered-1280.png") });
});
