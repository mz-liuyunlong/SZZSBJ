# 开启 PMC 国内仓 / 采购同步（任务中心）

Rocky 2026-12-12 决定开启。涉及 8 个领星只读同步：国内仓 5 个（仓库列表、库存明细、批次明细、出入库流水、批次流水）、采购 3 个（采购计划、采购单、收货单）。全部只读，不往领星写任何东西。

## 现状（2026-12-12 只读核查）

- 8 个同步的治理记录都已存在（账号 `primary`），配置 `is_enabled=true`，但接口的「对外调用」开关 `outbound_enabled=false`，任务中心改不了这个开关，所以手动运行和定时都会被拒（`SYNC_INTERFACE_DISABLED`）。
- 最后一次运行：国内仓 2026-10-23，采购 2026-10-26；入库看板停在 10-23 那一版。

## 步骤（每步都要 Rocky 书面授权）

1. **发版**：包含本 PR（`scripts/enable_pmc_sync.py`、`IntegrationCatalogService.enable_pmc_sync`）。
2. **只开手动**：在生产后端环境下运行
   `PMC_SYNC_ENABLE_AUTHORIZED=true PMC_SOURCE_ACCOUNT_REF=primary uv run python scripts/enable_pmc_sync.py`
   期望输出 `interfaces=8`、`outbound_enabled=true`、`is_enabled=true`、`schedule_enabled=unchanged`。脚本本身不调领星。
3. **受控探测（任务中心手动运行，逐个、等上一个跑完再点下一个）**：
   - 国内仓：仓库列表 → 库存明细 → 批次明细 → 出入库流水（这两个都成功后入库看板会自动发布新版本）→ 批次流水。
   - 采购：采购计划 / 采购单 / 收货单先各点一次「补数」，时间范围 2026-10-26 至当天（单次最多 90 天），补上停掉期间的变化；之后的手动或定时运行默认只拉最近 7 天有变化的单据。
   - 每个都要看到「成功」；入库看板最新发布时间变成当天。
4. **开定时（每天 2 次）**：探测都成功后，再加 `PMC_SYNC_SCHEDULE_AUTHORIZED=true` 重跑第 2 步的命令。期望 `schedule_enabled=true`。定时（UTC，错开 5 分钟，避开其他领星同步占用的 :05 / :15 / :25 / :45）：

   | 接口 | cron（UTC） | 北京时间 |
   |---|---|---|
   | 仓库列表 domesticWarehouseList | 30 3,15 * * * | 11:30、23:30 |
   | 库存明细 domesticInventoryDetails | 35 3,15 * * * | 11:35、23:35 |
   | 批次明细 domesticBatchDetailList | 40 3,15 * * * | 11:40、23:40 |
   | 出入库流水 domesticWarehouseStatement | 50 3,15 * * * | 11:50、23:50 |
   | 批次流水 domesticBatchStatementList | 55 3,15 * * * | 11:55、23:55 |
   | 采购计划 purchasePlanList | 30 4,16 * * * | 12:30、00:30 |
   | 采购单 purchaseOrderList | 35 4,16 * * * | 12:35、00:35 |
   | 收货单 purchaseReceiptOrderList | 40 4,16 * * * | 12:40、00:40 |

   已经在任务中心手动开了定时的接口保留现有 cron。以后要改频率直接在任务中心改。

## 回退

- 停定时：任务中心把对应同步的定时关掉（或把配置停用），立即生效，不用发版。
- 全部停：把这 8 个接口的 `outbound_enabled` 改回 false（由刘云龙在服务器上执行），手动和定时都会被拒。
- 已同步进来的数据不删；入库看板保留最后一次发布的版本。
