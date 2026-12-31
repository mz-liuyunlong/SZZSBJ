/**
 * Navigation template.
 *
 * This file is a project bootstrap template, not runtime code inside the rule pack.
 *
 * When the frontend project is created, copy this file to:
 *
 *   frontend/src/config/navigation.ts
 *
 * After copying, frontend/src/config/navigation.ts becomes the single source of truth for:
 * - Sidebar menu
 * - React Router route registration
 * - Breadcrumb
 * - Tabbar
 * - Page permission keys
 * - Page help links
 *
 * Rules:
 * - Do not hand-code menus inside page components.
 * - Do not create another navigation config.
 * - Do not put emoji into title.
 * - Icon can only be configured through the icon field.
 * - New pages must be added here first.
 */

import {
  AppstoreOutlined,
  BarChartOutlined,
  CustomerServiceOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DeploymentUnitOutlined,
  DollarOutlined,
  RobotOutlined,
  SettingOutlined,
  ShoppingCartOutlined,
  SoundOutlined,
} from '@ant-design/icons';
import { createElement, type ReactElement } from 'react';

export type PageStatus =
  | 'planned'
  | 'building'
  | 'testing'
  | 'ready'
  | 'disabled'
  | 'hidden';

export type PageSource = 'pending' | 'legacy_mysql' | 'new_postgres' | 'cache' | 'openapi' | 'mixed';
export type MigrationMode = 'pending' | 'legacy' | 'iframe' | 'rewrite' | 'native';

export interface PageTab {
  key: string;
  title: string;
}

export interface PageAction {
  key: string;
  title: string;
  permissionKey: string;
  highRisk?: boolean;
}

export interface PageHelp {
  enabled: boolean;
  title: string;
  helpUrl: string;
  openInNewTab: true;
}

export interface NavigationPage {
  sidebarSection?: string;
  description?: string;
  showWhenDisabled?: boolean;
  /** Preserve existing IAM page grants when one page becomes multiple navigation entries. */
  viewPermissionKey?: string;
  /**
   * Optional list of page permissions that must ALL be granted to show/open a
   * page whose backend API also requires multiple page permissions. When
   * omitted, the existing single `viewPermissionKey` behavior is unchanged.
   */
  viewPermissionKeys?: string[];
  key: string;
  title: string;
  path: string;
  phase: number;
  status: PageStatus;
  source: PageSource;
  sourceTables: string[];
  readOnly: boolean;
  migrationMode: MigrationMode;
  permissionKey: string;
  actions?: PageAction[];
  tabs?: PageTab[];
  help: PageHelp;
}

export interface NavigationGroup {
  key: string;
  title: string;
  icon: ReactElement;
  children: NavigationPage[];
  sidebarSections?: { key: string; title: string }[];
}

const defaults = {
  phase: 1,
  status: 'planned' as PageStatus,
  source: 'pending' as PageSource,
  sourceTables: [] as string[],
  readOnly: false,
  migrationMode: 'pending' as MigrationMode,
};

const page = (
  groupKey: string,
  key: string,
  title: string,
  path: string,
  extra: Partial<NavigationPage> = {},
): NavigationPage => ({
  key: `${groupKey}_${key}`,
  title,
  path,
  ...defaults,
  permissionKey: `${groupKey}.${key}.view`,
  help: {
    enabled: true,
    title: `${title}使用说明`,
    helpUrl: `/help/${groupKey}/${key}`,
    openInNewTab: true,
  },
  ...extra,
});

export const navigation: NavigationGroup[] = [
  {
    key: 'dashboard',
    title: '工作台',
    icon: createElement(DashboardOutlined, { 'aria-hidden': true }),
    children: [
      page('dashboard', 'today_sales', '工作台', '/dashboard', {
        status: 'testing',
        readOnly: true,
        migrationMode: 'native',
      }),
      page('dashboard', 'today_profit', '今日利润', '/dashboard/today-profit'),
      page('dashboard', 'ad_spend', '广告花费', '/dashboard/ad-spend'),
      page('dashboard', 'refund_rate', '退款率', '/dashboard/refund-rate'),
      page('dashboard', 'inventory_alert', '库存预警', '/dashboard/inventory-alert'),
      page('dashboard', 'review_alert', 'Review预警', '/dashboard/review-alert'),
      page('dashboard', 'ads_alert', '广告异常', '/dashboard/ads-alert'),
      page('dashboard', 'listing_alert', 'Listing异常', '/dashboard/listing-alert'),
      page('dashboard', 'wfs_alert', 'WFS异常', '/dashboard/wfs-alert'),
      page('dashboard', 'todo', '待办任务', '/dashboard/todo'),
    ],
  },
  {
    key: 'products',
    title: '产品',
    icon: createElement(AppstoreOutlined, { 'aria-hidden': true }),
    children: [
      page('products', 'product_management', '产品管理', '/products/management', {
        help: { enabled: true, title: '产品管理使用说明', helpUrl: '/help/product-management.html', openInNewTab: true },
      }),
      page('products', 'listing_management', 'Listing管理', '/products/listing-management', {
        help: { enabled: true, title: 'Listing管理使用说明', helpUrl: '/help/listing-management.html', openInNewTab: true },
      }),
      page('products', 'woocommerce_product_management', '独立站产品', '/products/woocommerce-product-management', { status: 'testing', viewPermissionKey: 'page:products:woocommerce-product-management:view', readOnly: true, migrationMode: 'native', source: 'pending' }),
      page('products', 'clearance_center', '清货中心', '/products/clearance-center', {
        help: { enabled: true, title: '清货中心使用说明', helpUrl: '/help/clearance-center.html', openInNewTab: true },
        status: 'testing', readOnly: true, migrationMode: 'native',
        viewPermissionKey: 'page:products:clearance-center:view',
      }),
      page('products', 'claim_center', '认领中心', '/products/claim-center'),
      page('products', 'new_product_analysis', '新品表现', '/products/new-product-analysis', {status:'testing',migrationMode:'native',source:'pending'}),
      page('products', 'launch_tracking', '打品跟踪', '/products/launch-tracking', {status:'testing',migrationMode:'native',source:'pending',viewPermissionKey:'page:products:launch-tracking:view', help: { enabled: true, title: '打品详情周期', helpUrl: '/help/tracking-period.html', openInNewTab: true }}),
      page('products', 'lifecycle', '产品生命周期', '/products/lifecycle'),
      page('products', 'grade', '产品等级', '/products/grade'),
    ],
  },
  {
    key: 'sales',
    title: '销售',
    icon: createElement(ShoppingCartOutlined, { 'aria-hidden': true }),
    children: [
      page('sales', 'daily_sales', '每日销售', '/sales/daily-sales'),
      page('sales', 'order_profit', '订单利润', '/sales/order-profit'),
      // ALERT-03B：运营业绩日报/周报/月报（只读，GET /api/sales/performance-report）。
      page('sales', 'performance_report', '运营业绩报表', '/sales/performance-report', {
        status: 'building',
        readOnly: true,
        source: 'new_postgres',
        migrationMode: 'native',
        viewPermissionKey: 'page:sales:performance-report:view',
        // ALERT-03A GET /api/sales/performance-report requires BOTH page
        // permissions; the menu and route guard must match the API gate.
        // View-all remains an independent action permission (self view works
        // without it).
        viewPermissionKeys: [
          'page:sales:performance-report:view',
          'page:sales:order-profit:view',
        ],
        sourceTables: ['mart_daily_sales_item_day'],
        help: {
          enabled: true,
          title: '运营业绩报表使用说明',
          helpUrl: '/help/performance-report.html',
          openInNewTab: true,
        },
      }),
      // 2026-12-14 Rocky：销售下新增「评价加速器」，排在订单利润后面（只读 /api/sales/review-accelerator）。
      page('sales', 'review_accelerator', '评价加速器', '/sales/review-accelerator', {
        status: 'building', readOnly: true, viewPermissionKey: 'page:sales:review-accelerator:view',
      }),
      page('sales', 'review_dashboard', 'Review看板', '/sales/review-dashboard'),
      page('sales', 'restock_suggestion', '补货建议', '/sales/restock-suggestion'),
      page('sales', 'shipping_plan', '发货计划', '/sales/shipping-plan'),
      page('sales', 'trend', '销售趋势', '/sales/trend'),
      // 2026-12-23 负责人要求：原「仓库」「运营」两个一级菜单并入「销售」，不再单设一级菜单，
      // 也不分二级分组（不使用 sidebarSections）。页面 key、权限点、路由、帮助地址保持原值。
      page('warehouse', 'inventory_detail', '库存明细', '/warehouse/inventory-detail', { viewPermissionKey: 'page:warehouse:inventory-detail:view' }),
      page('warehouse', 'inventory_alert', '库存预警', '/warehouse/inventory-alert', { viewPermissionKey: 'page:warehouse:inventory-alert:view' }),
      page('warehouse', 'wfs_fee_alert', 'WFS费用异常', '/warehouse/wfs-fee-alert', { viewPermissionKey: 'page:warehouse:wfs-fee-alert:view' }),
      page('warehouse', 'storage_fee', '仓储费', '/warehouse/storage-fee', { viewPermissionKey: 'page:warehouse:storage-fee:view' }),
      page('warehouse', 'inbound_transport', '入库运输', '/warehouse/inbound-transport', { viewPermissionKey: 'page:warehouse:inbound-transport:view' }),
      page('warehouse', 'removal_disposal', '移除/弃置', '/warehouse/removal-disposal', { viewPermissionKey: 'page:warehouse:removal-disposal:view' }),
      page('warehouse', 'pmc_dashboard', 'PMC看板', '/warehouse/pmc-dashboard', { viewPermissionKey: 'page:warehouse:pmc-dashboard:view' }),
      page('warehouse', 'inbound_difference', '入库差异', '/warehouse/inbound-difference', { viewPermissionKey: 'page:warehouse:inbound-difference:view' }),
      page('warehouse', 'inventory_age', '库存库龄', '/warehouse/inventory-age', { viewPermissionKey: 'page:warehouse:inventory-age:view' }),
      page('operations', 'log', '运营日志', '/operations/log', { viewPermissionKey: 'page:operations:log:view' }),
      page('operations', 'plan', '运营计划', '/operations/plan', { viewPermissionKey: 'page:operations:plan:view', help: { enabled: true, title: '商品计划销量与导出', helpUrl: '/help/operation-plan-export.html', openInNewTab: true } }),
      page('operations', 'todo', '运营待办', '/operations/todo', { viewPermissionKey: 'page:operations:todo:view' }),
      page('operations', 'calendar', '运营日历', '/operations/calendar', { viewPermissionKey: 'page:operations:calendar:view' }),
      page('operations', 'promotion_center', '推广中心', '/operations/promotion-center', {
        viewPermissionKey: 'page:operations:promotion-center:view',
        tabs: [{ key: 'evaluation', title: '测评' }, { key: 'order_brushing', title: '刷单' }],
      }),
    ],
  },
  {
    key: 'ads',
    title: '广告',
    icon: createElement(SoundOutlined, { 'aria-hidden': true }),
    sidebarSections: [{ key: 'ads-sem', title: 'SEM' }],
    children: [
      page('ads', 'overview', '广告总览', '/ads/overview'),
      page('ads', 'campaigns', '广告活动', '/ads/campaigns', {
        help: { enabled: true, title: '广告组商品查询', helpUrl: '/help/ads-group-items.html', openInNewTab: true },
      }),
      page('ads', 'keyword_library', '词库', '/ads/keyword-library'),
      page('ads', 'keyword_rank', '关键词排名', '/ads/keyword-rank'),
      page('ads', 'negative_keywords', '否定关键词', '/ads/negative-keywords'),
      page('ads', 'search_terms', '搜索词', '/ads/search-terms'),
      page('ads', 'ai_optimization_log', 'AI优化记录', '/ads/ai-optimization-log'),
      page('ads', 'bid_adjustment_log', '调价记录', '/ads/bid-adjustment-log'),
      page('ads', 'operation_log', '操作日志', '/ads/operation-log'),
      // 2026-12-01 Rocky：广告 → SEM 分组两页（PR-SEM-2），只读 /api/ads/sem。
      page('ads', 'sem_campaigns', 'SEM 广告活动', '/ads/sem/campaigns', {
        sidebarSection: 'ads-sem', status: 'building', readOnly: true, viewPermissionKey: 'page:ads:sem-campaigns:view',
      }),
      page('ads', 'sem_billing', 'SEM 账单', '/ads/sem/billing', {
        sidebarSection: 'ads-sem', status: 'building', readOnly: true, viewPermissionKey: 'page:ads:sem-billing:view',
      }),
      page('ads', 'billing', 'ADS账单', '/ads/sem/ads-billing', {
        sidebarSection: 'ads-sem', status: 'testing', readOnly: true,
        viewPermissionKey: 'page:ads:billing:view', source: 'new_postgres',
        help: { enabled: true, title: 'ADS账单使用说明', helpUrl: '/help/ads-billing.html', openInNewTab: true },
        sourceTables: ['fact_ads_billing_invoices', 'fact_ads_billing_invoice_items'],
      }),
    ],
  },
  {
    key: 'aftersales',
    title: '售后',
    icon: createElement(CustomerServiceOutlined, { 'aria-hidden': true }),
    children: [
      page('aftersales', 'refund_management', '退款管理', '/aftersales/refund-management'),
      page('aftersales', 'return_management', '退货管理', '/aftersales/return-management'),
      page('aftersales', 'customer_messages', '客户消息', '/aftersales/customer-messages'),
      page('aftersales', 'case_management', 'Case管理', '/aftersales/case-management'),
      page('aftersales', 'claims', '索赔/赔付', '/aftersales/claims'),
      page('aftersales', 'negative_feedback', '负面反馈', '/aftersales/negative-feedback'),
      page('aftersales', 'statistics', '售后统计', '/aftersales/statistics'),
    ],
  },
  {
    key: 'finance',
    title: '财务',
    icon: createElement(DollarOutlined, { 'aria-hidden': true }),
    sidebarSections: [{ key: 'finance-cash', title: '资金流水' }, { key: 'finance-settings', title: '财务设置' }],
    children: [
      // 2026-11-02 财务菜单按业务（Rocky）确认的 Demo 10 个标签重排；新增页面的导航与权限点待负责人批准（PR-D），本地预览先行。
      page('finance', 'profit_center', '经营总览', '/finance/profit-center'),
      page('finance', 'sku_cash_profit', '现金利润', '/finance/sku-cash-profit'),
      // 2026-11-27 Rocky：订单审核（结算利润 V3 PR-OR）：按期审订单行的产品成本，读写 /api/finance/order-review。
      page('finance', 'order_review', '订单审核', '/finance/order-review', {
        status: 'building', readOnly: false, viewPermissionKey: 'page:finance:order-review:view',
      }),
      page('finance', 'settlement_profit', '结算利润', '/finance/settlement-profit'),
      // 2026-11-10 Rocky：回款对账上线（沃尔玛账单同步 + 到账配对 + 初审 / 终审），读写 /api/finance/payout-recon。
      page('finance', 'settlement_reconciliation', '回款对账', '/finance/settlement-reconciliation', {
        status: 'building', readOnly: false, viewPermissionKey: 'page:finance:settlement-reconciliation:view',
      }),
      page('finance', 'settlement_bills', '结算账单', '/finance/settlement-bills', {
        status: 'testing', readOnly: true, viewPermissionKey: 'page:finance:settlement-bills:view',
        help: { enabled: true, title: '结算账单使用说明', helpUrl: '/help/settlement-bills.html', openInNewTab: true },
      }),
      // 2026-11-12 Rocky：WFS 费用明细（结算服务费 + 仓储费 + 入库运费，一张表一列费用类型），读写 /api/finance/wfs-fees。
      page('finance', 'wfs_fees', 'WFS 费用明细', '/finance/wfs-fees', {
        status: 'building', readOnly: false, viewPermissionKey: 'page:finance:wfs-fees:view',
      }),
      page('finance', 'performance_report', '财务报表', '/finance/performance-report'),
      page('finance', 'balance_sheet', '资产负债表', '/finance/balance-sheet'),
      page('finance', 'cash_accounts', '账户总览（按月）', '/finance/cash/accounts', {
        sidebarSection: 'finance-cash', status: 'building', readOnly: true, viewPermissionKey: 'page:finance:cash-flow:view',
      }),
      // 2026-11-04 Rocky：「日记账（初审·终审）」改名「日记账」；资金异常并入日记账显示，去掉「异常」页。
      page('finance', 'cash_journal', '日记账', '/finance/cash/journal', {
        help: { enabled: true, title: '日记账使用说明', helpUrl: '/help/cash-journal.html', openInNewTab: true },
        sidebarSection: 'finance-cash', status: 'building', readOnly: false, viewPermissionKey: 'page:finance:cash-flow:view',
      }),
      // 2026-11-05 Rocky：新增账户在页面上做（含现金这种手工录入的账户），不用再改配置文件。
      page('finance', 'cash_account_admin', '账户管理', '/finance/cash/account-admin', {
        sidebarSection: 'finance-cash', status: 'building', readOnly: false, viewPermissionKey: 'page:finance:cash-account-admin:view',
      }),
      page('finance', 'cash_stock', '备货资金', '/finance/cash/stock', {
        sidebarSection: 'finance-cash', status: 'building', readOnly: true, viewPermissionKey: 'page:finance:cash-flow:view',
      }),
      page('finance', 'fx_rates', '资金 汇率', '/finance/fund-settings/fx-rates', {
        sidebarSection: 'finance-settings', status: 'building', readOnly: true, viewPermissionKey: 'page:finance:fx-rates:view',
      }),
      page('finance', 'cost_exception', '成本异常处理', '/finance/cost-exception'),
      page('finance', 'settings', '口径与设置', '/finance/settings'),
      page('finance', 'data_import', '数据导入', '/finance/data-import', {
        status: 'building', readOnly: true,
        tabs: [{ key: 'tasks', title: '导入任务' }, { key: 'templates', title: '导入模板' }, { key: 'history', title: '导入历史' }, { key: 'failures', title: '失败记录' }],
      }),
    ],
  },
  // 2026-12-25 负责人要求：去掉「采购」一级菜单（采购计划、采购单），不再保留入口。
  {
    // PMC group approved by Rocky 2026-09-24 (PRP pmc-purchase-board §2, option A); owner review in PR.
    sidebarSections: [{ key: 'pmc-domestic', title: '国内仓' }, { key: 'pmc-wfs', title: 'WFS' }, { key: 'pmc-settings', title: 'PMC 设置' }],
    key: 'pmc',
    title: 'PMC',
    icon: createElement(DeploymentUnitOutlined, { 'aria-hidden': true }),
    children: [
      page('pmc', 'purchase_board', '采购看板', '/pmc/purchase-board', {
        status: 'testing',
        source: 'new_postgres',
        migrationMode: 'native',
        sourceTables: ['dws_purchase_board', 'dws_purchase_sku_cycle', 'dws_purchase_pending', 'dwd_purchase_plan'],
        readOnly: true,
        // Backend permission key (docs/api/pmc-purchase-api.md); the frontend does not enforce it.
        permissionKey: 'pmc:purchase:read',
      }),
      page('pmc', 'logistics', '物流', '/pmc/logistics', { readOnly: true }),
      page('pmc', 'domestic_batches', '批次看板', '/pmc/domestic/batches', {
        sidebarSection: 'pmc-domestic', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        sourceTables: ['mart_domestic_inbound_batch_board', 'gov_domestic_board_publications'],
        permissionKey: 'pmc:domestic-batch:read', viewPermissionKey: 'page:pmc:domestic-warehouse-board:view', readOnly: true,
      }),
      page('pmc', 'packing_approval', '打包单审批', '/pmc/domestic/packing-approval', {
        sidebarSection: 'pmc-domestic', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        viewPermissionKey: 'page:pmc:domestic-warehouse-board:view',
      }),
      page('pmc', 'packing_warehouse', '仓库打包', '/pmc/domestic/packing-warehouse', {
        sidebarSection: 'pmc-domestic', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        viewPermissionKey: 'page:pmc:domestic-warehouse-board:view',
      }),
      // 打包费审核（Rocky 2026-11-05：放在国内仓下面，和仓库打包同级）。只给有「查看打包费审核」的人显示；
      // 接口同时要国内仓看板查看权限。
      page('pmc', 'packing_fee', '打包费', '/pmc/domestic/packing-fee', {
        sidebarSection: 'pmc-domestic', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        viewPermissionKey: 'action:pmc:domestic-warehouse-board:packing-fee-view',
        sourceTables: ['ops_domestic_packing_fee_reviews', 'ops_domestic_packing_fee_review_events'],
      }),
      // 待创建货件（Rocky 2026-12-08：第一期 = 国内仓 + 这一页）。原「系统货件」占位并进这一页的货件行。
      page('pmc', 'wfs_pending_packing', '待创建货件', '/pmc/wfs/pending-packing', {
        sidebarSection: 'pmc-wfs', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        viewPermissionKey: 'page:pmc:wfs-pending-packing:view',
        sourceTables: ['ops_domestic_packing_orders', 'ops_domestic_packing_box_sets', 'ops_wfs_box_holds', 'ops_wfs_creation_operations', 'ops_wfs_creation_tickets'],
        help: { enabled: true, title: '待创建货件使用说明', helpUrl: '/help/pmc-wfs-pending-creation.html', openInNewTab: true },
      }),
      page('pmc', 'wfs_shipment_board', '货件管理', '/pmc/wfs/shipments', {
        sidebarSection: 'pmc-wfs', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        viewPermissionKey: 'page:pmc:wfs-shipment-board:view',
        help: { enabled: true, title: '货件管理使用说明', helpUrl: '/help/pmc-wfs-shipment-board.html', openInNewTab: true },
        sourceTables: ['ops_wfs_creation_operations', 'ops_wfs_creation_tickets', 'ods_lingxing_wfs_shipments', 'ods_lingxing_shipping_lists', 'ods_lingxing_shipping_list_items', 'ods_lingxing_shipping_list_logistics', 'gov_wfs_board_publications', 'mart_wfs_shipment_board', 'mart_wfs_shipment_item_board', 'mart_wfs_product_board', 'dim_lingxing_stores'],
      }),
      // PMC 设置第一期只有「WFS 店铺设置」（Rocky 2026-12-08）：建 WFS 货件时自动带出的默认值。
      page('pmc', 'wfs_store_settings', 'WFS 店铺设置', '/pmc/settings/wfs/stores', {
        sidebarSection: 'pmc-settings', status: 'testing', source: 'new_postgres', migrationMode: 'native',
        viewPermissionKey: 'page:pmc:wfs-store-settings:view',
        sourceTables: ['ref_wfs_store_creation_defaults', 'evt_wfs_settings_changes'],
        help: { enabled: true, title: 'WFS 店铺设置使用说明', helpUrl: '/help/pmc-wfs-store-settings.html', openInNewTab: true },
      }),
    ],
  },
  {
    key: 'ai_center',
    title: 'AI中心',
    icon: createElement(RobotOutlined, { 'aria-hidden': true }),
    children: [
      page('ai_center', 'assistant', 'AI助手', '/ai-center/assistant'),
      page('ai_center', 'ads_optimization', '广告优化', '/ai-center/ads-optimization'),
      page('ai_center', 'keyword_launch', '关键词投放', '/ai-center/keyword-launch', { status: 'testing', source: 'pending' }),
      page('ai_center', 'image_generation', '图片生成', '/ai-center/image-generation'),
      page('ai_center', 'copywriting', '文案生成', '/ai-center/copywriting'),
      page('ai_center', 'product_research', '智能选品', '/ai-center/product-research'),
      page('ai_center', 'competitor_analysis', '竞品分析', '/ai-center/competitor-analysis'),
    ],
  },
  {
    key: 'data_center',
    title: '数据中心',
    icon: createElement(DatabaseOutlined, { 'aria-hidden': true }),
    children: [
      page('data_center', 'approval_workspace', '审批工作台', '/data-center/approval-workspace', {
        viewPermissionKey: 'page:data-center:approval-workspace:view',
        help: { enabled: true, title: '审批工作台使用说明', helpUrl: '/help/approval-workspace.html', openInNewTab: true },
        actions: [{
          key: 'view_all', title: '查看全部审批单',
          permissionKey: 'action:data-center:approval-workspace:view-all', highRisk: true,
        }],
        tabs: [
          { key: 'my_submissions', title: '我的提交' }, { key: 'pending', title: '待审批' },
          { key: 'approved', title: '已审批' }, { key: 'rejected', title: '驳回记录' },
        ],
      }),
      page('data_center', 'walmart_monitoring', '沃尔玛监控', '/data-center/walmart-monitoring', {
        tabs: [{ key: 'product', title: '商品监控' }, { key: 'price', title: '价格监控' }, { key: 'listing', title: 'Listing监控' }, { key: 'seller', title: '跟卖监控' }],
      }),
      page('data_center', 'alert_center', '预警中心', '/data-center/alert-center', {
        tabs: [{ key: 'rules', title: '预警规则' }, { key: 'messages', title: '预警消息' }],
      }),
      page('data_center', 'data_import', '数据导入', '/data-center/data-import', {
        tabs: [{ key: 'tasks', title: '导入任务' }, { key: 'templates', title: '导入模板' }, { key: 'history', title: '导入历史' }, { key: 'failed', title: '失败记录' }],
      }),
      page('data_center', 'data_export', '数据导出', '/data-center/data-export', {
        tabs: [{ key: 'tasks', title: '导出任务' }, { key: 'history', title: '导出历史' }],
      }),
      page('data_center', 'walmart_remote', '沃尔玛采集', '/data-center/walmart-remote', {
        help: { enabled: true, title: '沃尔玛采集使用说明', helpUrl: '/help/walmart-remote.html', openInNewTab: true },
      }),
      page('data_center', 'task_center', '任务中心', '/data-center/task-center', {
        help: { enabled: true, title: '任务中心同步任务帮助', helpUrl: '/help/task-center.html', openInNewTab: true },
        tabs: [{ key: 'sync', title: '同步任务' }, { key: 'schedule', title: '定时任务' }, { key: 'history', title: '历史记录' }, { key: 'failed', title: '失败记录' }],
      }),
      page('data_center', 'api_docs', 'API文档', '/data-center/api-docs', {
        source: 'openapi',
        migrationMode: 'native',
        permissionKey: 'data_center.api_docs.view',
        tabs: [{ key: 'api-list', title: '接口列表' }, { key: 'openapi', title: 'OpenAPI' }, { key: 'error-codes', title: '错误码' }, { key: 'permissions', title: '权限说明' }],
      }),
      page('data_center', 'documentation', '文档', '/data-center/documentation', {
        status: 'hidden',
      }),
    ],
  },
  {
    key: 'statistics',
    title: '统计',
    icon: createElement(BarChartOutlined, { 'aria-hidden': true }),
    children: [
      page('statistics', 'business_overview', '经营总览', '/statistics/business-overview'),
      page('statistics', 'account_health', '账号健康', '/statistics/account-health'),
      page('statistics', 'product_performance', '产品表现', '/statistics/product-performance'),
      page('statistics', 'return_analysis', '退货分析', '/statistics/return-analysis'),
      page('statistics', 'sales_analysis', '销售分析', '/statistics/sales-analysis'),
      page('statistics', 'profit_analysis', '利润分析', '/statistics/profit-analysis'),
      page('statistics', 'ads_analysis', '广告分析', '/statistics/ads-analysis'),
      page('statistics', 'inventory_analysis', '库存分析', '/statistics/inventory-analysis'),
    ],
  },
  {
    key: 'settings',
    title: '设置',
    icon: createElement(SettingOutlined, { 'aria-hidden': true }),
    children: [
      page('settings', 'user_management', '用户管理', '/settings/user-management', {
        tabs: [{ key: 'users', title: '用户列表' }, { key: 'roles', title: '分配角色' }, { key: 'org', title: '组织架构' }, { key: 'data-scope', title: '用户数据范围' }],
      }),
      page('settings', 'fee_rules', '费用规则', '/settings/fee-rules'),
      page('settings', 'role_management', '角色管理', '/settings/role-management', {
        help: { enabled: true, title: '角色管理使用说明', helpUrl: '/help/role-management.html', openInNewTab: true },
        tabs: [{ key: 'roles', title: '角色列表' }, { key: 'pages', title: '页面权限' }, { key: 'actions', title: '动作权限' }, { key: 'data-scope', title: '数据权限' }, { key: 'high-risk', title: '高危动作' }, { key: 'changes', title: '权限变更记录' }],
      }),
    page('settings', 'business_config', '业务配置', '/settings/business-config', {
      help: { enabled: true, title: '通知规则使用说明', helpUrl: '/help/notification-studio.html', openInNewTab: true },
    }),
      page('settings', 'system_config', '系统配置', '/settings/system-config', {
        status: 'testing',
        source: 'new_postgres',
        migrationMode: 'native',
        readOnly: false,
        viewPermissionKey: 'page:settings:system-config:view',
        tabs: [{ key: 'integrations', title: '平台集成' }, { key: 'erp', title: 'ERP 集成' }, { key: 'logistics', title: '物流集成' }, { key: 'api-policy', title: '接口策略' }, { key: 'parameters', title: '系统参数' }],
      }),
      page('settings', 'logs', '日志', '/settings/logs', {
        tabs: [{ key: 'operation', title: '操作日志' }, { key: 'system', title: '系统日志' }, { key: 'api', title: '接口日志' }, { key: 'permission', title: '权限变更日志' }, { key: 'fee-rule', title: '费用规则日志' }],
      }),
      page('settings', 'personal_center', '个人中心', '/settings/personal-center', {
        status: 'hidden',
      }),
    ],
  },
];


/** Old container URLs redirect without registering a page or restoring a legacy top tab. */
export const navigationRedirects: Readonly<Record<string, string>> = {
  '/pmc/wfs/created-shipments': '/pmc/wfs/shipments',
  '/dashboard/today-sales': '/dashboard',
  '/pmc/domestic-warehouse-board': '/pmc/domestic/batches',
};
