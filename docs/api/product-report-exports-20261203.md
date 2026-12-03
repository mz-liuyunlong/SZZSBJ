# 产品业务五报表导出 API / SOP

- `GET /api/report-exports/{report}/columns`：返回当前账号可选的字段分组与单次最大行数。
- `POST /api/report-exports/new-products/{report}`：`performance`、`tracking`、`sku-progress`。
- `POST /api/report-exports/clearance/{report}`：`clearance-analysis`、`clearance-management`。
- 请求 `{columns: ["sku", "item", ...], filters: {...}}`。字段白名单由 columns 接口提供，默认全部勾选。前端使用原 ListExportModal 和 backendDownload，筛选在打开窗口时固定，分页由服务器处理。服务端重新认证、限制页/动作/数据/字段权限。只返回 CSV UTF-8 BOM，下载无公开 URL，不留存文件。
- 新品表现 filters 沿用 ListingQuery（不接受 page/page_size），包含新增 `elapsed_days_order` 时按原排序；打品详情 filters 保留日期/周期/看板钻取/负责人/评级/结果；新品管理保留原所有 facet、日期/统计卡/搜索/排序；清货分析和管理保留原筛选、快速定位、搜索类型、排序和周期。
- 默认导出全部符合筛选的记录；同步上限2000行（新品管理10000展开行），超过上限不生成部分文件。清货分析以当前风险池/当前账户候选集合为基础，所有候选执行同一快筛及全局排序。
- 文本字段防公式注入；空与0区分；长数字SKU/ID保留文本；备注/原因不截断；所有未知数据不造值。未迁移0107时选择备注列失败属真实接口错误，可取消勾选备注导出其余字段。
- 审计 `iam_audit_events`，event_type=report_export；保存账号范围、列、筛选摘要指纹、请求ID、行数、字节数、文件名及状态；不保存明细文件内容。
- 验收：每页面无筛选、单筛选、多条件、卡片、跨页、排序、0与空、未上架SKU、多Listing、权限拒绝、选字段、注入文本、失败回执。真实数据库、完整前后端测试、性能测试、CI待本地运行。无数据库结构迁移、无真实采购/写入经营数据、无生产部署。
