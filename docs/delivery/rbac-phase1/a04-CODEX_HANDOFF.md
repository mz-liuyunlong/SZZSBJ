# A04 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-a04` · 本地开发，待验收

view、新增 create、recover。专用清理无人工入口时仅保留内部身份。保留店铺、任务归属、状态、执行通道校验。不得因为任务中心授权自动获得采集权

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/modules/iam/permission_catalog_v2.py`
- `backend/app/modules/walmart_remote/router.py`
- `frontend/src/pages/data-center/WalmartRemotePage.tsx`
- `frontend/src/router/routes.tsx`
- `backend/alembic/versions/20261224_0142_a04.py`
- `backend/tests/core/test_rbac1_a04.py`
