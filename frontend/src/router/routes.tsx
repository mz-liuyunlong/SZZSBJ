import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { useState, type ReactNode } from "react";
import AuthLayout from "@/layouts/auth/AuthLayout";
import MainLayout from "@/layouts/MainLayout";
import { clearTabWorkspaceStorage } from "@/layouts/useTabWorkspace";
import ComingSoonPage from "@/pages/ComingSoonPage";
import DashboardHomePage from "@/pages/dashboard/DashboardHomePage";
import ForgotPasswordPage from "@/pages/auth/ForgotPasswordPage";
import PasswordSetupPage from "@/pages/auth/PasswordSetupPage";
import OnboardingGuidePage from "@/pages/help/OnboardingGuidePage";
import LoginPage from "@/pages/auth/LoginPage";
import NotFoundPage from "@/pages/errors/NotFoundPage";
import ListingManagementPage from "@/pages/products/ListingManagementPage";
import WooCommerceProductManagementPage from "@/pages/products/woocommerce/WooCommerceProductManagementPage";
import NewProductPages from "@/pages/products/new-product/NewProductPages";
import ClearanceCenterPage from "@/pages/products/ClearanceCenterPage";
import ProductManagementPage from "@/pages/products/ProductManagementPage";
import DailySalesPage from "@/pages/sales/DailySalesPage";
import OrderProfitPage from "@/pages/sales/OrderProfitPage";
import PerformanceReportPage from "@/pages/sales/performance-report/PerformanceReportPage";
import ReviewAcceleratorPage from "@/pages/sales/review-accelerator/ReviewAcceleratorPage";
import RefundManagementPage from "@/pages/aftersales/RefundManagementPage";
import AdsCampaignsPage from "@/pages/ads/campaigns/AdsCampaignsPage";
import AdsBillingPage from "@/pages/ads/AdsBillingPage";
import SemBillingPage from "@/pages/ads/sem/SemBillingPage";
import SemCampaignsPage from "@/pages/ads/sem/SemCampaignsPage";
import KeywordLaunchPage from "@/pages/ai-center/keyword-launch/KeywordLaunchPage";
import AIAssistantPage from "@/pages/ai-center/AIAssistantPage";
import KeywordLibraryPage from "@/pages/ads/keyword-library/KeywordLibraryPage";
import OperationLogPage from "@/pages/operations/OperationLogPage";
import OperationPlanPage from "@/pages/operations/OperationPlanPage";
import SyncTaskPage from "@/pages/data-center/SyncTaskPage";
import WalmartRemotePage from "@/pages/data-center/WalmartRemotePage";
import ApprovalWorkspacePage from "@/pages/data-center/approval-workspace/ApprovalWorkspacePage";
import { Arr05FillModal } from "@/pages/data-center/approval-workspace/components/Arr05WorkbenchModals";
import ApiDocsPage from "@/pages/data-center/ApiDocsPage";
import DataImportPage from "@/pages/data-center/DataImportPage";
import FinancePageSwitch from "@/pages/finance/FinancePageSwitch";
import WfsFeeAlertPage from "@/pages/warehouse/WfsFeeAlertPage";
import PurchaseBoardPage from "@/pages/pmc/purchase-board/PurchaseBoardPage";
import DomesticWarehousePage from "@/pages/pmc/domestic-warehouse/DomesticWarehousePage";
import PendingCreationPage from "@/pages/pmc/wfs/PendingCreationPage";
import ShipmentBoardPage from "@/pages/pmc/wfs/ShipmentBoardPage";
import WfsStoreSettingsPage from "@/pages/pmc/wfs/WfsStoreSettingsPage";
import UserManagementPage from "@/pages/settings/UserManagementPage";
import RoleManagementPage from "@/pages/settings/RoleManagementPage";
import FeeRulesPage from "@/pages/settings/FeeRulesPage";
import BusinessConfigPage from "@/pages/settings/BusinessConfigPage";
import SystemConfigPage from "@/pages/settings/SystemConfigPage";
import { navigation, navigationRedirects } from "@/config/navigation";
import { DEFAULT_BUSINESS_PATH, resolveRoute } from "@/router/routeResolver";
import { DEFAULT_AUTH_USER, type AuthUser } from "@/pages/auth/authTypes";
import { isMockPageAccessibleForRole } from "@/shared/permissions/mockAccess";

interface AppRoutesProps {
  mockLoggedIn: boolean;
  currentUser?: AuthUser;
  onLogin: (user: AuthUser) => void;
  onLogout: () => void | Promise<void>;
}

function AuthRoute({
  children,
  mockLoggedIn,
}: {
  children: ReactNode;
  mockLoggedIn: boolean;
}) {
  return mockLoggedIn ? (
    <Navigate replace to={DEFAULT_BUSINESS_PATH} />
  ) : (
    <AuthLayout>{children}</AuthLayout>
  );
}

function PublicAuthRoute({ children }: { children: ReactNode }) {
  return <AuthLayout>{children}</AuthLayout>;
}

function shouldShowOnboardingAfterLogin() {
  if (typeof window === "undefined") return false;
  return window.sessionStorage.getItem("szzsbj_show_onboarding_after_login") === "1";
}

function isAlertCardReturnPath(path: string): boolean {
  return (
    path.startsWith("/alert-actions/arr05") ||
    path.startsWith("/data-center/approval-workspace") ||
    path.startsWith("/warehouse/wfs-fee-alert")
  );
}

function clearShowOnboardingAfterLogin(): void {
  try {
    sessionStorage.removeItem("szzsbj_show_onboarding_after_login");
  } catch {
    // Ignore storage failures.
  }
}

function firstAccessibleBusinessPath(user: AuthUser): string {
  const page = navigation
    .flatMap((group) => group.children)
    .find((item) =>
      isMockPageAccessibleForRole(user.role, item, user.permissions),
    );

  return page?.path ?? "/help/onboarding";
}

function LoginRoute({
  mockLoggedIn,
  onLogin,
}: Pick<AppRoutesProps, "mockLoggedIn" | "onLogin">) {
  const navigate = useNavigate();
  const location = useLocation();
  const redirect = new URLSearchParams(location.search).get("redirect");
  const [loginTarget, setLoginTarget] = useState<string | null>(null);
  const safeRedirect =
    redirect &&
    redirect.startsWith("/") &&
    !redirect.startsWith("//") &&
    isAlertCardReturnPath(redirect)
      ? redirect
      : null;

  if (mockLoggedIn) {
    return (
      <Navigate
        replace
        to={loginTarget ?? safeRedirect ?? DEFAULT_BUSINESS_PATH}
      />
    );
  }

  return (
    <AuthLayout>
      <LoginPage
        onLogin={(user) => {
          const shouldOpenOnboarding = shouldShowOnboardingAfterLogin();

          // 登录后开启新的页面标签会话，不恢复旧的 Listing 等标签。
          // 仅清除标签记录，不清除身份凭证或业务数据。
          clearTabWorkspaceStorage();
          const target =
            safeRedirect ??
            (shouldOpenOnboarding
              ? "/help/onboarding"
              : firstAccessibleBusinessPath(user));
          setLoginTarget(target);
          onLogin(user);
          clearShowOnboardingAfterLogin();
          navigate(target, { replace: true });
        }}
      />
    </AuthLayout>
  );
}

function BusinessRoute({
  mockLoggedIn,
  currentUser,
  onLogout,
}: Pick<AppRoutesProps, "mockLoggedIn" | "currentUser" | "onLogout">) {
  const location = useLocation();
  const navigate = useNavigate();
  const resolution = resolveRoute(location.pathname);

  if (!mockLoggedIn) {
    const fullPath = location.pathname + location.search;
    return (
      <Navigate
        replace
        to={
          isAlertCardReturnPath(location.pathname)
            ? `/login?redirect=${encodeURIComponent(fullPath)}`
            : "/login"
        }
      />
    );
  }

  const activeUser = currentUser ?? DEFAULT_AUTH_USER;
  const defaultPath = firstAccessibleBusinessPath(activeUser);

  const redirect = navigationRedirects[location.pathname];
  if (redirect) return <Navigate replace to={location.pathname === "/pmc/wfs/created-shipments" ? redirect + location.search : redirect} />;

  if (location.pathname === "/") {
    return <Navigate replace to={defaultPath} />;
  }

  if (resolution.kind === "unknown") {
    return <NotFoundPage />;
  }

  if (resolution.kind === "disabled") {
    return <Navigate replace to={defaultPath} />;
  }

  if (
    !isMockPageAccessibleForRole(
      activeUser.role,
      resolution.route.page,
      activeUser.permissions,
    )
  ) {
    // Card recipients can submit their own reason without mounting the workbench.
    const target = new URLSearchParams(location.search).get("arr05_target")?.trim();
    if (location.pathname === "/data-center/approval-workspace" && target) {
      return <Arr05FillModal key={target} target={target} open
        onClose={() => navigate(defaultPath, { replace: true })} />;
    }
    return <Navigate replace to={defaultPath} />;
  }

  return (
    <MainLayout
      currentUser={activeUser}
      onLogout={() => {
        void onLogout();
        navigate("/login", { replace: true });
      }}
      renderPage={(page) =>
        page.key === "dashboard_today_sales" ? (
          <DashboardHomePage page={page} user={activeUser} />
        ) : page.key === "products_product_management" ? (
          <ProductManagementPage page={page} preferenceScope={activeUser.username} />
        ) : page.key === "products_woocommerce_product_management" ? (
          <WooCommerceProductManagementPage permissions={activeUser.permissions} page={page} canManage={activeUser.permissions.includes("*")} />
        ) : page.key === "products_listing_management" ? (
          <ListingManagementPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "products_new_product_analysis" ? (
          <NewProductPages page={page} mode="performance" permissions={activeUser.permissions} />
        ) : page.key === "products_launch_tracking" ? (
          <NewProductPages page={page} mode="tracking" permissions={activeUser.permissions} />
        ) : page.key === "products_clearance_center" ? (
          <ClearanceCenterPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "sales_daily_sales" ? (
          <DailySalesPage key={activeUser.username} page={page} />
        ) : page.key === "sales_order_profit" ? (
          <OrderProfitPage page={page} />
        ) : page.key === "sales_performance_report" ? (
          <PerformanceReportPage
            page={page}
            permissions={activeUser.permissions}
            viewerKey={`${activeUser.id}:${activeUser.username}`}
          />
        ) : page.key === "sales_review_accelerator" ? (
          <ReviewAcceleratorPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "ai_center_assistant" ? (
          <AIAssistantPage page={page} preferenceScope={activeUser.username} userAvatar={activeUser.avatarSrc} userDisplayName={activeUser.displayName} />
        ) : page.key === "ai_center_keyword_launch" ? (
          <KeywordLaunchPage permissions={activeUser.permissions} page={page} />
        ) : page.key === "ads_keyword_library" ? (
          <KeywordLibraryPage permissions={activeUser.permissions} page={page} />
        ) : page.key === "ads_campaigns" ? (
          <AdsCampaignsPage page={page} />
        ) : page.key === "ads_sem_campaigns" ? (
          <SemCampaignsPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "ads_billing" ? (
          <AdsBillingPage page={page} />
        ) : page.key === "ads_sem_billing" ? (
          <SemBillingPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "aftersales_refund_management" ? (
          <RefundManagementPage page={page} />
        ) : page.key === "operations_log" ? (
          <OperationLogPage page={page} />
        ) : page.key === "operations_plan" ? (
          <OperationPlanPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "warehouse_wfs_fee_alert" ? (
          <WfsFeeAlertPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "pmc_purchase_board" ? (
          <PurchaseBoardPage page={page} preferenceScope={activeUser.username} />
        ) : ["pmc_domestic_batches", "pmc_packing_approval", "pmc_packing_warehouse", "pmc_packing_fee"].includes(page.key) ? (
          <DomesticWarehousePage page={page} preferenceScope={activeUser.username}
            view={page.key === "pmc_packing_approval" ? "approval" : page.key === "pmc_packing_warehouse" ? "packing" : page.key === "pmc_packing_fee" ? "fees" : "batches"} />
        ) : page.key === "pmc_wfs_pending_packing" ? (
          <PendingCreationPage page={page} scope={activeUser.username} permissions={activeUser.permissions} />
        ) : page.key === "pmc_wfs_shipment_board" ? (
          <ShipmentBoardPage page={page} scope={activeUser.username} permissions={activeUser.permissions} />
        ) : page.key === "pmc_wfs_store_settings" ? (
          <WfsStoreSettingsPage page={page} />
        ) : page.key === "data_center_approval_workspace" ? (
          <ApprovalWorkspacePage page={page} permissions={activeUser.permissions} />
        ) : page.key.startsWith("finance_") ? (
          <FinancePageSwitch page={page} permissions={activeUser.permissions} />
        ) : page.key === "data_center_data_import" ? (
          <DataImportPage page={page} />
        ) : page.key === "data_center_api_docs" ? (
          <ApiDocsPage page={page} />
        ) : page.key === "data_center_walmart_remote" ? (
          <WalmartRemotePage page={page} permissions={activeUser.permissions} />
        ) : page.key === "data_center_task_center" ? (
          <SyncTaskPage page={page} permissions={activeUser.permissions} />
        ) : page.key === "settings_user_management" ? (
          <UserManagementPage page={page} />
        ) : page.key === "settings_role_management" ? (
          <RoleManagementPage page={page} />
        ) : page.key === "settings_system_config" ? (
          <SystemConfigPage page={page} />
        ) : page.key === "settings_business_config" ? (
          <BusinessConfigPage page={page} />
        ) : page.key === "settings_fee_rules" ? (
          <FeeRulesPage page={page} />
        ) : (
          <ComingSoonPage page={page} />
        )
      }
    />
  );
}

function Arr05ActionRoute() {
  const location = useLocation();
  const target = new URLSearchParams(location.search).get("target") ?? "";
  return (
    <Navigate
      replace
      to={`/data-center/approval-workspace?arr05_target=${encodeURIComponent(target)}`}
    />
  );
}

function AppRoutes({ mockLoggedIn, currentUser, onLogin, onLogout }: AppRoutesProps) {
  return (
    <Routes>
      <Route
        path="/login"
        element={<LoginRoute mockLoggedIn={mockLoggedIn} onLogin={onLogin} />}
      />
      <Route
        path="/forgot-password"
        element={
          <AuthRoute mockLoggedIn={mockLoggedIn}>
            <ForgotPasswordPage />
          </AuthRoute>
        }
      />
      <Route
        path="/password/setup"
        element={
          <PublicAuthRoute>
            <PasswordSetupPage />
          </PublicAuthRoute>
        }
      />
      <Route
        path="/help/onboarding"
        element={<OnboardingGuidePage />}
      />
      <Route
        path="/alert-actions/arr05"
        element={<Arr05ActionRoute />}
      />
      <Route
        path="*"
        element={
          <BusinessRoute
            mockLoggedIn={mockLoggedIn}
            currentUser={currentUser}
            onLogout={onLogout}
          />
        }
      />
    </Routes>
  );
}

export default AppRoutes;
