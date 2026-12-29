import { describe, expect, it } from "vitest";
import { navigation } from "@/config/navigation";
import {
  getPagePermissionKey,
  getPagePermissionKeys,
  isMockPageAccessibleForRole,
  isMockPageVisibleForRole,
} from "@/shared/permissions/mockAccess";
import {
  SECONDARY_MENU_HIDDEN_PAGE_KEYS,
  secondaryMenuItems,
} from "./secondaryMenuItems";

const expected = {
  products: [
    "products_product_management",
    "products_listing_management",
    "products_woocommerce_product_management",
    "products_clearance_center",
    "products_new_product_analysis",
    "products_launch_tracking",
  ],
  sales: [
    "sales_daily_sales",
    "sales_order_profit",
    "sales_performance_report",
    "sales_review_accelerator",
    "warehouse_wfs_fee_alert",
    "warehouse_removal_disposal",
    "warehouse_inbound_difference",
    "warehouse_inventory_age",
    "operations_log",
    "operations_plan",
  ],
  aftersales: [
    "aftersales_refund_management",
  ],
  finance: [
    "finance_profit_center",
    "finance_sku_cash_profit",
    "finance_order_review",
    "finance_settlement_profit",
    "finance_settlement_reconciliation",
    "finance_settlement_bills",
    "finance_wfs_fees",
    "finance_performance_report",
    "finance_balance_sheet",
    "finance-cash",
    "finance-settings",
    "finance_cost_exception",
    "finance_settings",
    "finance_data_import",
  ],
};

describe("secondary menu cleanup", () => {
  it("hides exactly 21 requested menu entries", () => {
    expect(SECONDARY_MENU_HIDDEN_PAGE_KEYS.size).toBe(21);
  });

  it.each(Object.entries(expected))(
    "shows the expected entries for %s",
    (groupKey, expectedKeys) => {
      const group = navigation.find(
        (item) => item.key === groupKey,
      );

      expect(group).toBeDefined();
      if (!group) return;

      const items = secondaryMenuItems(group, group.children);

      const keys = (items ?? []).flatMap((item) =>
        item && "key" in item
          ? [String(item.key)]
          : [],
      );

      expect(keys).toEqual(expectedKeys);
    },
  );

  it("places the finance cash-flow section after the balance sheet with its 4 pages in order (异常 removed)", () => {
    const group = navigation.find((item) => item.key === "finance");
    expect(group).toBeDefined();
    if (!group) return;
    const section = (secondaryMenuItems(group, group.children) ?? []).find(
      (item) => item && "key" in item && item.key === "finance-cash",
    );
    const children = section && "children" in section ? section.children ?? [] : [];
    expect(children.flatMap((item) => (item && "key" in item ? [String(item.key)] : []))).toEqual([
      "finance_cash_accounts",
      "finance_cash_journal",
      "finance_cash_account_admin",
      "finance_cash_stock",
    ]);
  });

  it("lists the exchange-rate page under the finance settings section", () => {
    const group = navigation.find((item) => item.key === "finance");
    if (!group) throw new Error("finance group missing");
    const section = (secondaryMenuItems(group, group.children) ?? []).find(
      (item) => item && "key" in item && item.key === "finance-settings",
    );
    const children = section && "children" in section ? section.children ?? [] : [];
    expect(children.flatMap((item) => (item && "key" in item ? [String(item.key)] : []))).toEqual(["finance_fx_rates"]);
  });

  it("shows the exchange-rate page to super admins only, even for finance users", () => {
    const group = navigation.find((item) => item.key === "finance");
    if (!group) throw new Error("finance group missing");
    const fxPage = group.children.find((item) => item.key === "finance_fx_rates");
    if (!fxPage) throw new Error("fx page missing");
    const financeUser = ["page:finance:cash-flow:view", "finance:read"];
    expect(isMockPageVisibleForRole("user", fxPage, financeUser)).toBe(false);
    expect(isMockPageAccessibleForRole("user", fxPage, financeUser)).toBe(false);
    expect(isMockPageVisibleForRole("admin", fxPage, ["*"])).toBe(true);
    expect(isMockPageAccessibleForRole("admin", fxPage, ["*"])).toBe(true);

    const keysFor = (permissions: string[]) =>
      (secondaryMenuItems(group, group.children.filter((item) => isMockPageVisibleForRole("user", item, permissions))) ?? [])
        .flatMap((item) => (item && "key" in item ? [String(item.key)] : []));
    expect(keysFor(financeUser)).toContain("finance-cash");
    expect(keysFor(financeUser)).not.toContain("finance-settings");
    expect(keysFor(["*"])).toContain("finance-settings");
  });

  it("lists ADS billing after both SEM pages and checks its separate permission", () => {
    const group = navigation.find((item) => item.key === "ads");
    if (!group) throw new Error("ads group missing");
    const section = (secondaryMenuItems(group, group.children) ?? []).find(
      (item) => item && "key" in item && item.key === "ads-sem",
    );
    const children = section && "children" in section ? section.children ?? [] : [];
    expect(children.flatMap((item) => (item && "key" in item ? [String(item.key)] : []))).toEqual([
      "ads_sem_campaigns",
      "ads_sem_billing",
      "ads_billing",
    ]);

    const billing = group.children.find((item) => item.key === "ads_billing");
    if (!billing) throw new Error("ADS billing missing");
    expect(getPagePermissionKey(billing)).toBe("page:ads:billing:view");
    expect(isMockPageVisibleForRole("user", billing, ["page:ads:sem:view"])).toBe(false);
    expect(isMockPageAccessibleForRole("user", billing, ["page:ads:sem:view"])).toBe(false);
    expect(isMockPageVisibleForRole("user", billing, ["page:ads:billing:view"])).toBe(true);
    expect(isMockPageAccessibleForRole("user", billing, ["page:ads:billing:view"])).toBe(true);

    const adsUser = ["ads:read", "page:ads:campaigns:view", "ads.campaigns.view"];
    for (const key of ["ads_sem_campaigns", "ads_sem_billing"]) {
      const semPage = group.children.find((item) => item.key === key);
      if (!semPage) throw new Error(`${key} missing`);
      expect(semPage.viewPermissionKey).toBe(`page:${key.replaceAll("_", "-").replace("ads-", "ads:")}:view`);
      expect(isMockPageAccessibleForRole("user", semPage, [semPage.viewPermissionKey!])).toBe(true);
      expect(isMockPageVisibleForRole("user", semPage, adsUser)).toBe(false);
      expect(isMockPageAccessibleForRole("user", semPage, adsUser)).toBe(false);
      expect(isMockPageVisibleForRole("admin", semPage, ["*"])).toBe(true);
      expect(isMockPageAccessibleForRole("admin", semPage, ["*"])).toBe(true);
    }
  });

  it("puts 评价加速器 right after 订单利润 under sales, for super admins only (Rocky 2026-12-14)", () => {
    const group = navigation.find((item) => item.key === "sales");
    if (!group) throw new Error("sales group missing");
    const page = group.children.find((item) => item.key === "sales_review_accelerator");
    if (!page) throw new Error("sales_review_accelerator missing");
    expect(page.title).toBe("评价加速器");
    expect(page.path).toBe("/sales/review-accelerator");
    expect(page.viewPermissionKey).toBe("page:sales:review-accelerator:view");
    const salesUser = ["page:sales:order-profit:view", "page:sales:daily-sales:view"];
    expect(isMockPageVisibleForRole("user", page, salesUser)).toBe(false);
    expect(isMockPageAccessibleForRole("user", page, salesUser)).toBe(false);
    expect(isMockPageAccessibleForRole("admin", page, ["*"])).toBe(true);
  });

  it("requires both report and order-profit page permissions for 运营业绩报表 (ALERT-03B)", () => {
    const group = navigation.find((item) => item.key === "sales");
    if (!group) throw new Error("sales group missing");
    const page = group.children.find((item) => item.key === "sales_performance_report");
    if (!page) throw new Error("sales_performance_report missing");
    expect(page.title).toBe("运营业绩报表");
    expect(page.path).toBe("/sales/performance-report");
    expect(getPagePermissionKey(page)).toBe("page:sales:performance-report:view");
    expect(page.viewPermissionKeys).toEqual([
      "page:sales:performance-report:view",
      "page:sales:order-profit:view",
    ]);
    expect(getPagePermissionKeys(page)).toEqual([
      "page:sales:performance-report:view",
      "page:sales:order-profit:view",
    ]);
    expect(page.help.helpUrl).toBe("/help/performance-report.html");
    const reportOnly = ["page:sales:performance-report:view"];
    const orderProfitOnly = ["page:sales:order-profit:view"];
    const bothPagePermissions = [
      "page:sales:performance-report:view",
      "page:sales:order-profit:view",
    ];
    expect(isMockPageVisibleForRole("user", page, reportOnly)).toBe(false);
    expect(isMockPageAccessibleForRole("user", page, reportOnly)).toBe(false);
    expect(isMockPageVisibleForRole("user", page, orderProfitOnly)).toBe(false);
    expect(isMockPageAccessibleForRole("user", page, orderProfitOnly)).toBe(false);
    // Both page permissions, without view-all action, still open self view.
    expect(isMockPageVisibleForRole("user", page, bothPagePermissions)).toBe(true);
    expect(isMockPageAccessibleForRole("user", page, bothPagePermissions)).toBe(true);
    expect(isMockPageAccessibleForRole("admin", page, ["*"])).toBe(true);
    expect(isMockPageAccessibleForRole("user", page, [])).toBe(false);
  });

  it("restores operation logs and hides calendar only in the secondary menu", () => {
    expect(SECONDARY_MENU_HIDDEN_PAGE_KEYS.has("operations_log")).toBe(false);
    expect(SECONDARY_MENU_HIDDEN_PAGE_KEYS.has("operations_calendar")).toBe(true);
    const pages = navigation.flatMap((group) => group.children);
    expect(pages.find((page) => page.key === "operations_log")?.path).toBe("/operations/log");
    expect(pages.find((page) => page.key === "operations_calendar")?.path).toBe("/operations/calendar");
  });

  it("preserves the original page route metadata", () => {
    const pages = navigation.flatMap(
      (group) => group.children,
    );

    for (const key of SECONDARY_MENU_HIDDEN_PAGE_KEYS) {
      expect(pages.find((page) => page.key === key))
        .toBeDefined();
    }
  });

  it("does not hide the independent PMC module", () => {
    const group = navigation.find(
      (item) => item.key === "pmc",
    );

    expect(group).toBeDefined();
    if (!group) return;

    const items = secondaryMenuItems(group, group.children);

    expect(items?.some(
      (item) =>
        item &&
        "key" in item &&
        item.key === "pmc_purchase_board",
    )).toBe(true);
  });

  it("merges warehouse and operations into the sales group without secondary sections (2026-12-23)", () => {
    expect(navigation.find((group) => group.key === "warehouse")).toBeUndefined();
    expect(navigation.find((group) => group.key === "operations")).toBeUndefined();
    const sales = navigation.find((group) => group.key === "sales");
    if (!sales) throw new Error("sales group missing");
    expect(sales.sidebarSections).toBeUndefined();

    const keys = sales.children.map((page) => page.key);
    expect(keys).toEqual(expect.arrayContaining([
      "warehouse_inventory_detail",
      "warehouse_inventory_alert",
      "warehouse_wfs_fee_alert",
      "warehouse_storage_fee",
      "warehouse_inbound_transport",
      "warehouse_removal_disposal",
      "warehouse_pmc_dashboard",
      "warehouse_inbound_difference",
      "warehouse_inventory_age",
      "operations_log",
      "operations_plan",
      "operations_todo",
      "operations_calendar",
      "operations_promotion_center",
    ]));

    const byKey = new Map(sales.children.map((page) => [page.key, page]));
    expect(getPagePermissionKey(byKey.get("warehouse_wfs_fee_alert")!)).toBe("page:warehouse:wfs-fee-alert:view");
    expect(getPagePermissionKey(byKey.get("warehouse_inventory_detail")!)).toBe("page:warehouse:inventory-detail:view");
    expect(getPagePermissionKey(byKey.get("operations_log")!)).toBe("page:operations:log:view");
    expect(getPagePermissionKey(byKey.get("operations_plan")!)).toBe("page:operations:plan:view");
    expect(byKey.get("warehouse_wfs_fee_alert")!.path).toBe("/warehouse/wfs-fee-alert");
    expect(byKey.get("operations_log")!.path).toBe("/operations/log");
  });

  it("removes the purchase menu and its two page entries (2026-12-25)", () => {
    expect(navigation.find((group) => group.key === "purchase")).toBeUndefined();
    expect(navigation.some((group) => group.title === "采购")).toBe(false);
    const pages = navigation.flatMap((group) => group.children);
    expect(pages.find((page) => page.key === "purchase_plan")).toBeUndefined();
    expect(pages.find((page) => page.key === "purchase_order")).toBeUndefined();
  });
});
