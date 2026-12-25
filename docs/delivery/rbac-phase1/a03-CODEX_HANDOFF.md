# A03 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-a03` · 本地开发，待验收

复用 request、review、complete、manage-rules；新增 cancel、recalculate。撤销须为允许撤回的本人申请，重算不授予改规则。已确认 reconcile 会更新销量与完成状态，单列 reconcile，禁用查看放行

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/modules/clearance/router.py`
- `backend/app/modules/iam/permission_catalog_v2.py`
- `frontend/src/pages/products/ClearanceCenterPage.tsx`
- `frontend/src/pages/products/clearance/clearanceDialogs.tsx`
- `frontend/src/pages/products/clearance/clearanceUi.tsx`
- `backend/alembic/versions/20261224_0141_a03.py`
- `backend/tests/core/test_rbac1_a03.py`
