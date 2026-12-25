/** Safely edits user-level overrides while showing inherited and effective scope sources. */
import { Alert, Modal, Select, Space, Tag, Typography } from "antd";
import RoleDataScopeEditor from "@/pages/settings/components/RoleDataScopeEditor";
import {
  scopeTypeOptions,
  type RoleDataScopeEntry,
  type RoleDataScopeType,
} from "@/pages/settings/roleManagementTypes";
import type { UserDataScopeState } from "@/pages/settings/userManagementApi";
import type { UserManagementRow } from "@/pages/settings/userManagementTypes";

export interface EffectiveUserDataScopeEntry extends RoleDataScopeEntry {
  source: "user" | "role";
}

interface UserDataScopeModalProps {
  user?: UserManagementRow;
  items: RoleDataScopeEntry[];
  snapshot?: UserDataScopeState;
  inheritTypes: RoleDataScopeType[];
  denyTypes: RoleDataScopeType[];
  loading: boolean;
  saving: boolean;
  onChange: (items: RoleDataScopeEntry[]) => void;
  onInheritChange: (types: RoleDataScopeType[]) => void;
  onDenyChange: (types: RoleDataScopeType[]) => void;
  onCancel: () => void;
  onSubmit: () => void;
}

function UserDataScopeModal({
  user,
  items,
  snapshot,
  inheritTypes,
  denyTypes,
  loading,
  saving,
  onChange,
  onInheritChange,
  onDenyChange,
  onCancel,
  onSubmit,
}: UserDataScopeModalProps) {
  const currentTypes = new Set(items.filter((item) => item.scopeValue.trim()).map((item) => item.scopeType));
  const effectiveItems = snapshot?.effectiveItems ?? [];
  const pendingDenied = new Set([
    ...(snapshot?.items ?? []).map((item) => item.scopeType),
    ...(snapshot?.denyScopeTypes ?? []),
    ...denyTypes,
  ].filter((type) => !currentTypes.has(type) && !inheritTypes.includes(type)));
  const inheritedItems = (snapshot?.roleItems ?? []).filter((item) => inheritTypes.includes(item.scopeType));
  const label = (type: RoleDataScopeType) => type === "finance_store" ? "财务店铺（WFS / ADS）" : scopeTypeOptions.find((option) => option.value === type)?.label ?? type;
  return (
    <Modal
      title={user ? `用户数据范围：${user.username}` : "用户数据范围"}
      open={Boolean(user)}
      width={760}
      okText="保存用户范围"
      cancelText="取消"
      confirmLoading={saving}
      okButtonProps={{ disabled: loading || !snapshot }}
      onCancel={onCancel}
      onOk={onSubmit}
      destroyOnHidden
    >
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        <Alert
          type="warning"
          showIcon
          message="用户级同类型范围会覆盖角色范围"
          description="删除某类型最后一条用户授权后，保存为拒绝访问。恢复角色范围需明确选择继承角色。仅超级管理员可授予通配符。"
        />
        <div>
          <Typography.Text strong>拒绝访问的类型</Typography.Text>
          <Select
            aria-label="新增拒绝访问"
            mode="multiple"
            placeholder="选择要拒绝访问的类型"
            options={scopeTypeOptions}
            value={denyTypes}
            onChange={onDenyChange}
            disabled={loading || saving}
            style={{ width: "100%" }}
          />
          {[...pendingDenied].map((type) => <Tag key={type} color="red">{label(type)}：保存后拒绝</Tag>)}
        </div>
        <div>
          <Typography.Text strong>明确继承角色</Typography.Text>
          <Select
            aria-label="明确继承角色"
            mode="multiple"
            placeholder="选择要恢复角色范围的类型"
            options={scopeTypeOptions}
            value={inheritTypes}
            onChange={onInheritChange}
            disabled={loading || saving}
            style={{ width: "100%" }}
          />
          {inheritedItems.map((item) => (
            <Tag key={`${item.scopeType}-${item.scopeValue}`}>继承后：{label(item.scopeType)}={item.scopeValue}</Tag>
          ))}
        </div>
        <RoleDataScopeEditor
          items={items}
          loading={loading}
          disabled={saving}
          subjectLabel="用户"
          onChange={onChange}
        />
        <div>
          <Typography.Text strong>当前有效范围来源</Typography.Text>
          <div>
            {effectiveItems.length === 0 ? (
              <Typography.Text type="danger">无有效范围（业务数据接口将拒绝）</Typography.Text>
            ) : effectiveItems.map((item) => (
              <Tag
                key={`${item.source}-${item.scopeType}-${item.scopeValue}`}
                color={item.source === "user" ? "blue" : "default"}
              >
                {item.source === "user" ? "用户" : "角色"}：{item.scopeType}={item.scopeValue}
              </Tag>
            ))}
          </div>
        </div>
      </Space>
    </Modal>
  );
}

export default UserDataScopeModal;
