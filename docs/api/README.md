# API 文档目录

每个模块一个 Markdown API 文档：

```text
dashboard.md
products.md
sales.md
ads.md
warehouse.md
finance.md
data-center.md
ai-center.md
settings.md
```

每个接口必须包含：接口名称、URL、Method、权限、数据权限、请求参数、返回字段、错误码、数据来源、sourceTables、是否只读、是否审计、是否高危、示例。

后端接口没有对应 API 文档，不允许标记完成。

已登记模块文档：

- `product-management-backend-mvp.md`
- `integration-sync-governance-sku-detail-v1.md`
- `pmc-purchase-api.md`（PMC 采购看板只读 API，Gate 3）
- `pmc-domestic-batch-board-api.md`（PMC 国内仓批次看板只读 API）

- `walmart-monitor-integration.md`（Walmart Monitor 统一 RAW 接收、标准化投影与 Listing 只读覆盖；无 RAW 读取接口）
- `walmart-monitor-target-source.md`（Walmart 监控目标只读来源接口）
- `finance-cashflow-import.md`（财务日记账：流水导入、初审终审、剔除、异常）
- `finance-walmart-bills.md`（财务沃尔玛账单：每期汇总、手动同步、同步规则）
- `finance-payout-recon.md`（财务回款对账：到账自动 / 手动配对、初审终审、跟进、收款账户映射）
- `wfs-fee-anomaly-auto-detection.md`（WFS 结算采集、只读检测预览与案件写入门禁）
- `pmc-domestic-batch-board-api.md`（PMC 国内仓批次看板只读 API）
- `keyword-planning-v11.md`（关键词 V1.1 本地开发契约；未部署、未开放正式投放）
- `notification-metrics-catalog.md`（通知指标目录 P1：唯一采购逾期指标目录、草稿、版本恢复与合成模拟；未启用/未外发）
 - [通知规则中心 V2](notification-studio.md)

- [运营业绩报表（日周月只读）](../delivery/alert-03a-api.md)
