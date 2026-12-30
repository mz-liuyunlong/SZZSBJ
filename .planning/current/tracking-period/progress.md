# 打品详情与导出共用的周期指标

基线 7b20d767。需求与负责人确认见 PRPs/tracking-period.md，接口说明和 SOP 见 docs/api/tracking-period.md、frontend/public/help/tracking-period.html。
前端复用详情周期控件和既有报表导出。按追踪起点和洛杉矶业务日批量查日表，利润率缺失不以旧值替代。截止日用店铺最新日表日期且不超过昨日，不保证识别中间断档。
本地已验证 PostgreSQL 合成数据、pytest、Vitest、Playwright、TypeScript 与 ESLint。未用真实业务账号，未部署。后续核对全仓检查和发布验收。回滚见 PRP。
