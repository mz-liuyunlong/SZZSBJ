/** Edits explicit role data ranges without relying on preview-only configuration. */
import { DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import { Alert, Button, Empty, Input, Select, Spin, Tag, Typography } from "antd";
import { scopeTypeOptions, type RoleDataScopeEntry } from "@/pages/settings/roleManagementTypes";

interface RoleDataScopeEditorProps {
  items: RoleDataScopeEntry[];
  loading: boolean;
  canEditFinanceStores?: boolean;
  disabled: boolean;
  subjectLabel?: string;
  onChange: (items: RoleDataScopeEntry[]) => void;
}

function RoleDataScopeEditor({
  items,
  loading,
  disabled,
  subjectLabel = "角色",
  canEditFinanceStores = false,
  onChange,
}: RoleDataScopeEditorProps) {
  const updateItem = (index: number, next: Partial<RoleDataScopeEntry>) => {
    onChange(items.map((item, itemIndex) => (
      itemIndex === index ? { ...item, ...next } : item
    )));
  };

  const removeItem = (index: number) => {
    onChange(items.filter((_, itemIndex) => itemIndex !== index));
  };

  const addItem = () => {
    onChange([...items, { scopeType: "source_account", scopeValue: "" }]);
  };

  return (
    <div className="role-management__permission-scroll role-management__data-scope">
      <Alert
        type="info"
        showIcon
        message="数据权限与页面、功能权限相互独立"
        description="同类型多值按并集处理。值为 * 表示该类型全部范围。当前业务接口严格执行数据源账号范围，部分接口还校验店铺。负责人、SKU、产品范围当前仅登记。"
      />
      <Spin spinning={loading}>
        <div className="role-management__data-scope-toolbar">
          <div>
            <Typography.Text strong>{subjectLabel}数据范围</Typography.Text>
            <Typography.Text type="secondary">
              未配置有效数据源账号范围时，受保护业务接口将拒绝访问。
            </Typography.Text>
          </div>
          <Button
            type="dashed"
            icon={<PlusOutlined />}
            disabled={disabled}
            onClick={addItem}
          >
            增加范围
          </Button>
        </div>
        {items.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={`当前${subjectLabel}没有单独配置的数据范围`}
          />
        ) : (
          <div className="role-management__data-scope-list">
            {!canEditFinanceStores && items.filter((item) => item.scopeType === "finance_store").map((item) => (
              <Tag key={item.scopeValue}>财务店铺（WFS / ADS，只读） {item.scopeValue}</Tag>
            ))}
            {items.map((item, index) => !canEditFinanceStores && item.scopeType === "finance_store" ? null : (
              <div
                className="role-management__data-scope-row"
                key={`${item.scopeType}-${index}`}
              >
                <Select
                  aria-label={`第${index + 1}条数据范围类型`}
                  value={item.scopeType}
                  options={canEditFinanceStores ? [...scopeTypeOptions, {value:"finance_store" as const, label:"财务店铺（WFS / ADS）"}] : scopeTypeOptions}
                  disabled={disabled}
                  onChange={(scopeType) => updateItem(index, { scopeType })}
                />
                <Input
                  aria-label={`第${index + 1}条数据范围值`}
                  value={item.scopeValue}
                  disabled={disabled}
                  placeholder={item.scopeType === "finance_store" ? "沃尔玛店铺编号，不可用 *" : "输入真实范围值；* 表示全部"}
                  onChange={(event) => updateItem(index, {
                    scopeValue: event.target.value,
                  })}
                />
                {item.scopeValue.trim() === "*" && <Tag color="gold">全部范围</Tag>}
                <Button
                  type="text"
                  danger
                  aria-label={`删除第${index + 1}条数据范围`}
                  icon={<DeleteOutlined />}
                  disabled={disabled}
                  onClick={() => removeItem(index)}
                />
              </div>
            ))}
          </div>
        )}
      </Spin>
    </div>
  );
}

export default RoleDataScopeEditor;
