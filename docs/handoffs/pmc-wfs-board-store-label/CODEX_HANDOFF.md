# 货件看板店铺中文名

分支 codex/wfs-board-1226，基线 b80e73f4。仅本地联调，无真实平台写入。

货件与产品视角都能按中文名或编号筛选。详情显示同一店铺。名称缺失或冲突时以编号为准。发货单、发货时间和物流在领星维护。

GET /api/pmc/wfs/shipments、/products 和货件详情按已授权的来源账号和店铺编号从 dim_lingxing_stores 取 Walmart 名称。store_name 可空，列表 meta.stores 返回当前发布内的可见选项。只读，沿用 page:pmc:wfs-shipment-board:view。

## 回滚

撤回看板前后端展示改动，不需要回滚数据。

## 验证

使用隔离 PostgreSQL、pytest、Vitest、模拟 Playwright、TypeScript、ESLint 和 Ruff。未上线，未进行真实店铺验收。

## 交接

执行角色为前端工程师。工作区 C:\Users\herring\.codex\worktrees\wfs-board-1226\SZZSBJ。分支保留，未提交、未推送或发起 PR。临时 PostgreSQL 已停止。未部署、未回填生产。下一步为独立评审与分支集成。

临时副本联调记录包括 95 项创建与分箱后端测试、233 项前端测试和 7 项 Playwright 检查。看板隔离库另测 16 项。仓库回写和地址并发另有专项验证。Windows 测试环境对 POSIX 文件锁使用不可调用的导入占位，不验证实际文件锁。

## 文件清单

- `PRPs/pmc-wfs-board-store-label.md`
- `PRPs/pmc-wfs-pending-ui-initial.md`
- `docs/data-sources/decisions/pmc-wfs-board-store-label-decision.md`
- `docs/handoffs/pmc-wfs-board-store-label/CODEX_HANDOFF.md`
- `frontend/public/help/pmc-wfs-shipment-board.html`
- `backend/app/modules/pmc_wfs/board_router.py`
- `backend/tests/modules/pmc_wfs/test_shipment_board_postgresql.py`
- `docs/api/pmc-wfs-shipment-board.md`
- `docs/data-registry/DATA_INTERFACE_REGISTRY.md`
- `docs/sop/pmc-wfs-shipment-board.md`
- `frontend/e2e/pmc-wfs-board.spec.ts`
- `frontend/src/config/navigation.ts`
- `frontend/src/pages/data-center/apiDocsMockData.ts`
- `frontend/src/pages/pmc/wfs/ShipmentBoardPage.tsx`
- `frontend/src/pages/pmc/wfs/shipmentBoardApi.ts`
