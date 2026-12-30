# 个人列模板 #646

已接入每日销售。后端入口为 app/modules/data_pages/table_views.py，公共逻辑在 app/modules/table_views.py。前端使用 components/report-table 下的 useAccountTableViews、AccountTemplateTools 和 RuntimeColumnConfigDrawer。其他页面按 docs/api/account-table-views.md 注册策略，保留各自权限与字段范围。

本地临时 PostgreSQL、pytest 2 项通过，验证真实提交、并发重名、删除、账号及页面隔离。前端 Vitest 15 项、TypeScript、ESLint、Ruff 通过。Playwright 使用模拟接口和独立浏览器上下文。Windows 全应用 OpenAPI 导入检查仅临时替代无关的 Unix fcntl 模块，确认三个方法已注册，未变更项目依赖。

未部署。上线后验收同一账号在两台电脑的恢复行为，已打开的页面需刷新。回滚撤销本 PR，保留用户偏好表。
