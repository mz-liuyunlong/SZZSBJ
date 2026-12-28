// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import dayjs from "dayjs";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BackendRequestError, backendRequest } from "@/api/backendApi";
import { navigation, type NavigationPage } from "@/config/navigation";
import { fetchCurrentUser } from "@/pages/auth/authApi";
import type { AuthUser } from "@/pages/auth/authTypes";
import PerformanceReportPage from "@/pages/sales/performance-report/PerformanceReportPage";
import { PERFORMANCE_REPORT_PERMISSIONS } from "@/pages/sales/performance-report/performanceReportApi";
import {
  defaultAnchorDate,
  performanceRangeForAnchor,
} from "@/pages/sales/performance-report/performanceReportPeriod";
import type {
  PerformanceReportCurrency,
  PerformanceReportData,
  PerformanceReportRankRow,
  PerformanceReportTotals,
} from "@/pages/sales/performance-report/performanceReportTypes";

vi.mock("@/api/backendApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/backendApi")>();
  return { ...actual, backendRequest: vi.fn() };
});

vi.mock("@/pages/auth/authApi", () => ({
  fetchCurrentUser: vi.fn(),
}));

vi.mock("echarts-for-react", () => ({
  default: () => <div role="img" aria-label="运营业绩趋势图" />,
}));

vi.mock("antd", async (importOriginal) => {
  const actual = await importOriginal<typeof import("antd")>();

  interface SelectProps {
    "aria-label"?: string;
    options?: { label?: ReactNode; value: string }[];
    value?: string;
    placeholder?: string;
    disabled?: boolean;
    onChange?: (value?: string) => void;
  }

  const MockSelect = ({
    "aria-label": ariaLabel,
    options = [],
    value,
    placeholder,
    disabled,
    onChange,
  }: SelectProps) => (
    <select
      aria-label={ariaLabel}
      disabled={disabled}
      value={value ?? ""}
      onChange={(event) => {
        const next = event.target.value;
        onChange?.(next === "" ? undefined : next);
      }}
    >
      <option value="">{placeholder ?? "全部"}</option>
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {typeof option.label === "string" ? option.label : option.value}
        </option>
      ))}
    </select>
  );

  interface DatePickerProps {
    "aria-label"?: string;
    picker?: string;
    value?: dayjs.Dayjs;
    onChange?: (value: dayjs.Dayjs | null) => void;
  }

  const MockDatePicker = ({
    "aria-label": ariaLabel,
    picker,
    value,
    onChange,
  }: DatePickerProps) => (
    <input
      aria-label={ariaLabel}
      data-picker={picker ?? "date"}
      value={value ? value.format(picker === "month" ? "YYYY-MM" : "YYYY-MM-DD") : ""}
      onChange={(event) => {
        const raw = event.target.value;
        if (!raw) {
          onChange?.(null);
          return;
        }
        onChange?.(dayjs(picker === "month" ? `${raw}-01` : raw));
      }}
    />
  );

  interface RadioGroupProps {
    "aria-label"?: string;
    options?: { label?: ReactNode; value: string }[];
    value?: string;
    onChange?: (event: { target: { value: string } }) => void;
  }

  const MockRadioGroup = ({
    "aria-label": ariaLabel,
    options = [],
    value,
    onChange,
  }: RadioGroupProps) => (
    <div role="radiogroup" aria-label={ariaLabel}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange?.({ target: { value: option.value } })}
        >
          {option.label}
        </button>
      ))}
    </div>
  );

  interface MockColumn<Row> {
    key?: string;
    title?: ReactNode;
    dataIndex?: string;
    render?: (value: unknown, record: Row, index: number) => ReactNode;
  }

  interface MockTableProps<Row> {
    columns: MockColumn<Row>[];
    dataSource?: Row[];
    rowKey?: string | ((row: Row) => string);
    locale?: { emptyText?: ReactNode };
  }

  const MockTable = <Row,>({ columns, dataSource = [], rowKey, locale }: MockTableProps<Row>) => (
    <table>
      <thead>
        <tr>
          {columns.map((column, index) => (
            <th key={String(column.key ?? index)}>{column.title}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {dataSource.length === 0 ? (
          <tr>
            <td colSpan={columns.length}>{locale?.emptyText}</td>
          </tr>
        ) : dataSource.map((row, rowIndex) => {
          const record = row as Record<string, unknown>;
          const key = typeof rowKey === "function"
            ? rowKey(row)
            : String(record[rowKey ?? "key"] ?? rowIndex);
          return (
            <tr key={key}>
              {columns.map((column, columnIndex) => {
                const raw = column.dataIndex ? record[column.dataIndex] : undefined;
                const content = column.render
                  ? column.render(raw, row, rowIndex)
                  : (raw as ReactNode);
                return <td key={String(column.key ?? columnIndex)}>{content}</td>;
              })}
            </tr>
          );
        })}
      </tbody>
    </table>
  );

  const MockTooltip = ({
    children,
    title,
  }: {
    children: ReactNode;
    title?: ReactNode;
  }) => (
    <span data-tooltip={typeof title === "string" ? title : undefined}>
      {children}
    </span>
  );

  return {
    ...actual,
    Select: MockSelect,
    DatePicker: MockDatePicker,
    Radio: { ...actual.Radio, Group: MockRadioGroup },
    Table: MockTable,
    Tooltip: MockTooltip,
  };
});

const VIEW = PERFORMANCE_REPORT_PERMISSIONS.page;
const ORDER = PERFORMANCE_REPORT_PERMISSIONS.orderProfitPage;
const VIEW_ALL = PERFORMANCE_REPORT_PERMISSIONS.viewAll;
const GROSS = PERFORMANCE_REPORT_PERMISSIONS.grossProfitField;
const MARGIN = PERFORMANCE_REPORT_PERMISSIONS.profitMarginField;
const BASE_PERMISSIONS = [VIEW, ORDER];
const SELF_PERMISSIONS = [VIEW, ORDER, GROSS, MARGIN];
const FULL_PERMISSIONS = [VIEW, ORDER, VIEW_ALL, GROSS, MARGIN];
const REPORT_PAGE = (() => {
  const page = navigation
    .find((group) => group.key === "sales")
    ?.children.find((item) => item.key === "sales_performance_report");
  if (!page) throw new Error("sales_performance_report navigation metadata is required");
  return page;
})();

const makeTotals = (patch: Partial<PerformanceReportTotals> = {}): PerformanceReportTotals => ({
  rows: 3,
  sales: "1234.5",
  order_profit: "234.567",
  margin_pct: "18.9999",
  ads: "100.2",
  sem: "20.05",
  ads_including_sem: "120.25",
  missing: { gross_profit_amount: 1, incomplete_cost: 1 },
  warnings: [
    "本币种有 1 行缺少订单利润，汇总仅计入已知金额。",
    "1 行成本不完整",
  ],
  ...patch,
});

const makeCurrency = (
  code: string | null,
  patch: Partial<PerformanceReportCurrency> = {},
): PerformanceReportCurrency => ({
  currency_code: code,
  current: makeTotals(),
  previous: makeTotals({
    rows: 2,
    sales: "1000",
    order_profit: "200",
    margin_pct: "20",
    ads: "90",
    sem: "10",
    ads_including_sem: "100",
    missing: {},
    warnings: [],
  }),
  change_pct: {
    sales: "23.45",
    order_profit: "17.2835",
    ads_including_sem: "20.25",
  },
  trend: [
    {
      date_la: "2026-12-24",
      totals: makeTotals({
        rows: 1,
        sales: "400.1",
        order_profit: "80",
        margin_pct: "19.995",
        ads: "30",
        sem: "5",
        ads_including_sem: "35",
        missing: {},
        warnings: [],
      }),
    },
    {
      date_la: "2026-12-25",
      totals: makeTotals({
        rows: 2,
        sales: "834.4",
        order_profit: "154.567",
        margin_pct: "18.53",
        ads: "70.2",
        sem: "15.05",
        ads_including_sem: "85.25",
      }),
    },
  ],
  stores: [
    {
      rank: 1,
      key: "9001",
      totals: makeTotals({
        rows: 2,
        sales: "1000",
        order_profit: "200",
        margin_pct: "20",
        ads: "80",
        sem: "20",
        ads_including_sem: "100",
        missing: { incomplete_cost: 1 },
        warnings: ["1 行成本不完整"],
      }),
    },
    {
      rank: 2,
      key: null,
      totals: makeTotals({
        rows: 1,
        sales: "234.5",
        order_profit: "34.567",
        margin_pct: "14.74",
        ads: "10",
        sem: "0.05",
        ads_including_sem: "10.05",
        missing: {},
        warnings: ["1 行未归属店铺"],
      }),
    },
  ],
  owners: [
    {
      rank: 1,
      key: "张三",
      totals: makeTotals({ rows: 2, sales: "1000" }),
    },
    {
      rank: 2,
      key: "李四",
      totals: makeTotals({ rows: 1, sales: "234.5" }),
    },
  ],
  ...patch,
});

const makeReport = (patch: Partial<PerformanceReportData> = {}): PerformanceReportData => {
  const anchor = defaultAnchorDate("day");
  const previous = dayjs(anchor).subtract(1, "day").format("YYYY-MM-DD");
  return {
    period: "day",
    start_date_la: anchor,
    end_date_la: anchor,
    previous_start_date_la: previous,
    previous_end_date_la: previous,
    can_view_all: true,
    can_view_profit: true,
    can_view_margin: true,
    options: {
      stores: [
        { store_id: "9001", store_name: "SZ01" },
        { store_id: "9002", store_name: null },
      ],
      owners: ["张三", "李四"],
    },
    warnings: [],
    currencies: [makeCurrency("USD")],
    ...patch,
  };
};

const makeAuthUser = (
  permissions: string[] = FULL_PERMISSIONS,
  patch: Partial<AuthUser> = {},
): AuthUser => ({
  id: 7,
  username: "synthetic",
  role: "user",
  displayName: "测试",
  account: "synthetic",
  avatarSrc: "",
  online: true,
  roleKeys: [],
  roles: [],
  permissions,
  isSuperAdmin: false,
  ...patch,
});

interface ScopedReportOptions {
  canViewAll?: boolean;
  canViewProfit?: boolean;
  canViewMargin?: boolean;
  sales?: string;
  orderProfit?: string | null;
  marginPct?: string | null;
  ads?: string | null;
  sem?: string | null;
  adsTotal?: string | null;
  ownerRows?: PerformanceReportRankRow[];
}

const scopedReport = (options: ScopedReportOptions = {}): PerformanceReportData => {
  const {
    canViewAll = true,
    canViewProfit = true,
    canViewMargin = true,
    sales = "80.00",
    orderProfit = canViewProfit ? "10.00" : null,
    marginPct = canViewProfit && canViewMargin ? "12.50" : null,
    ads = canViewProfit ? "2.00" : null,
    sem = canViewProfit ? "0.50" : null,
    adsTotal = canViewProfit ? "2.50" : null,
    ownerRows,
  } = options;
  const anchor = defaultAnchorDate("day");
  const previousDay = dayjs(anchor).subtract(1, "day").format("YYYY-MM-DD");
  const current = makeTotals({
    rows: canViewAll ? 2 : 1,
    sales,
    order_profit: orderProfit,
    margin_pct: marginPct,
    ads,
    sem,
    ads_including_sem: adsTotal,
    missing: {},
    warnings: [],
  });
  const storeRow: PerformanceReportRankRow = { rank: 1, key: "9001", totals: current };
  const ownerRow: PerformanceReportRankRow = {
    rank: 1,
    key: canViewAll ? "张三" : "本人",
    totals: current,
  };
  return {
    period: "day",
    start_date_la: anchor,
    end_date_la: anchor,
    previous_start_date_la: previousDay,
    previous_end_date_la: previousDay,
    can_view_all: canViewAll,
    can_view_profit: canViewProfit,
    can_view_margin: canViewMargin,
    options: {
      stores: [{ store_id: "9001", store_name: "SZ01" }],
      owners: canViewAll ? ["张三", "李四"] : [],
    },
    warnings: [],
    currencies: [{
      currency_code: "USD",
      current,
      previous: null,
      change_pct: { sales: null, order_profit: null, ads_including_sem: null },
      trend: [{ date_la: anchor, totals: current }],
      stores: [storeRow],
      owners: ownerRows ?? (canViewAll ? [ownerRow] : []),
    }],
  };
};

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((promiseResolve, promiseReject) => {
    resolve = promiseResolve;
    reject = promiseReject;
  });
  return { promise, resolve, reject };
};

const envelope = (data: PerformanceReportData) => ({
  success: true,
  data,
  error: null,
  meta: null,
  request_id: "synthetic",
}) as never;

const serve = (data: PerformanceReportData) => {
  vi.mocked(backendRequest).mockResolvedValue(envelope(data));
};

const newClient = () => new QueryClient({
  defaultOptions: { queries: { retry: false, gcTime: 0 } },
});

const renderPage = (
  permissions: string[] = FULL_PERMISSIONS,
  viewerKey = "7:synthetic",
) => render(
  <QueryClientProvider client={newClient()}>
    <PerformanceReportPage
      page={REPORT_PAGE as NavigationPage}
      permissions={permissions}
      viewerKey={viewerKey}
    />
  </QueryClientProvider>,
);

const renderPageWithClient = (
  client: QueryClient,
  permissions: string[] = FULL_PERMISSIONS,
  viewerKey = "7:synthetic",
) => render(
  <QueryClientProvider client={client}>
    <PerformanceReportPage
      page={REPORT_PAGE as NavigationPage}
      permissions={permissions}
      viewerKey={viewerKey}
    />
  </QueryClientProvider>,
);

const calledUrls = () => vi.mocked(backendRequest).mock.calls.map(([url]) => String(url));
const lastParams = () => new URL(calledUrls().at(-1) ?? "/", "http://localhost").searchParams;

beforeEach(() => {
  vi.mocked(backendRequest).mockReset();
  vi.mocked(fetchCurrentUser).mockReset();
  vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser());
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe("PerformanceReportPage view-all mode", () => {
  it("renders day metrics with exact two-decimal formatting, comparison, rankings and complete quality hints", async () => {
    serve(makeReport({ warnings: ["当期有 1 行币种异常，仅统计美元指标。"] }));
    renderPage();

    expect(await screen.findByRole("region", { name: "店铺业绩及排名" })).toBeInTheDocument();

    const params = lastParams();
    const anchor = defaultAnchorDate("day");
    expect(params.get("period")).toBe("day");
    expect(params.get("start_date_la")).toBe(anchor);
    expect(params.get("end_date_la")).toBe(anchor);
    expect(params.has("store_id")).toBe(false);
    expect(params.has("owner_ref")).toBe(false);
    expect(params.has("currency")).toBe(false);
    expect(params.has("currency_code")).toBe(false);

    expect(screen.getByRole("search", { name: "运营业绩报表筛选" })).toBeVisible();
    expect(screen.getByRole("button", { name: "日报" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("负责人")).toBeVisible();
    expect(screen.queryByLabelText("币种")).not.toBeInTheDocument();
    expect(screen.getByTestId("performance-period-range")).toHaveTextContent("（单日）");
    expect(screen.getByText("币种异常提示")).toBeVisible();
    expect(screen.getByText("当期有 1 行币种异常，仅统计美元指标。")).toBeVisible();

    expect(screen.getAllByText("$1,234.50").length).toBeGreaterThan(0);
    expect(screen.getAllByText("$234.57").length).toBeGreaterThan(0);
    expect(screen.getAllByText("19.00%").length).toBeGreaterThan(0);
    expect(screen.getAllByText("$120.25").length).toBeGreaterThan(0);
    expect(screen.getByText("广告 $100.20 + SEM $20.05")).toBeVisible();
    expect(screen.getByText("环比 +23.45%")).toBeVisible();
    expect(screen.getByText("环比 +17.28%")).toBeVisible();
    expect(screen.getByText("环比 +20.25%")).toBeVisible();
    expect(screen.getByText("上期 $1,000.00")).toBeVisible();

    expect(screen.getByRole("img", { name: "运营业绩趋势图" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(screen.getAllByText("张三").length).toBeGreaterThan(0);
    expect(screen.getByText("SZ01")).toBeVisible();
    expect(screen.getAllByText("未归属").length).toBeGreaterThan(0);

    expect(screen.getAllByText("本币种有 1 行缺少订单利润，汇总仅计入已知金额。").length)
      .toBeGreaterThan(0);
    expect(screen.getAllByText("成本不完整").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/未归属店铺/).length).toBeGreaterThan(0);
  });

  it("switches period and date into complete Saturday-Friday and natural-month windows", async () => {
    serve(makeReport());
    renderPage();
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await waitFor(() => expect(vi.mocked(backendRequest)).toHaveBeenCalledTimes(1));
    const weekParams = lastParams();
    const expectedWeek = performanceRangeForAnchor("week", defaultAnchorDate("week"));
    expect(weekParams.get("period")).toBe("week");
    expect(weekParams.get("start_date_la")).toBe(expectedWeek.startDate);
    expect(weekParams.get("end_date_la")).toBe(expectedWeek.endDate);
    expect(dayjs(weekParams.get("start_date_la")).day()).toBe(6);
    expect(dayjs(weekParams.get("end_date_la")).day()).toBe(5);
    expect(screen.getByTestId("performance-period-range")).toHaveTextContent("周六至周五");

    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "月报" }));
    await waitFor(() => expect(vi.mocked(backendRequest)).toHaveBeenCalledTimes(1));
    const monthParams = lastParams();
    expect(monthParams.get("period")).toBe("month");
    expect(dayjs(monthParams.get("start_date_la")).date()).toBe(1);
    expect(monthParams.get("end_date_la"))
      .toBe(dayjs(monthParams.get("start_date_la")).endOf("month").format("YYYY-MM-DD"));
    expect(screen.getByTestId("performance-period-range")).toHaveTextContent("自然月");

    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    await waitFor(() => expect(vi.mocked(backendRequest)).toHaveBeenCalledTimes(1));
    fireEvent.change(screen.getByLabelText("业务日期"), { target: { value: "2026-11-20" } });
    await waitFor(() => expect(lastParams().get("start_date_la")).toBe("2026-11-20"));
    expect(lastParams().get("end_date_la")).toBe("2026-11-20");
  });

  it("sends single store/owner filters and never sends a currency parameter", async () => {
    serve(makeReport());
    renderPage();
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.queryByLabelText("币种")).not.toBeInTheDocument();

    vi.mocked(backendRequest).mockClear();
    fireEvent.change(screen.getByLabelText("店铺"), { target: { value: "9001" } });
    await waitFor(() => expect(lastParams().get("store_id")).toBe("9001"));
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(lastParams().has("owner_ref")).toBe(false);

    fireEvent.change(screen.getByLabelText("负责人"), { target: { value: "李四" } });
    await waitFor(() => expect(lastParams().get("owner_ref")).toBe("李四"));
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(lastParams().get("store_id")).toBe("9001");
    expect(lastParams().has("currency")).toBe(false);
    expect(lastParams().has("currency_code")).toBe(false);
  });

  it("clears an owner filter and retries when the backend returns DATA_SCOPE_DENIED", async () => {
    let calls = 0;
    vi.mocked(backendRequest).mockImplementation((async () => {
      calls += 1;
      if (calls === 2) throw new BackendRequestError(403, "DATA_SCOPE_DENIED");
      return envelope(makeReport());
    }) as never);
    renderPage();
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    fireEvent.change(screen.getByLabelText("负责人"), { target: { value: "李四" } });
    expect(await screen.findByText("数据范围不足")).toBeVisible();
    expect(screen.getByRole("button", { name: "清除负责人筛选并重试" })).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "清除负责人筛选并重试" }));
    await waitFor(() => expect(vi.mocked(backendRequest)).toHaveBeenCalledTimes(3));
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(lastParams().has("owner_ref")).toBe(false);
  });
});

describe("PerformanceReportPage permission and empty states", () => {
  it("keeps self mode free of owner filter/ranking and notes the restricted view", async () => {
    serve(makeReport({
      can_view_all: false,
      options: { stores: [{ store_id: "9001", store_name: "SZ01" }], owners: [] },
      currencies: [makeCurrency("USD", {
        owners: [{ rank: 1, key: "本人", totals: makeTotals() }],
      })],
    }));
    renderPage(SELF_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(screen.queryByText("本人")).not.toBeInTheDocument();
    expect(screen.getAllByText("本人数据视图").length).toBeGreaterThan(0);
    expect(screen.getByText(/本人视图不展示负责人排名/)).toBeVisible();
    expect(lastParams().has("owner_ref")).toBe(false);
  });

  it("locks profit, margin and ads cards without gross-profit permission and explains missing hints", async () => {
    serve(makeReport({
      can_view_all: false,
      can_view_profit: false,
      can_view_margin: false,
      currencies: [makeCurrency("USD", {
        current: makeTotals({
          rows: 1,
          sales: "500.00",
          order_profit: null,
          margin_pct: null,
          ads: null,
          sem: null,
          ads_including_sem: null,
          missing: { sales_amount: 1 },
          warnings: ["1 行缺少销售额"],
        }),
        previous: null,
        change_pct: { sales: null, order_profit: null, ads_including_sem: null },
        trend: [],
        stores: [],
        owners: [],
      })],
    }));
    renderPage([VIEW, ORDER]);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    expect(within(screen.getByRole("group", { name: "销售额指标" })).getByText("$500.00")).toBeVisible();
    for (const label of ["订单利润指标", "利润率指标", "广告费（含 SEM）指标"]) {
      const card = screen.getByRole("group", { name: label });
      expect(within(card).getByText("无权限")).toBeVisible();
      expect(within(card).queryByText("$0.00")).not.toBeInTheDocument();
    }
    expect(screen.getAllByText("1 行缺少销售额").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/field:sales:order-profit:gross-profit/).length).toBeGreaterThan(0);
    expect(screen.getByText("利润相关缺项与提示未返回")).toBeVisible();
  });

  it("shows profit while locking only margin when profit-margin field permission is absent", async () => {
    serve(makeReport({
      can_view_all: false,
      can_view_profit: true,
      can_view_margin: false,
      currencies: [makeCurrency("USD", {
        current: makeTotals({ margin_pct: null, missing: {}, warnings: [] }),
        previous: null,
        change_pct: { sales: null, order_profit: null, ads_including_sem: null },
        trend: [],
        stores: [],
        owners: [],
      })],
    }));
    renderPage([VIEW, ORDER, GROSS]);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    expect(screen.getAllByText("$234.57").length).toBeGreaterThan(0);
    expect(within(screen.getByRole("group", { name: "利润率指标" })).getByText("无权限")).toBeVisible();
    expect(screen.getByText("利润率未返回")).toBeVisible();
  });

  it("shows — for uncomparable mixed-currency values while keeping currency warnings", async () => {
    serve(makeReport({
      warnings: ["当期有 1 行币种异常，仅统计美元指标。"],
      currencies: [makeCurrency("USD", {
        current: makeTotals({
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
        previous: makeTotals({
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
    }));
    renderPage(SELF_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    const salesCard = screen.getByRole("group", { name: "销售额指标" });
    expect(within(salesCard).getByText("$25.00")).toBeVisible();
    expect(within(salesCard).getByText("环比 0.00%")).toBeVisible();
    expect(within(salesCard).getByText("上期 $25.00")).toBeVisible();

    const profitCard = screen.getByRole("group", { name: "订单利润指标" });
    expect(within(profitCard).getByText("—")).toBeVisible();
    expect(within(profitCard).getByText("环比 —")).toBeVisible();
    expect(within(profitCard).getByText("上期 $5.00")).toBeVisible();
    expect(within(profitCard).queryByText("$0.00")).not.toBeInTheDocument();

    const adsCard = screen.getByRole("group", { name: "广告费（含 SEM）指标" });
    expect(within(adsCard).getByText("环比 —")).toBeVisible();
    expect(within(adsCard).queryByText("$0.00")).not.toBeInTheDocument();

    expect(screen.getByText("当期有 1 行币种异常，仅统计美元指标。")).toBeVisible();
    expect(screen.getAllByText("币种不一致").length).toBeGreaterThan(0);
  });

  it("keeps real zero values and shows -100.00% when falling to zero", async () => {
    serve(makeReport({
      currencies: [makeCurrency("USD", {
        current: makeTotals({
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
        previous: makeTotals({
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
    }));
    renderPage(SELF_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    expect(screen.getAllByText("环比 -100.00%")).toHaveLength(3);
    expect(within(screen.getByRole("group", { name: "销售额指标" })).getByText("$0.00"))
      .toBeVisible();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("$0.00"))
      .toBeVisible();
    expect(within(screen.getByRole("group", { name: "广告费（含 SEM）指标" })).getByText("$0.00"))
      .toBeVisible();
    // Sales is zero, so the backend does not return a margin percentage.
    expect(within(screen.getByRole("group", { name: "利润率指标" })).getByText("—"))
      .toBeVisible();
  });

  it("shows a 403 result without retry when page permission is missing", async () => {
    vi.mocked(backendRequest).mockRejectedValue(new BackendRequestError(403, "FORBIDDEN"));
    renderPage([VIEW]);

    expect(await screen.findByText("无权限查看运营业绩报表")).toBeVisible();
    expect(screen.queryByRole("button", { name: /^重\s*试$/ })).not.toBeInTheDocument();
  });

  it("shows data.warnings before the empty-result branch without fabricating zero amounts", async () => {
    serve(makeReport({
      currencies: [],
      warnings: ["当期有 2 行币种异常，仅统计美元指标。", "上期有 1 行币种异常，仅统计美元指标。"],
    }));
    renderPage();
    expect(await screen.findByText("当前筛选下暂无运营业绩数据")).toBeVisible();
    expect(screen.getByText("币种异常提示")).toBeVisible();
    expect(screen.getByText("当期有 2 行币种异常，仅统计美元指标。")).toBeVisible();
    expect(screen.getByText("上期有 1 行币种异常，仅统计美元指标。")).toBeVisible();
    expect(screen.queryByText("$0.00")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "店铺业绩及排名" })).not.toBeInTheDocument();
  });
});

describe("PerformanceReportPage authorization cache isolation (QA P1)", () => {
  const restrictedSelf = () => scopedReport({
    canViewAll: false,
    canViewProfit: false,
    canViewMargin: false,
  });

  const queryParamsOf = (url: string) => new URL(url, "http://localhost").searchParams;
  const expectRestrictedSales = async () => {
    expect((await screen.findAllByText("$80.00")).length).toBeGreaterThan(0);
  };
  const authForScope = (
    scope: "full" | "self" | "gross" | "margin",
  ) => makeAuthUser(
    scope === "self"
      ? BASE_PERMISSIONS
      : scope === "gross"
        ? [VIEW, ORDER, VIEW_ALL]
        : scope === "margin"
          ? [VIEW, ORDER, VIEW_ALL, GROSS]
          : FULL_PERMISSIONS,
  );

  it("downgrades full cache to self scope and refetches day instead of showing old owner/profit data", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? restrictedSelf() : makeReport())
    )) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("$1,234.50").length).toBeGreaterThan(0);
    expect(screen.getAllByText("张三").length).toBeGreaterThan(0);
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();

    mode = "self";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await expectRestrictedSales();
    await waitFor(() => expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument());
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("无权限"))
      .toBeVisible();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalled();

    // Returning to day within the old 30s stale window must refetch under the
    // narrowed auth scope rather than serving the cached full response.
    const callsBeforeDay = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBeforeDay);
    });
    await expectRestrictedSales();
    expect(queryParamsOf(calledUrls().at(-1) ?? "").get("period")).toBe("day");
    expect(queryParamsOf(calledUrls().at(-1) ?? "").has("owner_ref")).toBe(false);
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
  });

  it("does not paint old values while permission revalidation is still pending", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? restrictedSelf() : makeReport())
    )) as never);
    const authPending = deferred<AuthUser | undefined>();
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("$1,234.50").length).toBeGreaterThan(0);

    mode = "self";
    vi.mocked(fetchCurrentUser).mockImplementation(() => authPending.promise);
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalled());

    // While re-auth is pending the loading boundary must hide every old value.
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(document.querySelector('[aria-busy="true"]')).not.toBeNull();

    authPending.resolve(makeAuthUser(BASE_PERMISSIONS));
    await expectRestrictedSales();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("无权限"))
      .toBeVisible();
  });

  it("invalidates all cached slices after a 403 denial and never falls back to a cached day view", async () => {
    let mode: "full" | "deny" | "self" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => (
      authForScope(mode === "self" ? "self" : "full")
    ));
    const paramsOf = (url: string) => new URL(url, "http://localhost").searchParams;
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      const params = paramsOf(url);
      if (params.has("owner_ref") && mode !== "full") {
        throw new BackendRequestError(403, "DATA_SCOPE_DENIED");
      }
      return envelope(mode === "self" ? restrictedSelf() : makeReport());
    }) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    fireEvent.change(screen.getByLabelText("负责人"), { target: { value: "李四" } });
    await waitFor(() => expect(lastParams().get("owner_ref")).toBe("李四"));
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    mode = "deny";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("数据范围不足")).toBeVisible();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();

    const callsBeforeDay = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBeforeDay);
    });
    expect(queryParamsOf(calledUrls().at(-1) ?? "").get("period")).toBe("day");
    expect(await screen.findByText("数据范围不足")).toBeVisible();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();

    mode = "self";
    fireEvent.click(screen.getByRole("button", { name: "清除负责人筛选并重试" }));
    await expectRestrictedSales();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
  });

  it("ignores a late broad response after a concurrent narrower request already changed auth scope", async () => {
    const slowWeek = deferred<unknown>();
    let mode: "full" | "self" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    let weekStarted = false;
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      const params = queryParamsOf(url);
      if (params.get("period") === "month") {
        return envelope(restrictedSelf());
      }
      if (params.get("period") === "week" && !weekStarted) {
        weekStarted = true;
        return slowWeek.promise;
      }
      return envelope(mode === "full" ? makeReport() : restrictedSelf());
    }) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });

    mode = "self";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await waitFor(() => expect(weekStarted).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "月报" }));
    await expectRestrictedSales();

    // Old week request resolves with full data belonging to the stale scope.
    slowWeek.resolve(envelope(makeReport()));
    await new Promise((resolve) => setTimeout(resolve, 40));
    await expectRestrictedSales();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();

    const callsBeforeWeek = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBeforeWeek);
    });
    await expectRestrictedSales();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
  });

  it("forces fresh scoped data on reset and hides old cached values while loading", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? restrictedSelf() : makeReport())
    )) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("$1,234.50").length).toBeGreaterThan(0);

    mode = "self";
    const callsBeforeReset = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: /重\s*置/ }));
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBeforeReset);
    });
    await expectRestrictedSales();
    expect(queryParamsOf(calledUrls().at(-1) ?? "").get("period")).toBe("day");
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
  });

  it("isolates caches when the viewer identity changes and removes old viewer slices", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    const client = newClient();
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? restrictedSelf() : makeReport())
    )) as never);
    const view = renderPageWithClient(client, FULL_PERMISSIONS, "7:alice");
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("张三").length).toBeGreaterThan(0);

    mode = "self";
    view.rerender(
      <QueryClientProvider client={client}>
        <PerformanceReportPage
          page={REPORT_PAGE as NavigationPage}
          permissions={FULL_PERMISSIONS}
          viewerKey="8:bob"
        />
      </QueryClientProvider>,
    );
    // New viewer starts at the loading boundary; old values are not painted.
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("张三")).not.toBeInTheDocument();
    await expectRestrictedSales();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();

    const cachedQueries = client.getQueryCache().findAll({
      queryKey: ["sales", "performance-report"],
    });
    expect(cachedQueries.length).toBeGreaterThan(0);
    for (const cached of cachedQueries) {
      expect(String(cached.queryKey[2])).toContain("8:bob");
    }
  });

  it("invalidates cached day data when only profit field permissions are revoked", async () => {
    let mode: "full" | "gross" | "margin" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    const grossRevoked = () => scopedReport({
      canViewAll: true,
      canViewProfit: false,
      canViewMargin: false,
    });
    const marginRevoked = () => scopedReport({
      canViewAll: true,
      canViewProfit: true,
      canViewMargin: false,
      orderProfit: "10.00",
      marginPct: null,
    });
    vi.mocked(backendRequest).mockImplementation((async () => envelope(
      mode === "gross" ? grossRevoked() : mode === "margin" ? marginRevoked() : makeReport(),
    )) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("$234.57").length).toBeGreaterThan(0);

    // Gross profit revoked while view-all itself stays granted.
    mode = "gross";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await expectRestrictedSales();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    for (const label of ["订单利润指标", "利润率指标", "广告费（含 SEM）指标"]) {
      expect(within(screen.getByRole("group", { name: label })).getByText("无权限"))
        .toBeVisible();
    }
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("$234.57")).not.toBeInTheDocument();

    const callsBeforeDay = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBeforeDay);
    });
    await expectRestrictedSales();
    expect(screen.queryByText("$234.57")).not.toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("无权限"))
      .toBeVisible();
  });

  it("invalidates cached day data when only margin field permission is revoked", async () => {
    let mode: "full" | "margin" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    const marginRevoked = () => scopedReport({
      canViewAll: true,
      canViewProfit: true,
      canViewMargin: false,
      orderProfit: "10.00",
      marginPct: null,
    });
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "margin" ? marginRevoked() : makeReport())
    )) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("19.00%").length).toBeGreaterThan(0);

    mode = "margin";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await expectRestrictedSales();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("$10.00"))
      .toBeVisible();
    expect(within(screen.getByRole("group", { name: "利润率指标" })).getByText("无权限"))
      .toBeVisible();
    expect(screen.getByText("利润率未返回")).toBeVisible();
    expect(screen.queryByText("$234.57")).not.toBeInTheDocument();
    expect(screen.queryByText("19.00%")).not.toBeInTheDocument();

    const callsBeforeDay = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBeforeDay);
    });
    await expectRestrictedSales();
    expect(screen.queryByText("19.00%")).not.toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "利润率指标" })).getByText("无权限"))
      .toBeVisible();
  });

  it("re-authorizes and restores full scope only after server grants permission again", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(fetchCurrentUser).mockImplementation(async () => authForScope(mode));
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? restrictedSelf() : makeReport())
    )) as never);
    renderPage(FULL_PERMISSIONS);
    await screen.findByRole("region", { name: "店铺业绩及排名" });
    expect(screen.getAllByText("$1,234.50").length).toBeGreaterThan(0);

    mode = "self";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await expectRestrictedSales();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);

    // Server grants the permissions again: a fresh response must re-verify via
    // auth before widening the scope and must fetch fresh data (not old cache).
    mode = "full";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "月报" }));
    await expect.poll(() => vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(0);
    expect((await screen.findAllByText("$1,234.50")).length).toBeGreaterThan(0);
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(queryParamsOf(calledUrls().at(-1) ?? "").get("period")).toBe("month");
  });
});

describe("PerformanceReportPage second-round QA regressions (A/B/C)", () => {
  const selfReport = () => scopedReport({
    canViewAll: false,
    canViewProfit: false,
    canViewMargin: false,
  });

  const waitLoaded = () => waitFor(() => {
    expect(screen.getByRole("region", { name: "店铺业绩及排名" })).toBeInTheDocument();
    expect(document.querySelector('[aria-busy="true"]')).toBeNull();
  });

  const expectSales = async (value: string) => {
    expect((await screen.findAllByText(value)).length).toBeGreaterThan(0);
  };
  it("B: promotes self to view-all after reauth and updates label, controls, amounts and fields together", async () => {
    let mode: "self" | "all" = "self";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "all" ? makeReport() : selfReport())
    )) as never);
    const authPending = deferred<AuthUser | undefined>();
    vi.mocked(fetchCurrentUser).mockImplementation(() => authPending.promise);
    renderPage(BASE_PERMISSIONS);

    expect(await screen.findAllByText("$80.00")).not.toHaveLength(0);
    expect(screen.getAllByText("本人数据视图").length).toBeGreaterThan(0);
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();

    mode = "all";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1));
    // While re-auth is pending neither the old self view nor the new full
    // response may be painted with mismatched authorization state.
    expect(document.querySelector('[aria-busy="true"]')).not.toBeNull();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();

    authPending.resolve(makeAuthUser(FULL_PERMISSIONS));
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.queryByText("本人数据视图")).not.toBeInTheDocument();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(screen.getAllByText("李四").length).toBeGreaterThan(0);
    expect(screen.getAllByText("$234.57").length).toBeGreaterThan(0);
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(screen.queryByText("无权限")).not.toBeInTheDocument();
    expect(screen.queryByText("利润率未返回")).not.toBeInTheDocument();
  });

  it("A1: 403 reauth downgrade clears invalid owner filter and never resends it", async () => {
    let mode: "full" | "downgraded" = "full";
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      const params = new URL(String(url), "http://localhost").searchParams;
      if (mode === "downgraded") {
        if (params.has("owner_ref")) throw new BackendRequestError(403, "DATA_SCOPE_DENIED");
        return envelope(selfReport());
      }
      return envelope(makeReport());
    }) as never);
    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(BASE_PERMISSIONS));
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();

    fireEvent.change(screen.getByLabelText("负责人"), { target: { value: "李四" } });
    await waitFor(() => expect(lastParams().get("owner_ref")).toBe("李四"));
    await waitLoaded();

    mode = "downgraded";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await expectSales("$80.00");
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(screen.queryByText("李四")).not.toBeInTheDocument();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("无权限"))
      .toBeVisible();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);

    const urls = calledUrls().map((url) => new URL(url, "http://localhost").searchParams);
    const ownerRequests = urls.filter((params) => params.get("owner_ref") === "李四");
    expect(ownerRequests).toHaveLength(1); // only the denied week request after mode switch
    const weekRequests = urls.filter((params) => params.get("period") === "week");
    expect(weekRequests.length).toBeGreaterThanOrEqual(2);
    expect(weekRequests.at(-1)?.has("owner_ref")).toBe(false);
  });

  it("A2: still-authorized owner out-of-scope keeps the filter and error actions", async () => {
    let denyOwner = false;
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      const params = new URL(String(url), "http://localhost").searchParams;
      if (denyOwner && params.has("owner_ref")) {
        throw new BackendRequestError(403, "DATA_SCOPE_DENIED");
      }
      return envelope(makeReport());
    }) as never);
    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(FULL_PERMISSIONS));
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();

    fireEvent.change(screen.getByLabelText("负责人"), { target: { value: "李四" } });
    await waitFor(() => expect(lastParams().get("owner_ref")).toBe("李四"));
    await waitLoaded();

    denyOwner = true;
    const callsBefore = vi.mocked(backendRequest).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("数据范围不足")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toHaveValue("李四");
    expect(screen.getByRole("button", { name: "清除负责人筛选并重试" })).toBeVisible();
    expect(screen.getByRole("button", { name: /^重\s*试$/ })).toBeVisible();
    // Full permission retained: do not auto-clear or refetch without owner.
    expect(vi.mocked(backendRequest).mock.calls.length).toBe(callsBefore + 1);

    fireEvent.click(screen.getByRole("button", { name: /^重\s*试$/ }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThan(callsBefore + 1);
    });
    expect(lastParams().get("owner_ref")).toBe("李四");
    expect(await screen.findByText("数据范围不足")).toBeVisible();
  });

  it("A3: 403 FORBIDDEN also applies re-authorized narrower permissions to the toolbar", async () => {
    let forbidden = false;
    vi.mocked(backendRequest).mockImplementation((async () => {
      if (forbidden) throw new BackendRequestError(403, "FORBIDDEN");
      return envelope(makeReport());
    }) as never);
    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser([VIEW]));
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();

    forbidden = true;
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("无权限查看运营业绩报表")).toBeVisible();
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalled());
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
  });

  it("C1: failed reauth retry revalidates identity, stays error-only while 503 and recovers under new scope", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? selfReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser).mockRejectedValue(
      new BackendRequestError(503, "INTERNAL_ERROR", undefined, "server"),
    );
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();

    mode = "self";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("重新验证登录与权限失败")).toBeVisible();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);
    const reportCallsAfterFailure = vi.mocked(backendRequest).mock.calls.length;
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^重\s*试$/ }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("重新验证登录与权限失败")).toBeVisible();
    expect(vi.mocked(backendRequest).mock.calls.length).toBe(reportCallsAfterFailure);
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();

    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(BASE_PERMISSIONS));
    fireEvent.click(screen.getByRole("button", { name: /^重\s*试$/ }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(3));
    await expectSales("$80.00");
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByText("重新验证登录与权限失败")).not.toBeInTheDocument();
  });

  it("C2: reset while auth revalidation failed also revalidates before fetching full data", async () => {
    let mode: "full" | "self" = "full";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "self" ? selfReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser).mockRejectedValue(
      new BackendRequestError(503, "INTERNAL_ERROR", undefined, "server"),
    );
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();

    mode = "self";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("重新验证登录与权限失败")).toBeVisible();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);

    mode = "full";
    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(FULL_PERMISSIONS));
    fireEvent.click(screen.getByRole("button", { name: /重\s*置/ }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser).mock.calls.length).toBeGreaterThan(1));
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.queryByText("重新验证登录与权限失败")).not.toBeInTheDocument();
  });

  it("C3: margin field revoked then reauth 503 retry keeps error until fresh auth succeeds with gross permissions", async () => {
    let mode: "full" | "gross" = "full";
    let authFails = true;
    const grossReport = () => scopedReport({
      canViewAll: true,
      canViewProfit: true,
      canViewMargin: false,
      sales: "80.00",
      orderProfit: "10.00",
      marginPct: null,
    });
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(mode === "gross" ? grossReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser).mockImplementation(async () => {
      if (authFails) throw new BackendRequestError(503, "INTERNAL_ERROR", undefined, "server");
      return makeAuthUser([VIEW, ORDER, VIEW_ALL, GROSS]);
    });
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();

    mode = "gross";
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("重新验证登录与权限失败")).toBeVisible();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);
    const reportCallsAfterFailure = vi.mocked(backendRequest).mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: /^重\s*试$/ }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("重新验证登录与权限失败")).toBeVisible();
    expect(vi.mocked(backendRequest).mock.calls.length).toBe(reportCallsAfterFailure);
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();

    authFails = false;
    fireEvent.click(screen.getByRole("button", { name: /^重\s*试$/ }));
    await waitFor(() => expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(3));
    await expectSales("$80.00");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "订单利润指标" })).getByText("$10.00"))
      .toBeVisible();
    expect(within(screen.getByRole("group", { name: "利润率指标" })).getByText("无权限"))
      .toBeVisible();
    expect(screen.getByText("利润率未返回")).toBeVisible();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("19.00%")).not.toBeInTheDocument();
    expect(screen.queryByText("重新验证登录与权限失败")).not.toBeInTheDocument();
  });
});

describe("PerformanceReportPage third-round QA regressions (timing A / authority conflict B)", () => {
  const selfReport = () => scopedReport({
    canViewAll: false,
    canViewProfit: false,
    canViewMargin: false,
  });

  const waitLoaded = () => waitFor(() => {
    expect(screen.getByRole("region", { name: "店铺业绩及排名" })).toBeInTheDocument();
    expect(document.querySelector('[aria-busy="true"]')).toBeNull();
  });

  const expectSales = async (value: string) => {
    expect((await screen.findAllByText(value)).length).toBeGreaterThan(0);
  };
  const queryParamsOf = (url: string) => new URL(url, "http://localhost").searchParams;

  it("A-timing: slow 403 reauth pauses rapid period switches and reset, then queries only the latest conditions once", async () => {
    let mode: "full" | "downgraded" = "full";
    vi.mocked(backendRequest).mockImplementation((async (url: string) => {
      const params = new URL(String(url), "http://localhost").searchParams;
      if (mode === "downgraded") {
        if (params.has("owner_ref")) {
          throw new BackendRequestError(403, "DATA_SCOPE_DENIED");
        }
        return envelope(selfReport());
      }
      return envelope(makeReport());
    }) as never);
    const authPending = deferred<AuthUser | undefined>();
    vi.mocked(fetchCurrentUser).mockImplementation(() => authPending.promise);
    renderPage(FULL_PERMISSIONS);
    await waitLoaded();
    fireEvent.change(screen.getByLabelText("负责人"), { target: { value: "李四" } });
    await waitFor(() => expect(lastParams().get("owner_ref")).toBe("李四"));
    await waitLoaded();

    mode = "downgraded";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await waitFor(() => {
      expect(vi.mocked(backendRequest).mock.calls.length).toBeGreaterThanOrEqual(1);
      expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);
    });
    expect(lastParams().get("period")).toBe("week");
    expect(lastParams().get("owner_ref")).toBe("李四");
    const heldCalls = vi.mocked(backendRequest).mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: "月报" }));
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    fireEvent.click(screen.getByRole("button", { name: /重\s*置/ }));
    await new Promise((resolve) => setTimeout(resolve, 40));
    expect(vi.mocked(backendRequest).mock.calls.length).toBe(heldCalls);
    expect(document.querySelector('[aria-busy="true"]')).not.toBeNull();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();

    authPending.resolve(makeAuthUser(BASE_PERMISSIONS));
    await expectSales("$80.00");
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    const urls = calledUrls();
    expect(urls.length).toBe(heldCalls + 1);
    const ownerRequests = urls.filter((url) => queryParamsOf(url).has("owner_ref"));
    expect(ownerRequests).toHaveLength(1);
    const last = queryParamsOf(urls.at(-1) ?? "");
    expect(last.get("period")).toBe("day");
    expect(last.has("owner_ref")).toBe(false);
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);
  });

  it("B1: auth/me old self vs report new full blocks team data after bounded reauth and day switch recovers", async () => {
    let reportMode: "self" | "all" = "self";
    let authMode: "self" | "all" = "self";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(reportMode === "self" ? selfReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser).mockImplementation(async () => (
      makeAuthUser(authMode === "self" ? BASE_PERMISSIONS : FULL_PERMISSIONS)
    ));
    renderPage(BASE_PERMISSIONS);
    await expectSales("$80.00");

    reportMode = "all";
    authMode = "self";
    vi.mocked(backendRequest).mockClear();
    vi.mocked(fetchCurrentUser).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("权限范围与报表数据不一致")).toBeVisible();
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    const weekCalls = calledUrls()
      .map(queryParamsOf)
      .filter((params) => params.get("period") === "week");
    expect(weekCalls).toHaveLength(2); // initial read + one bounded recheck
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(screen.queryByText("李四")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "负责人业绩及排名" })).not.toBeInTheDocument();

    reportMode = "all";
    authMode = "all";
    fireEvent.click(screen.getByRole("button", { name: "日报" }));
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(screen.queryByText("权限范围与报表数据不一致")).not.toBeInTheDocument();
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(vi.mocked(fetchCurrentUser).mock.calls.length).toBeGreaterThanOrEqual(3);
  });

  it("B2: auth/me new full vs report old self blocks display and reset recovers once report matches", async () => {
    let reportMode: "self" | "all" = "self";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(reportMode === "self" ? selfReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(FULL_PERMISSIONS));
    renderPage(FULL_PERMISSIONS);
    expect(await screen.findByText("权限范围与报表数据不一致")).toBeVisible();
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    const dayCalls = calledUrls()
      .map(queryParamsOf)
      .filter((params) => params.get("period") === "day");
    expect(dayCalls).toHaveLength(2); // initial read + one bounded recheck
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();

    reportMode = "all";
    fireEvent.click(screen.getByRole("button", { name: /重\s*置/ }));
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.queryByText("权限范围与报表数据不一致")).not.toBeInTheDocument();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(3);
  });

  it("B3: bounded recheck syncs when auth catches up with report and rebinds the new scope", async () => {
    let reportMode: "self" | "all" = "self";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(reportMode === "self" ? selfReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser)
      .mockResolvedValueOnce(makeAuthUser(BASE_PERMISSIONS))
      .mockResolvedValue(makeAuthUser(FULL_PERMISSIONS));
    renderPage(BASE_PERMISSIONS);
    await expectSales("$80.00");

    reportMode = "all";
    vi.mocked(backendRequest).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    const weekCalls = calledUrls()
      .map(queryParamsOf)
      .filter((params) => params.get("period") === "week");
    expect(weekCalls).toHaveLength(2); // initial read + new scope read after sync
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
  });

  it("B4: bounded recheck syncs reverse conflict when report catches up with auth", async () => {
    const reportSequence: Array<() => ReturnType<typeof makeReport>> = [
      selfReport,
      makeReport,
    ];
    let reportCalls = 0;
    vi.mocked(backendRequest).mockImplementation((async () => {
      const next = reportSequence[Math.min(reportCalls, reportSequence.length - 1)];
      reportCalls += 1;
      return envelope(next());
    }) as never);
    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(FULL_PERMISSIONS));
    renderPage(FULL_PERMISSIONS);
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(reportCalls).toBe(3); // initial stale read + reconcile recheck + new scope read
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(screen.queryByText("权限范围与报表数据不一致")).not.toBeInTheDocument();
  });

  it("B5: reauth failure during capability reconciliation blocks data and retry recovers under fresh full scope", async () => {
    let reportMode: "self" | "all" = "self";
    vi.mocked(backendRequest).mockImplementation((async () => (
      envelope(reportMode === "self" ? selfReport() : makeReport())
    )) as never);
    vi.mocked(fetchCurrentUser).mockRejectedValue(
      new BackendRequestError(503, "INTERNAL_ERROR", undefined, "server"),
    );
    renderPage(BASE_PERMISSIONS);
    await expectSales("$80.00");

    reportMode = "all";
    vi.mocked(backendRequest).mockClear();
    vi.mocked(fetchCurrentUser).mockClear();
    fireEvent.click(screen.getByRole("button", { name: "周报" }));
    expect(await screen.findByText("重新验证登录与权限失败")).toBeVisible();
    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeNull());
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(1);
    expect(calledUrls().map(queryParamsOf).filter((p) => p.get("period") === "week"))
      .toHaveLength(1);
    expect(screen.queryByText("$80.00")).not.toBeInTheDocument();
    expect(screen.queryByText("$1,234.50")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("负责人")).not.toBeInTheDocument();

    vi.mocked(fetchCurrentUser).mockResolvedValue(makeAuthUser(FULL_PERMISSIONS));
    fireEvent.click(screen.getByRole("button", { name: /^重\s*试$/ }));
    await expectSales("$1,234.50");
    expect(screen.getByText("全部业绩视图")).toBeVisible();
    expect(screen.getByLabelText("负责人")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "负责人业绩及排名" })).toBeInTheDocument();
    expect(screen.queryByText("重新验证登录与权限失败")).not.toBeInTheDocument();
    expect(vi.mocked(fetchCurrentUser)).toHaveBeenCalledTimes(2);
  });
});
