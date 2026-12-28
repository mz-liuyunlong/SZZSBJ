# 逐单拆箱与装箱修正

分支 codex/wfs-boxes-1226，基线 b80e73f4。仅本地联调，无真实平台写入。

在装箱数据点修改，保存会同步修正原仓库单，已占用不可改。原箱可改尺寸和毛重，换箱尺寸来自耗材。拆箱填写 1 至可用箱数减 1 的整数。按箱行和箱号顺序跳过已占用箱，可恢复全部。汇总按原精度计算，展示两位小数。核对分箱不占箱，确认创建才占箱。

GET /rows 增加 pending.available_by_line，键是箱行 ID，值为扣除占用后的可发箱数。POST /allocation-preview 和 /creation-operations 的 selected_boxes 在主单与 additional_selections 中全填或全省略。逐单为 1 至 9999 的整数，合计等于 shipping_boxes 和各票之和。旧请求保留原摘要。非法分配返回 422，过量、版本或预览失效返回 409。沿用页面、preview 或 create、批量 batch 及账号和店铺范围。修改调用 POST /api/pmc/domestic/packing-warehouse/orders/{id}/rebox，要求 action:pmc:domestic-warehouse-board:packing-rebox、订单及箱组版本，沿用仓库审计与锁。

## 回滚

先撤回前端再撤回后端。已保存的仓库修正通过仓库改装箱重新修正，保留版本和审计。

## 验证

使用隔离 PostgreSQL、pytest、Vitest、模拟 Playwright、TypeScript、ESLint 和 Ruff。未上线，未进行真实店铺验收。

## 交接

执行角色为后端工程师。工作区 C:\Users\herring\.codex\worktrees\wfs-boxes-1226\SZZSBJ。分支保留，未提交、未推送或发起 PR。临时 PostgreSQL 已停止。未部署、未回填生产。下一步为独立评审与分支集成。

临时副本联调记录包括 95 项创建与分箱后端测试、233 项前端测试和 7 项 Playwright 检查。看板隔离库另测 16 项。仓库回写和地址并发另有专项验证。Windows 测试环境对 POSIX 文件锁使用不可调用的导入占位，不验证实际文件锁。

## 文件清单

- `PRPs/pmc-wfs-pending-ui-initial.md`
- `PRPs/pmc-wfs-selected-boxes.md`
- `backend/tests/modules/pmc_wfs/test_box_selection.py`
- `docs/data-sources/decisions/pmc-wfs-selected-boxes-decision.md`
- `docs/handoffs/pmc-wfs-selected-boxes/CODEX_HANDOFF.md`
- `frontend/src/pages/pmc/wfs/BoxDialog.tsx`
- `frontend/src/pages/pmc/wfs/SelectedProducts.tsx`
- `backend/app/modules/pmc_wfs/allocation.py`
- `backend/app/modules/pmc_wfs/creation_schemas.py`
- `backend/app/modules/pmc_wfs/creation_service.py`
- `backend/app/modules/pmc_wfs/pending.py`
- `docs/api/pmc-wfs-pending-creation-api.md`
- `docs/data-registry/DATA_INTERFACE_REGISTRY.md`
- `docs/sop/pmc-wfs-pending-creation.md`
- `frontend/e2e/pmc-wfs-creation.spec.ts`
- `frontend/public/help/pmc-wfs-pending-creation.html`
- `frontend/src/pages/pmc/wfs/CreationDialog.tsx`
- `frontend/src/pages/pmc/wfs/PendingCreationPage.tsx`
- `frontend/src/pages/pmc/wfs/PendingCreationTable.tsx`
- `frontend/src/pages/pmc/wfs/creationApi.ts`
- `frontend/src/pages/pmc/wfs/pendingCreationApi.ts`

## 按箱规拆箱

前后端配套更新。沿用原权限和版本校验，无数据库变更。按行选箱、余量冲突、汇总及兼容请求见 test_box_selection.py 与 pmc-wfs-creation.spec.ts。回滚先撤前端，再撤后端。未发布。
