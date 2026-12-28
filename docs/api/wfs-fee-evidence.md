# WFS 费用证据 API（只读）

统一 SuccessEnvelope；列表 `data.items`, `meta.page/page_size/total`。所有路由要求超级管理员及 source_account scope。401/403/404/422 为统一错误；查询超时不返回伪造空数据。GET，不触发任务或写业务表，不主动请求领星。

| GET 路径 | Query | 返回 |
|---|---|---|
| `/api/warehouse/wfs-fee-evidence/orders` | page/page_size (1–200), store_id, keyword（精确 SKU/MSKU/Item/订单号）, settlement_start/end, sale_start/end（必须有 store_id 或 keyword） | 每组最新费用快照、账号/店铺/商品、原始订单日、数量、账面标准单价、候选实际单价/总价、快照/版本数、匹配状态、原始请求ID |
| `/api/warehouse/wfs-fee-evidence/orders/{fact_id}/snapshots` | page/page_size | 此订单商品组合的历史事实快照（未累计） |
| `/api/warehouse/wfs-fee-evidence/raw-pages` | page/page_size, store_id, keyword（原始订单/MSKU/交易ID/SKU或当前Listing SKU）, settlement_start/end | 请求ID、同步批次、请求日期范围、页码、结果状态、原始响应可读状态；筛选匹配任一交易 |
| `/api/warehouse/wfs-fee-evidence/raw-pages/{ref_id}` | 无 | 同请求元数据与已脱敏原始 JSON；另返回精确 JSON 文本 payload_text；无可读 JSON 时 payload=null |
| `/api/warehouse/wfs-fee-evidence/raw-transactions` | page/page_size, store_id, keyword, settlement_start/end | 一条原始交易一行、原始全部字段、精确 JSON 文本、请求及数组序号 |

金额保持 Decimal 字符串及币种；原始交易金额保留供应商正负号。销售日期为 LA，结算日期为来源口径。订单列表筛选匹配历史快照但展示最新快照，不能把展示值当作批准入账金额。导出由前端现有 XLSX 依赖生成当前页或单请求页，不改变数据。


## 2026-12-16 原始交易展示修订

原始接口数据主列表改为 `GET /api/warehouse/wfs-fee-evidence/raw-transactions`，复用原报表表格外壳、ProTable、共享列宽和分页规范。参数沿用 EvidenceQuery；服务端展开保存的 `data.dataList`（兼容 `data.list`），按请求 ID 与数组序号定位每条记录，账号范围与超管权限不变。响应包含 `request_id`, `run_id`, `source_account_ref`, `request_store_id`, `request_page_no`, `received_at`, `is_success`, `ordinal`, `raw_json`（数据库原始 JSON 文本）, `fields`（JSON Pointer 路径到原始值文本的映射，空值保留）。按接收时间、请求ID、行号稳定分页；SKU/订单号及结算日筛选只返回匹配交易。每页所有返回字段（包括 profitItems）直接形成列，导出当前页原始字段；不聚合、不删除、不去重，不将费用转成正数或参与利润。原 `/raw-pages` 及详情保留用于请求审计，空/失败无交易响应不占交易明细行。无需迁移、外部调用或发布门禁变更。
