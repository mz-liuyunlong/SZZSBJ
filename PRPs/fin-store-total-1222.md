# fin-store-total-1222 补充 PRP（已确认）
按[数据源决策](../docs/data-sources/decisions/fin-store-total-1222.md)先验店铺总账，再做 SKU。后端工程师负责，基线 origin/main 232f970c，独立工作区 fin-store-total-1222，分支 codex/fin-store-total-1222。权限与店铺范围沿用原接口。
1. 复用 store_month 输入、分期计算、summary API、结算利润现有页面和组件，明确展示店铺结算利润、商品合计、未分摊和核差。筛 SKU 不改变全店金额，不能通过筛选越权。分期使用 Decimal 和原账单日汇率，先汇总后展示，禁止跨店串账。无新增表、无迁移。
2. 实扣广告按账单只计一次。商品日报及未分商品的广告为核差和后续分摊依据。仓储已知总额即计入，分摊变化不得改变店铺总额。不能叠加平台扣款与同笔商品费用。保留待核，不改审核状态。冻结月不覆盖。
3. 验收模拟单店两期，商品计入前后的同一费用总额不变，平台应付与明细对平，重算幂等，覆盖月结、异常、筛选、权限与页面。局部回退不改原月报。同步 API、SOP、测试、登记和交接。独立广告来源线不改财务。本地开发及隔离库模拟测试，负责人已要求提交 PR，不含部署、生产重算、外部调用、历史回填或恢复 WFS。

## 组件复用与范围
复用 FinanceBoardFrame、FinMoney、Alert、Space、HelpButton 和现有重算入口。字段见 docs/api/finance-settlement-profit.md。仅处理店铺实扣，广告归属和 SKU 分配另行处理。
