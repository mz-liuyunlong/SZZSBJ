# 五个产品业务列表导出 PRP

负责人确认：2026-12-03 当前对话“执行”，方案为复用 Listing 导出字段勾选 UI、导出当前筛选完整字段。引用数据源决策 `docs/data-sources/decisions/product-report-exports-20261203.md`。仅在当前 DEV 任务工作区安装增量候选，不上传 Git、不迁移、不连生产、不改既有共享弹窗源码。导出服务和业务适配集中在 `app.modules.product_report_exports`，数据查询仍由原业务 service/repository 执行；审计复用 IAM。前端共用 `ReportExportButton` 组合 `ListExportModal`、`backendDownload`。不改变经营数据读取和评分接口的日常行为；未保存备注的数据库结构不自动迁移。完成标准：API/SOP、registry、字段权限和跨页边界测试；全量真实数据与性能测试在 DEV 验收后方可 PR。大文件 Celery、权限新键注册与生产部署不在批准范围。
