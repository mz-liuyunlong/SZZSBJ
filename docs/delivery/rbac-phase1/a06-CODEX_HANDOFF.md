# A06 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-a06` · 本地开发，待验收

本页普通脱敏读取用 view，敏感审计、投递详情和真实测试保持受限。指标来源权限继续叠加，密钥不回显。只拥有费用规则权限不能访问业务配置

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/modules/business_connectors/router.py`
- `backend/app/modules/decodo/router.py`
- `backend/app/modules/notification_rules/router.py`
- `frontend/src/pages/settings/LiveBusinessConnectors.tsx`
- `backend/tests/core/test_rbac1_a06.py`
