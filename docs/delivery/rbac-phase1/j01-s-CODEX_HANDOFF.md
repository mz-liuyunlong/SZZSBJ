# J01-S 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-j01-s` · 本地开发，待验收

在角色或用户数据范围中设置 cash_account。使用登记的资金账户编号，全部账户单独填 *。个人拒绝优先，继承与指定不能同时选。旧客户端省略该类型时保留原设置。

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/modules/iam/rbac_repository.py`
- `backend/app/modules/iam/rbac_schemas.py`
- `backend/app/modules/iam/rbac_service.py`
- `frontend/src/pages/settings/roleManagementApi.ts`
- `frontend/src/pages/settings/roleManagementTypes.ts`
- `frontend/src/pages/settings/userManagementApi.ts`
- `backend/alembic/versions/20261224_0144_cash_account_scope.py`
- `backend/tests/core/test_rbac1_j01_s.py`
