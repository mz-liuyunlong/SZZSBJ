/**
 * Provides the shared application frame; routing, permissions, and page state live elsewhere.
 */
import { ClockCircleOutlined, MenuFoldOutlined, MenuUnfoldOutlined, QuestionCircleOutlined } from "@ant-design/icons";
import { Breadcrumb, Button, Layout, Menu, message, Tabs, Typography } from "antd";
import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { PageHeaderOutletProvider } from "@/components/page/PageShell";
import { navigation, type NavigationPage } from "@/config/navigation";
import {
  DEFAULT_BUSINESS_ROUTE,
  findRouteByKey,
  resolveRoute,
} from "@/router/routeResolver";
import { secondaryMenuItems } from "./components/secondaryMenuItems";
import TopbarActions from "@/layouts/components/TopbarActions";
import { DEFAULT_MOCK_AUTH_USER, type MockAuthUser } from "@/mocks/auth";
import {
  isMockPageAccessibleForRole,
  isMockPageVisibleForRole,
} from "@/shared/permissions/mockAccess";
import useTabWorkspace from "@/layouts/useTabWorkspace";
import { preloadNavigationGroupData, preloadPageData, preloadPrimaryPageData } from "@/shared/preload/pagePreload";
import "@/layouts/MainLayout.css";

function requireNavigationItem<T>(value: T | undefined, message: string): T {
  if (value === undefined) {
    throw new Error(message);
  }
  return value;
}

const defaultGroup = DEFAULT_BUSINESS_ROUTE.group;
const defaultPage = DEFAULT_BUSINESS_ROUTE.page;
const SECONDARY_MENU_HOVER_OPEN_DELAY_MS = 500;
const aiAssistantPage = requireNavigationItem(
  findRouteByKey("ai_center_assistant"),
  "MainLayout AI assistant navigation page is missing",
).page;
const personalCenterPage = requireNavigationItem(
  findRouteByKey("settings_personal_center"),
  "MainLayout personal center navigation page is missing",
).page;
const ONBOARDING_GUIDE_PATH = "/help/onboarding";
const documentationPage = requireNavigationItem(
  findRouteByKey("data_center_documentation"),
  "MainLayout documentation navigation page is missing",
).page;

interface MainLayoutProps {
  children?: ReactNode;
  onLogout?: () => void;
  renderPage?: (page: NavigationPage) => ReactNode;
  currentUser?: MockAuthUser & { permissions?: readonly string[] };
}


interface CachedPagePanelProps {
  path: string;
  page: NavigationPage;
  isActive: boolean;
  renderPage: (page: NavigationPage) => ReactNode;
}

interface CachedPageContentProps {
  path: string;
  page: NavigationPage;
  renderPage: (page: NavigationPage) => ReactNode;
}

const CachedPageContent = memo(function CachedPageContent({
  page,
  renderPage,
}: CachedPageContentProps) {
  return <>{renderPage(page)}</>;
}, (previous, next) => (
  previous.path === next.path
  && previous.page.key === next.page.key
));

CachedPageContent.displayName = "CachedPageContent";

const CachedPagePanel = memo(function CachedPagePanel({
  path,
  page,
  isActive,
  renderPage,
}: CachedPagePanelProps) {
  return (
    <div
      className={`main-layout__page-panel${
        isActive ? " main-layout__page-panel--active" : ""
      }`}
      hidden={!isActive}
      aria-hidden={!isActive}
    >
      <CachedPageContent path={path} page={page} renderPage={renderPage} />
    </div>
  );
}, (previous, next) => (
  previous.path === next.path
  && previous.page.key === next.page.key
  && previous.isActive === next.isActive
));

CachedPagePanel.displayName = "CachedPagePanel";

function MainLayout({
  children,
  onLogout = () => undefined,
  renderPage,
  currentUser = DEFAULT_MOCK_AUTH_USER,
}: MainLayoutProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const [messageApi, messageContextHolder] = message.useMessage();
  const [collapsed, setCollapsed] = useState(false);
  const [secondaryOpen, setSecondaryOpen] = useState(false);
  const [flyoutGroupKey, setFlyoutGroupKey] = useState(defaultGroup.key);
  const secondaryHoverTimerRef = useRef<ReturnType<typeof window.setTimeout> | null>(null);
  const [pageHeaderOutlet, setPageHeaderOutlet] = useState<HTMLDivElement | null>(null);
  const routeResolution = resolveRoute(location.pathname);
  const requestedActivePath =
    routeResolution.kind === "allowed"
      ? routeResolution.route.page.path
      : DEFAULT_BUSINESS_ROUTE.page.path;
  const {
    openPaths,
    activePath,
    rejectedPath,
    openPath,
    closePath,
  } = useTabWorkspace(requestedActivePath);
  const activeRouteResolution = resolveRoute(activePath);
  const activePageSelection =
    activeRouteResolution.kind === "allowed"
      ? activeRouteResolution.route
      : DEFAULT_BUSINESS_ROUTE;
  const activePageGroup = activePageSelection.group;
  const activePage = activePageSelection.page;
  const visibleNavigation = useMemo(() => (
    navigation
      .map((group) => ({
        ...group,
        children: group.children.filter((page) => isMockPageVisibleForRole(currentUser.role, page, currentUser.permissions)),
      }))
      .filter((group) => group.children.length > 0)
  ), [currentUser.permissions, currentUser.role]);

  useEffect(() => {
    preloadPrimaryPageData();
  }, []);

  useEffect(() => () => {
    if (secondaryHoverTimerRef.current !== null) {
      window.clearTimeout(secondaryHoverTimerRef.current);
      secondaryHoverTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!rejectedPath) return;
    void messageApi.warning("最多打开 12 个标签页，请先关闭一个标签页。");
    navigate(activePath, { replace: true });
  }, [activePath, messageApi, navigate, rejectedPath]);
  const activeGroup = secondaryOpen
    ? visibleNavigation.find((group) => group.key === flyoutGroupKey) ?? activePageGroup
    : activePageGroup;
  const secondaryPages = activeGroup.children.filter((page) => isMockPageVisibleForRole(currentUser.role, page, currentUser.permissions));
  const openRoutes = openPaths.flatMap((path) => {
    const resolution = resolveRoute(path);
    return resolution.kind === "allowed" &&
      isMockPageAccessibleForRole(
        currentUser.role,
        resolution.route.page,
        currentUser.permissions,
      )
      ? [
          {
            path,
            ...resolution.route,
          },
        ]
      : [];
  });
  const tabItems = openRoutes.map(({ path, group, page }) => ({
    key: path,
    label: page.title,
    icon: group.icon,
    closable: path !== defaultPage.path,
  }));





  const clearPendingSecondaryHover = () => {
    if (secondaryHoverTimerRef.current !== null) {
      window.clearTimeout(secondaryHoverTimerRef.current);
      secondaryHoverTimerRef.current = null;
    }
  };

  const selectGroup = (key: string) => {
    const group = visibleNavigation.find((item) => item.key === key);
    if (!group) return;

    clearPendingSecondaryHover();
    setFlyoutGroupKey(key);
    setSecondaryOpen(true);
    preloadNavigationGroupData(key);
  };

  const scheduleSecondaryGroupHover = (key: string) => {
    clearPendingSecondaryHover();
    preloadNavigationGroupData(key);

    if (!secondaryOpen || flyoutGroupKey === key) return;

    secondaryHoverTimerRef.current = window.setTimeout(() => {
      secondaryHoverTimerRef.current = null;
      selectGroup(key);
    }, SECONDARY_MENU_HOVER_OPEN_DELAY_MS);
  };

  const closeSecondaryMenu = () => {
    clearPendingSecondaryHover();
    setSecondaryOpen(false);
  };

  const dismissSecondaryMenu = () => {
    closeSecondaryMenu();
  };

  const openOnboardingGuide = () => {
    if (activePage.help.enabled && activePage.help.openInNewTab &&
        activePage.help.helpUrl.startsWith("/help/") && activePage.help.helpUrl.endsWith(".html")) {
      window.open(activePage.help.helpUrl, "_blank", "noopener,noreferrer");
      return;
    }
    const returnTo = encodeURIComponent(activePage.path);
    navigate(`${ONBOARDING_GUIDE_PATH}?returnTo=${returnTo}`);
    closeSecondaryMenu();
  };

  const openPageByKey = (pageKey: string) => {
    const selection = findRouteByKey(pageKey);
    if (!selection) return;
    if (!isMockPageAccessibleForRole(currentUser.role, selection.page, currentUser.permissions)) {
      void messageApi.warning("当前账号无权访问该页面。");
      closeSecondaryMenu();
      return;
    }
    preloadPageData(selection.page.path);
    const openResult = openPath(selection.page.path);
    if (openResult === "invalid") return;
    if (openResult === "limit") {
      void messageApi.warning("最多打开 12 个标签页，请先关闭一个标签页。");
      closeSecondaryMenu();
      return;
    }

    navigate(selection.page.path);
    closeSecondaryMenu();
  };

  const activateTab = (path: string) => {
    const resolution = resolveRoute(path);
    if (resolution.kind !== "allowed") return;
    preloadPageData(path);
    navigate(path);
    closeSecondaryMenu();
  };

  const selectPage = (pageKey: string) => {
    const page = activeGroup.children.find((item) => item.key === pageKey);
    if (!page) return;

    openPageByKey(page.key);
  };

  const closeTab = (path: string) => {
    const nextPath = closePath(path);
    if (nextPath !== activePage.path) navigate(nextPath);
  };

  const resetToDefaultPage = () => {
    openPath(defaultPage.path);
    navigate(defaultPage.path);
    closeSecondaryMenu();
  };

  const toggleSidebar = () => {
    setCollapsed((value) => !value);
    dismissSecondaryMenu();
  };

  return (
    <PageHeaderOutletProvider
      activePageKey={activePage.key}
      target={pageHeaderOutlet}
    >
      <Layout
        className={`main-layout${collapsed ? " main-layout--collapsed" : ""}`}
      >
      {messageContextHolder}
      <Layout.Header className="main-layout__header" aria-label="顶部栏">
        <button
          type="button"
          className="main-layout__brand"
          style={{ width: collapsed ? 64 : 168 }}
          aria-label={`回到${defaultPage.title}首页`}
          onClick={resetToDefaultPage}
        >
          <img
            className="main-layout__brand-logo"
            src="/favicon.ico"
            alt="掌上便捷标识"
            width={40}
            height={40}
          />
          {!collapsed && (
            <Typography.Text strong className="main-layout__brand-text">
              掌上便捷
            </Typography.Text>
          )}
        </button>
        <div className="main-layout__header-main">
          <Breadcrumb
            className="main-layout__breadcrumb"
            aria-label="面包屑"
            separator=">"
            items={[
              {
                title: (
                  <span className="main-layout__breadcrumb-group">
                    {activePageGroup.icon}
                    <span>{activePageGroup.title}</span>
                  </span>
                ),
              },
              ...(activePage.sidebarSection ? [{ title: activePageGroup.sidebarSections?.find((s) => s.key === activePage.sidebarSection)?.title }] : []),
              ...(activePage.key === "dashboard_today_sales"
                ? []
                : [{ title: activePage.title }]),
            ]}
          />
          <div className="main-layout__topbar-fixed-actions" aria-label="固定页面信息">
            <span className="main-layout__sync-time" aria-label="同步时间">
              <ClockCircleOutlined aria-hidden="true" />
              同步时间：待接入
            </span>
            <Button
              className="main-layout__topbar-help"
              type="link"
              icon={<QuestionCircleOutlined aria-hidden="true" />}
              onClick={openOnboardingGuide}
            >
              帮助
            </Button>
          </div>
          <div
            ref={setPageHeaderOutlet}
            className="main-layout__page-actions"
            role="group"
            aria-label="页面级操作"
          />
          <TopbarActions
            currentUser={currentUser}
            canOpenPage={(page) => isMockPageAccessibleForRole(currentUser.role, page, currentUser.permissions)}
            aiAssistantPage={aiAssistantPage}
            personalCenterPage={personalCenterPage}
            documentationPage={documentationPage}
            onOpenPage={openPageByKey}
            onRequestOverlayClose={dismissSecondaryMenu}
            onLogout={() => {
              onLogout();
            }}
          />
        </div>
      </Layout.Header>

      <Layout className="main-layout__body" hasSider>
        <Layout.Sider
          className="main-layout__primary"
          width={168}
          collapsedWidth={64}
          collapsed={collapsed}
          collapsible
          trigger={null}
          theme="light"
          aria-label="一级导航栏"
        >
          <Menu
            className="main-layout__primary-menu"
            aria-label="一级导航"
            mode="inline"
            inlineCollapsed={collapsed}
            selectedKeys={[activeGroup.key]}
            onClick={({ key }) => {
              // DASHBOARD_DIRECT_NAV_V1
              if (key === "dashboard") {
                const dashboardGroup = visibleNavigation.find(
                  (group) => group.key === "dashboard",
                );
                const target = dashboardGroup?.children.find(
                  (page) => page.key === "dashboard_today_sales",
                ) ?? dashboardGroup?.children[0];

                if (target) openPageByKey(target.key);
                return;
              }
              selectGroup(key);
            }}
            items={visibleNavigation.map((group) => ({
              key: group.key,
              icon: group.icon,
              label: (
                <span className="main-layout__primary-label">{group.title}</span>
              ),
              title: group.title,
              onMouseEnter: group.key === "dashboard"
                ? closeSecondaryMenu
                : () => scheduleSecondaryGroupHover(group.key),
              onMouseLeave: clearPendingSecondaryHover,
            }))}
          />
          <div className="main-layout__sidebar-footer">
            <Button
              className="main-layout__collapse-button"
              type="text"
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              aria-label={collapsed ? "展开侧边栏" : "折叠侧边栏"}
              onClick={toggleSidebar}
            >
              {!collapsed && "收起侧栏"}
            </Button>
          </div>
        </Layout.Sider>

        <Layout.Sider
          className={`main-layout__secondary${
            secondaryOpen ? " main-layout__secondary--open" : ""
          }`}
          width={240}
          theme="light"
          aria-label="二级菜单浮层"
          aria-hidden={!secondaryOpen}
          inert={!secondaryOpen}
          style={{ position: "fixed", left: collapsed ? 64 : 168 }}
        >
          <div className="main-layout__secondary-title">
            <span className="main-layout__secondary-title-icon" aria-hidden="true">
              {activeGroup.icon}
            </span>
            <Typography.Text strong>{activeGroup.title}</Typography.Text>
          </div>
          <Menu
            key={activeGroup.key}
            className="main-layout__secondary-menu"
            aria-label={`${activeGroup.title}二级导航`}
            mode="inline"
            selectedKeys={[activePage.key]}
            onClick={({ key }) => selectPage(key)}
            items={secondaryMenuItems(activeGroup, secondaryPages)}
          />
        </Layout.Sider>

        <button
          type="button"
          className={`main-layout__backdrop${
            secondaryOpen ? " main-layout__backdrop--open" : ""
          }`}
          style={{ left: (collapsed ? 64 : 168) + 240 }}
          aria-label="关闭二级菜单"
          aria-hidden={!secondaryOpen}
          disabled={!secondaryOpen}
          tabIndex={secondaryOpen ? 0 : -1}
          onClick={dismissSecondaryMenu}
        />

        <Layout className="main-layout__workspace">
          <section className="main-layout__tabbar" aria-label="页面标签栏">
            <Tabs
              type="editable-card"
              size="small"
              hideAdd
              activeKey={activePage.path}
              items={tabItems}
              locale={{ removeAriaLabel: "关闭标签页" }}
              onChange={activateTab}
              onEdit={(targetKey, action) => {
                if (action === "remove" && typeof targetKey === "string") {
                  closeTab(targetKey);
                }
              }}
            />
          </section>
          <Layout.Content className="main-layout__content" aria-label="内容区">
            {renderPage ? (
              <div className="main-layout__page-panels">
                {openRoutes.map(({ path, page }) => (
                  <CachedPagePanel
                    key={path}
                    path={path}
                    page={page}
                    isActive={path === activePage.path}
                    renderPage={renderPage}
                  />
                ))}
              </div>
            ) : children ? (
              children
            ) : (
              <>
                <Typography.Title
                  level={4}
                  className="main-layout__page-title"
                  aria-label="当前页面"
                >
                  {activePage.title}
                </Typography.Title>
                <Typography.Text type="secondary">
                  {activePage.title}内容区
                </Typography.Text>
              </>
            )}
          </Layout.Content>
        </Layout>
        </Layout>
      </Layout>
    </PageHeaderOutletProvider>
  );
}

export default MainLayout;
