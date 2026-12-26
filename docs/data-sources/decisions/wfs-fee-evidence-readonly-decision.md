# WFS 订单费用证据只读展示 — 数据源决策

业务负责人 2026-12-16 确认将展示纳入基础数据联动工作区，不拆独立 PR。

- 订单费用明细：`fact_walmart_wfs_fee_actual` V2 快照，按 source_account_ref / store_id / platform_order_no / trim(msku) 分组；空订单号按记录隔离。展示最新快照，不累计、不判定其为真实最终扣款。展示不同金额、数量、日期、Item、币种版本数；冲突待核实。
- 销售日期：`fact_walmart_order_items` 当前身份且账号/店/Item/MSKU/订单号一致、唯一销售日期及来源订单。数量另列，缺失或冲突不推断日期。标准费用仅展示 `mart_daily_sales_item_day.wfs_fee_expected_unit_amount` 唯一匹配的账面保存值，不声称为批准的历史费率。
- 原始请求：`ods_api_raw_request_refs` + `gov_integration_sync_runs` + `ods_api_raw_blobs`，仅领星 `wfsProfitOrder`。主列表按原始交易浏览，交易筛选查 `data.dataList`（兼容 `data.list`），每条记录保留请求及数组序号；详情保留原始符号、原始数量和脱敏 JSON。归档或缺失不自动取回。
- 快照批次：`gov_wfs_settlement_collections`，展示验证状态，不将 `verified` 等同于利润入账批准。
- 权限：首版超级管理员 + 服务端 source_account scope，原始请求详情必须以受限 request ref ID 查询，不能凭 blob ID 越权。原有异常页面权限不变。
- 无迁移、无外部调用、无自动开关、无数据修改、无经营利润计算变更。分页最大 200，销售日期筛选必须指定店铺或精确关键词，查询超时 20 秒。当前页 Excel 导出，原始请求页可导出该页全部交易；不做无限量全库下载。
- 未证实事项：11 月 28 日后事实覆盖、费用组件/附加费、冲销、重复快照正确选取。均保持待核实，不能因此开放发布门禁。


## 2026-12-16 原始交易展示修订

原始接口数据主列表改为 `GET /api/warehouse/wfs-fee-evidence/raw-transactions`，复用原报表表格外壳、ProTable、共享列宽和分页规范。参数沿用 EvidenceQuery；服务端展开保存的 `data.dataList`（兼容 `data.list`），按请求 ID 与数组序号定位每条记录，账号范围与超管权限不变。响应包含 `request_id`, `run_id`, `source_account_ref`, `request_store_id`, `request_page_no`, `received_at`, `is_success`, `ordinal`, `raw_json`（数据库原始 JSON 文本）, `fields`（JSON Pointer 路径到原始值文本的映射，空值保留）。按接收时间、请求ID、行号稳定分页；SKU/订单号及结算日筛选只返回匹配交易。每页所有返回字段（包括 profitItems）直接形成列，导出当前页原始字段；不聚合、不删除、不去重，不将费用转成正数或参与利润。原 `/raw-pages` 及详情保留用于请求审计，空/失败无交易响应不占交易明细行。无需迁移、外部调用或发布门禁变更。
