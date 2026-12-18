# PMC WFS 货件看板 · 领星货件 / 发货单同步（PR-1）

表与规则：`docs/api/pmc-wfs-lingxing-shipments-tables.md`；PRP：`PRPs/pmc-wfs-shipment-board.md` §6.2。两个同步都是领星**只读**接口，不往领星写任何东西。合并发版后默认全关。

## 步骤（每步都要 Rocky 书面授权；部署AI 在生产后端环境执行）

1. **迁移**：`20261216_0124_pmc_wfs_lingxing_shipments`（只建五张空表）。
2. **登记（默认关闭）**：
   `PMC_WFS_SHIPMENT_GOVERNANCE_BOOTSTRAP_AUTHORIZED=true PMC_WFS_SOURCE_ACCOUNT_REF=<领星账号引用> uv run python scripts/bootstrap_pmc_wfs_shipment_governance.py`
   期望两行：`wfsShipmentList: interface=created retention=created config=created`、`wfsShippingList: …`。重跑只修目录字段，已打开的开关和定时保留。
3. **只开手动**：
   `PMC_WFS_SYNC_ENABLE_AUTHORIZED=true PMC_WFS_SOURCE_ACCOUNT_REF=<同上> uv run python scripts/enable_pmc_wfs_shipment_sync.py`
   期望 `interfaces=2`、`schedule_off=2`。这一步强制关定时，打开后不会自动运行。脚本本身不调领星。
4. **受控探测**：任务中心「仓库」模块里先手动运行「WFS 货件－货件列表同步」，成功后再运行「WFS 货件－发货单同步」。不填日期 = 北京时间明天往前 366 天整窗拉。核对：货件约 1.4k 张、发货单约 0.8k 张（2026-12-14 探测量级），运行「成功」，`records_seen` = 领星总数。
5. **开定时（每天 2 次）**：再加 `PMC_WFS_SYNC_SCHEDULE_AUTHORIZED=true` 重跑第 3 步。期望 `scheduled_now=2 kept=0`。

   | 任务 | cron（UTC） | 北京时间 |
   |---|---|---|
   | 货件列表 wfsShipmentList | 10 5,17 * * * | 13:10、01:10 |
   | 发货单 wfsShippingList | 30 5,17 * * * | 13:30、01:30 |

## 失败怎么看

「立即同步」返回 409 时，请先检查任务中心是否生成了运行记录。以下错误发生在入队前，不会向领星发送请求。

- `SYNC_INTERFACE_DISABLED` 表示任务配置或接口对外调用开关关闭。页面上的「自动同步」只控制排期，无法打开接口。若已有定时计划，请先核对时间和启用授权。第 3 步会停用定时并清空下次执行时间，第 5 步会保留已开启且有 cron 的计划，届时将自动调用领星。
- `SYNC_PRODUCTLIST_ONLY` 表示手动触发校验未通过。检查当前后端版本是否已支持这两项任务，并核对领星接口键、请求方法、路径、请求类型和处理器与 `pmc_wfs_catalog.py` 是否一致。

| 错误码 | 意思 | 处理 |
|---|---|---|
| `SYNC_PMC_WFS_TOTAL_CHANGED` / `SYNC_PMC_WFS_INCOMPLETE_PAGE` / `SYNC_PMC_WFS_TOTAL_MISMATCH` | 翻页期间领星总数变了或页不全 | 整批没写 ODS，下一次自动重拉；连续出现再看原始层 |
| `SYNC_PMC_WFS_RECORD_INVALID` | 某行**键字段**不能用（货件号 / 发货单号为空、商品行 MSKU 和 GTIN 都空、运单号超长、数组格式不对） | 整批没写；看该批原始页，把格式发给 PMC 代码AI |
| 运行成功，日志 `records_with_warnings` > 0 | 有单据的时间 / 数量等非键字段认不出：该字段存空，行的 `payload_json.parse_warnings` 记了字段名和原值 | 不挡同步；把 warnings 里的格式发给 PMC 代码AI 补解析 |
| `SYNC_PMC_WFS_DUPLICATE_RECORDS` | 条数等于领星总数，但同一张单出现了两次（翻页期间领星数据挪位，另一张没拉到） | 整批没写、不标缺失；下一次自动重拉，连续出现再看原始层 |
| `SYNC_PMC_WFS_LEASE_LOST` | 续租或写库前发现本批次的任务租约已被回收或已过期（超时被判失效，哪怕回收任务还没清理） | 整批回滚、没写；下一次自动重拉 |
| `SYNC_PMC_WFS_MAX_PAGES_REACHED` | 超过 100 页 | 窗口内单据超 2 万张，调大配置 `max_pages` 前先问 Rocky |
| `SYNC_PMC_WFS_CONCURRENT_RUN` | 同一个同步上一批还在跑 | 等它结束 |

任何失败 ODS 都保持上一次成功的数据；不删行，消失的单据只标 `missing_since`。
