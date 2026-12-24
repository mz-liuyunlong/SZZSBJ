# J01-G 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-j01-g` · 本地开发，待验收

按资金账户、页面和具体动作校验。服务端按事件区分通过与驳回。全部账户才允许发起审批同步和查询状态。入队后执行前核验原始手动发起人，重试追溯来源。详见 docs/api/finance-cashflow-import.md。

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/modules/finance_cashflow/approval_service.py`
- `backend/app/modules/finance_cashflow/approval_sync.py`
- `backend/app/modules/finance_cashflow/manual_lines.py`
- `backend/app/modules/finance_cashflow/router.py`
- `backend/app/modules/finance_cashflow/service.py`
- `backend/app/modules/iam/permission_catalog_v2.py`
- `backend/app/modules/integration_sync/handlers/feishu_finance_approval_sync.py`
- `backend/tests/modules/finance_cashflow/test_postgresql.py`
- `backend/tests/modules/finance_cashflow/test_router_permissions.py`
- `docs/api/finance-cashflow-import.md`
- `backend/alembic/versions/20261224_0141_j01g.py`
- `backend/app/modules/finance_cashflow/access.py`
- `backend/tests/core/test_rbac1_j01_g.py`
