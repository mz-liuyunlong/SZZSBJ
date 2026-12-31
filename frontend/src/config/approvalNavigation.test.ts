import { expect, it } from "vitest";
import { navigation } from "./navigation";
import { isMockPageAccessibleForRole } from "@/shared/permissions/mockAccess";
import { buildRolePermissionCatalog } from "@/pages/settings/roleManagementApi";

const page = navigation.flatMap(group => group.children)
  .find(item => item.key === "data_center_approval_workspace")!;
const view = "page:data-center:approval-workspace:view";
const viewAll = "action:data-center:approval-workspace:view-all";

it("opens all four workbench tabs with the page grant alone", () => {
  expect(isMockPageAccessibleForRole("user", page, [view])).toBe(true);
  expect(isMockPageAccessibleForRole("user", page, [viewAll])).toBe(false);
  expect(page.help).toMatchObject({ enabled: true, helpUrl: "/help/approval-workspace.html", openInNewTab: true });
  expect(page.tabs?.map(tab => tab.key)).toEqual(["my_submissions", "pending", "approved", "rejected"]);
});

it("lists the optional view-all action separately in role management", () => {
  const catalog = buildRolePermissionCatalog({
    version: "2",
    modules: [{ module_key: "data_center", name: "数据中心", sort_order: 10, pages: [{
      page_key: page.key, name: page.title, permission_key: view, sort_order: 10, fields: [],
      actions: [{
        permission_key: viewAll, name: "查看全部审批单", description: "审批工作台：查看全部审批单",
        permission_type: "action", module_key: "data_center", page_key: page.key,
        action_key: "view_all", field_key: null, risk_level: "high", sort_order: 10,
      }],
    }] }],
  });
  expect(catalog.pagePermissionGroups[0].items).toEqual([view]);
  expect(catalog.actionPermissionGroups).toEqual([{ title: "数据中心 / 审批工作台", items: [viewAll] }]);
  expect(catalog.highRiskPermissions.has(viewAll)).toBe(true);
  expect(page.actions).toEqual([{
    key: "view_all", title: catalog.permissionLabels[viewAll], permissionKey: viewAll, highRisk: true,
  }]);
});
