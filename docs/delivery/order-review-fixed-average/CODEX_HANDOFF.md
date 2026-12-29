# FIN-OR-FIXED-AVG · 订单审核固定值建议

本地候审，基线 4b57dc36。需求与范围见 [PRP](../../../PRPs/order-review-fixed-average.md)，[数据源决策](../../data-sources/decisions/order-review-fixed-average.md)，[接口文档](../../api/finance-order-review.md)，[财务操作](../../runbooks/finance-order-review.md)。

## 交接要点

订单行查询只在当前页存在候选行时批量查月结状态，再按去重后的店铺、MSKU、履约方式和时间窗口一次查询样本，流式按字段汇总。没有持久化建议。审核表版本号按期变化，匹配事实行使用 content_hash。已录项沿用人工值，待重算录入不预填。复用原表格、CostCell、Popover、InputNumber、Tooltip 与 HelpButton，不改批量录入或导入。

查看与录入分别沿用 page:finance:order-review:view 和 action:finance:order-review:cost-entry。仍由原录入路径校验受影响订单、已审与月结状态，保留录入记录和两级人工审核。无权限改动、新表、迁移、历史重算、真实订单或外部业务请求。没有生产覆盖率及耗时结论。

## 验证与回滚

隔离 PostgreSQL 合成数据验证跨年、加权、缺项、真实零、跨店隔离、固定段回流排除、混合段、已录保护、锁定及同窗口批量查询。订单审核相关 pytest 首轮 216 通过，两个需独立迁移测试库的既有用例在本地临时库单独复验均通过，共 218 项。Windows 测试进程只为未调用的 Linux 文件锁模块提供空导入占位。Vitest 44 通过。Playwright 模拟 API 验证 WFS 与自发货、账单实额并列、单价和合计、取消与修改后保存。类型检查、相关 lint 和前端构建通过。构建提示部分分包大于 500 kB。

WSL 临时副本运行 bash scripts/ci-preflight.sh all 返回 PASS。日志仅覆盖规则和后端，pytest 7719 通过、1170 跳过。前端单独运行本模块 Vitest、Playwright、ESLint、TypeScript 和 npm run build，未跑全仓前端套件。

回滚时先撤前端提示和单价预填，再撤订单行查询新增的可选字段和只读聚合。保留财务已确认的录入及审核记录。若实际录入错误，走现有退回和更正流程。
