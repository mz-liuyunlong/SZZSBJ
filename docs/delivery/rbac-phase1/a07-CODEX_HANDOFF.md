# A07 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-a07` · 本地开发，待验收

edit 修改名称说明，configure-permissions 修改授权，configure-data-scope 修改范围。分配角色仍用用户管理 assign-role。保留系统角色保护、可授予上限、版本冲突和审计

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/modules/iam/rbac_repository.py`
- `backend/app/modules/iam/rbac_router.py`
- `backend/app/modules/iam/rbac_schemas.py`
- `backend/app/modules/iam/rbac_service.py`
- `backend/app/modules/iam/router.py`
- `frontend/src/pages/settings/RoleManagementPage.tsx`
- `frontend/src/pages/settings/components/RoleCreateModal.tsx`
- `frontend/src/pages/settings/roleManagementApi.ts`
- `backend/tests/core/test_rbac1_a07.py`
