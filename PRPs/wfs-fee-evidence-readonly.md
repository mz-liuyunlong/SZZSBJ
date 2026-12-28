# WFS 费用证据只读展示（基础联动补充范围）

状态：业务负责人 2026-12-16 明确要求直接纳入当前任务并执行；实现候选，待本地/隔离 PG/CI 验收。

数据源决策：`docs/data-sources/decisions/wfs-fee-evidence-readonly-decision.md`。

现有仓库 → WFS费用异常增加订单费用明细、原始接口数据两个 TAB，沿用现有路由及 PageShell。权限首版超级管理员 + 账号范围；不变更现有异常案件功能。五个 GET API，分页、精确店铺/订单/SKU/日期筛选、历史快照、原始请求交易明细、JSON、当前页 XLSX 导出。

验收：不同账号禁止串查；相同订单多快照不求和；不同金额显示冲突；未匹配订单不猜销售日；原始请求保留正负号、失败及重复；空数据/错误状态显式；无需迁移和外部请求。先在隔离数据库验证实际 SQL，再部署只读页面；WFS 费用正式发布与历史重算仍独立审批。


## 2026-12-16 原始交易展示修订

原始接口数据主列表改为 `GET /api/warehouse/wfs-fee-evidence/raw-transactions`，复用原报表表格外壳、ProTable、共享列宽和分页规范。参数沿用 EvidenceQuery；服务端展开保存的 `data.dataList`（兼容 `data.list`），按请求 ID 与数组序号定位每条记录，账号范围与超管权限不变。响应包含 `request_id`, `run_id`, `source_account_ref`, `request_store_id`, `request_page_no`, `received_at`, `is_success`, `ordinal`, `raw_json`（数据库原始 JSON 文本）, `fields`（JSON Pointer 路径到原始值文本的映射，空值保留）。按接收时间、请求ID、行号稳定分页；SKU/订单号及结算日筛选只返回匹配交易。每页所有返回字段（包括 profitItems）直接形成列，导出当前页原始字段；不聚合、不删除、不去重，不将费用转成正数或参与利润。原 `/raw-pages` 及详情保留用于请求审计，空/失败无交易响应不占交易明细行。无需迁移、外部调用或发布门禁变更。
