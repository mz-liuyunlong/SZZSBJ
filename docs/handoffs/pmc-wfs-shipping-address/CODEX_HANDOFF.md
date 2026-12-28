# 发货地址与货件类型

分支 codex/wfs-address-1226，基线 b80e73f4。仅本地联调，无真实平台写入。

新增只在本店保存。地址同时用于退货。普通货件和 ITS 由用户选择，测试创建调用本地分箱核对，不建真实货件、不占箱。确认创建是正式操作。

GET /shipping-addresses 按 source_account_ref、store_id、keyword、page 和 page_size（1 至 100）读取本店候选。要求页面查看和 preview 或 create。items 返回 address_id、address、use_count、last_used_at，另有 total、synced_at、first_used_at、last_used_at。后两者仅表示已同步有效货件的最早及最晚使用时间。POST 同路径要求 create，提交账号、店铺、address_line1、可选 address_line2、city、state_code、postal_code、country_code=US。规范化后相同地址返回同一候选，新增及审计合并为 evt_wfs_address_added 单条事件。非法地址 422，越权 403。创建提交 address_id、return_address、its 和可选 remark（本地快照，最多 300 字），地址不匹配 409。旧客户端无 ID 仍走原契约。地址两行映射到 returnAddress，未增加 shipFromAddress。历史来自已校验归档，fact_wfs_address_usage 以来源账号、店铺和货件号去重。

## 回滚

先撤回客户端与归档消费，再撤回服务端。0152 表存在数据时禁止直接降级。历史仅在成功归档或恢复后增量更新，旧档未回填。

## 验证

使用隔离 PostgreSQL、pytest、Vitest、模拟 Playwright、TypeScript、ESLint 和 Ruff。未上线，未进行真实店铺验收。

## 交接

执行角色为后端工程师。工作区 C:\Users\herring\.codex\worktrees\wfs-address-1226\SZZSBJ。分支保留，未提交、未推送或发起 PR。临时 PostgreSQL 已停止。未部署、未回填生产。下一步为独立评审与分支集成。

临时副本联调记录包括 95 项创建与分箱后端测试、233 项前端测试和 7 项 Playwright 检查。看板隔离库另测 16 项。仓库回写和地址并发另有专项验证。Windows 测试环境对 POSIX 文件锁使用不可调用的导入占位，不验证实际文件锁。

## 文件清单

- `PRPs/pmc-wfs-pending-ui-initial.md`
- `PRPs/pmc-wfs-shipping-address.md`
- `backend/alembic/versions/20261226_0152_wfs_address.py`
- `backend/app/modules/pmc_wfs/address_archive.py`
- `backend/app/modules/pmc_wfs/shipping_addresses.py`
- `docs/data-sources/decisions/pmc-wfs-shipping-address-decision.md`
- `docs/handoffs/pmc-wfs-shipping-address/CODEX_HANDOFF.md`
- `frontend/src/pages/pmc/wfs/ShippingAddressSelect.tsx`
- `frontend/src/pages/pmc/wfs/shippingAddressApi.ts`
- `backend/app/modules/pmc_wfs/creation_schemas.py`
- `backend/app/modules/pmc_wfs/creation_service.py`
- `backend/app/modules/pmc_wfs/pending_router.py`
- `backend/app/modules/pmc_wfs/store_defaults.py`
- `backend/app/modules/pmc_wfs/walmart_gateway.py`
- `backend/app/modules/walmart_remote/tasks.py`
- `backend/tests/modules/pmc_wfs/test_creation_flow.py`
- `backend/tests/modules/pmc_wfs/test_creation_v3.py`
- `backend/tests/modules/pmc_wfs/test_creation_walmart.py`
- `docs/api/pmc-wfs-pending-creation-api.md`
- `docs/data-registry/DATA_INTERFACE_REGISTRY.md`
- `docs/sop/pmc-wfs-pending-creation.md`
- `frontend/e2e/pmc-wfs-creation.spec.ts`
- `frontend/public/help/pmc-wfs-pending-creation.html`
- `frontend/src/pages/data-center/apiDocsMockData.ts`
- `frontend/src/pages/pmc/wfs/CreationDialog.tsx`
- `frontend/src/pages/pmc/wfs/PendingCreationPage.test.tsx`
- `frontend/src/pages/pmc/wfs/creationApi.ts`
