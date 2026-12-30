# 商品计划的销量、筛选、导出和动作权限

基线 7b20d767。需求与负责人确认见 PRPs/operation-plan-export.md，接口说明和 SOP 见 docs/api/operation-plan-export.md、frontend/public/help/operation-plan-export.html。
前端复用 PageShell、列配置、筛选、backendDownload。后端按列表查询所有符合条件的计划，按动作、数据范围和利润字段授权，复用现有 Excel 写入器。已有环境发布时需按文档幂等登记导出权限，未自动分配角色。
本地已验证 PostgreSQL 合成数据、pytest、Vitest、Playwright、TypeScript 与 ESLint。未用真实业务账号，未部署。后续核对全仓检查和发布验收。回滚见 PRP。
