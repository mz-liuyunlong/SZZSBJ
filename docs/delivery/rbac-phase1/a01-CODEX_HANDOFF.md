# A01 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-a01` · 本地开发，待验收

查询只要 view，导出 export，归档 archive，恢复 restore。账号范围和导出列限制不变，标签、生命周期、分析链接不得被归档规则覆盖

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `backend/app/core/permission_policy_v2.py`
- `backend/app/modules/data_pages/router.py`
- `frontend/src/pages/products/ListingManagementPage.tsx`
- `frontend/src/pages/products/components/ListingManagementTable.tsx`
- `frontend/src/router/routes.tsx`
- `backend/tests/core/test_rbac1_a01.py`
