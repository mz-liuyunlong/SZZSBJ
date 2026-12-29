import { describe, expect, it } from "vitest";
import { navigation, navigationRedirects } from "./navigation";
import { resolveRoute } from "@/router/routeResolver";
import { restoreTabWorkspace, TAB_WORKSPACE_VERSION } from "@/layouts/useTabWorkspace";
import { getPagePermissionKey, isMockPageAccessibleForRole, isMockPageVisibleForRole } from "@/shared/permissions/mockAccess";

const pmc = navigation.find((g) => g.key === "pmc")!;
const grants = ["page:pmc:domestic-warehouse-board:view"];
describe("PMC navigation contract", () => {
  it("preserves existing domestic grants while splitting page routes", () => {
    const pages = pmc.children.filter((p) => p.sidebarSection === "pmc-domestic" && p.status !== "disabled");
    expect(pages.map((p) => p.title)).toEqual(["批次看板", "打包单审批", "仓库打包", "打包费"]);
    const fee = pages.find((p) => p.key === "pmc_packing_fee")!;
    expect(getPagePermissionKey(fee)).toBe("action:pmc:domestic-warehouse-board:packing-fee-view");
    expect(isMockPageAccessibleForRole("user", fee, grants)).toBe(false);
    for (const page of pages.filter((p) => p !== fee)) {
      expect(getPagePermissionKey(page)).toBe(grants[0]);
      expect(isMockPageAccessibleForRole("user", page, grants)).toBe(true);
      expect(isMockPageAccessibleForRole("user", page, [])).toBe(false);
    }
  });
  it("puts WFS 店铺设置 under PMC 设置 with its own view permission", () => {
    const settings = pmc.children.filter((p) => p.sidebarSection === "pmc-settings");
    expect(settings.map((p) => p.title)).toEqual(["WFS 店铺设置"]);
    const page = settings[0];
    expect(getPagePermissionKey(page)).toBe("page:pmc:wfs-store-settings:view");
    expect(isMockPageAccessibleForRole("user", page, ["page:pmc:wfs-store-settings:view"])).toBe(true);
    expect(isMockPageAccessibleForRole("user", page, grants)).toBe(false);
    expect(resolveRoute("/pmc/settings/wfs/stores")).toMatchObject({ kind: "allowed", route: { page: { key: "pmc_wfs_store_settings" } } });
  });
  it("puts 待创建货件 under WFS with its own view permission and no planned leaves remain", () => {
    const wfs = pmc.children.filter((p) => p.sidebarSection === "pmc-wfs");
    expect(wfs.map((p) => p.title)).toEqual(["待创建货件", "已创建货件", "WFS 货件看板"]);
    const page = wfs[0];
    expect(page.status).toBe("testing");
    expect(getPagePermissionKey(page)).toBe("page:pmc:wfs-pending-packing:view");
    expect(isMockPageAccessibleForRole("user", page, ["page:pmc:wfs-pending-packing:view"])).toBe(true);
    expect(isMockPageAccessibleForRole("user", page, grants)).toBe(false);
    expect(isMockPageVisibleForRole("user", page, [])).toBe(false);
    expect(resolveRoute("/pmc/wfs/pending-packing")).toMatchObject({ kind: "allowed", route: { page: { key: "pmc_wfs_pending_packing" } } });
    expect(pmc.children.filter((p) => p.status === "disabled")).toHaveLength(0);
    expect(getPagePermissionKey(wfs[1])).toBe(getPagePermissionKey(page));
    expect(resolveRoute("/pmc/wfs/created-shipments")).toMatchObject({ kind: "allowed", route: { page: { key: "pmc_wfs_created_shipments" } } });
    const board = wfs[2];
    expect(getPagePermissionKey(board)).toBe("page:pmc:wfs-shipment-board:view");
    expect(isMockPageAccessibleForRole("user", board, ["page:pmc:wfs-shipment-board:view"])).toBe(true);
    expect(isMockPageAccessibleForRole("user", board, ["page:pmc:wfs-pending-packing:view"])).toBe(false);
    expect(isMockPageVisibleForRole("user", board, [])).toBe(false);
    expect(resolveRoute("/pmc/wfs/shipments")).toMatchObject({ kind: "allowed", route: { page: { key: "pmc_wfs_shipment_board" } } });
  });
  it("does not restore removed container tabs or register navigable groups", () => {
    expect(navigationRedirects["/pmc/domestic-warehouse-board"]).toBe("/pmc/domestic/batches");
    expect(resolveRoute("/pmc/domestic-warehouse-board").kind).toBe("unknown");
    expect(resolveRoute("/pmc/wfs").kind).toBe("unknown");
    const restored = restoreTabWorkspace(JSON.stringify({ version: TAB_WORKSPACE_VERSION,
      openPaths: ["/pmc/domestic-warehouse-board", "/pmc/wfs", "/pmc/domestic/packing-approval"],
      activePath: "/pmc/domestic/packing-approval" }));
    expect(restored.openPaths).not.toContain("/pmc/domestic-warehouse-board");
    expect(restored.openPaths).not.toContain("/pmc/wfs");
    expect(restored.activePath).toBe("/pmc/domestic/packing-approval");
  });
});
