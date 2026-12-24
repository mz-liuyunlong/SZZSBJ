export type PermissionTabKey = "pages" | "actions" | "fields" | "dataScopes" | "audit";

export type RoleDataScopeType = "source_account" | "store" | "owner" | "sku" | "product" | "cash_account" | "finance_store";

export const scopeTypeOptions: { value: RoleDataScopeType; label: string }[] = [
  { value: "cash_account", label: "资金账户（账户编号）" },
  { value: "source_account", label: "数据源账号" },
  { value: "store", label: "店铺" },
  { value: "owner", label: "负责人" },
  { value: "sku", label: "SKU" },
  { value: "product", label: "产品" },
];

export interface RoleDataScopeEntry {
  scopeType: RoleDataScopeType;
  scopeValue: string;
}

export interface RoleAuditEvent {
  id: string;
  actorUserId?: number;
  eventType: string;
  targetType: string;
  targetKey: string;
  requestId?: string;
  requestIp?: string;
  userAgent?: string;
  createdAt: string;
}

export interface RoleManagementRow {
  id: string;
  roleKey: string;
  name: string;
  description: string;
  preset: boolean;
  userCount: number;
  permissionKeys: string[];
  version: number;
}

export interface PermissionGroup {
  title: string;
  items: string[];
}

export interface RolePermissionState {
  pagePermissions: Record<string, boolean>;
  actionPermissions: Record<string, boolean>;
  fieldPermissions: Record<string, boolean>;
}

export interface RoleFormValues {
  name: string;
  description?: string;
}

export const permissionTabs: { key: PermissionTabKey; label: string }[] = [
  { key: "pages", label: "页面权限" },
  { key: "actions", label: "功能权限" },
  { key: "fields", label: "字段权限" },
  { key: "dataScopes", label: "数据权限" },
  { key: "audit", label: "变更记录" },
];
