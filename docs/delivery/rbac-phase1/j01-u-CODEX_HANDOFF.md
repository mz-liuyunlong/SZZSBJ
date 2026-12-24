# J01-U 权限调整与操作说明

基线 `5218145c` · `codex/rbac1-j01-u` · 本地开发，待验收

在财务 → 资金流水 → 日记账查看可用动作。导入记录和上传独立授权。驳回须填原因。权限变化后重新选择流水，批量操作出现 403 后停止并核对已完成项。

## 核对与回退

用合成账号分别验证有权、只读、跨范围。遇到 403 时先核对页面、动作和数据范围，停止重复提交。业务停用时不能通过授权恢复业务开关。上线前复核既有授权，禁止自动补权。

按依赖逆序回退代码。涉及迁移时先核对角色授权和数据范围，保留审计及业务历史。迁移阻止回退时暂停，由管理员核对，禁止直接删除授权。

## 本片文件

- `frontend/src/pages/finance/FinanceCashFlowPage.tsx`
- `frontend/src/pages/finance/FinancePageSwitch.tsx`
- `frontend/src/pages/finance/cash-flow/ImportDrawer.tsx`
- `frontend/src/pages/finance/cash-flow/JournalBatch.tsx`
- `frontend/src/pages/finance/cash-flow/JournalBoard.tsx`
- `frontend/src/pages/finance/cash-flow/LineDrawer.tsx`
- `frontend/src/pages/finance/cash-flow/journalAccess.test.tsx`
- `frontend/src/pages/finance/cash-flow/journalApi.ts`
- `frontend/e2e/journal-permissions.spec.ts`
- `frontend/src/pages/finance/cash-flow/journalPermissions.ts`
