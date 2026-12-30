# 每日销售列视图数据源决策

2026-12-30，Codex，#646。目标 GET / PUT / DELETE /api/sales/daily-sales/table-views，供用户跨设备读取、保存和删除个人列模板。

状态 READY_FOR_PRP，无 NEED_OWNER_DECISION。实施待负责人确认。

## 数据集与血缘

| 字段组 | 分类 | 权威来源及流向 | 校验 |
|---|---|---|---|
| 所有人 | NEW_SYSTEM_OWNED | 登录主体 user_id → principal_ref | 服务端取值，所有操作均限定本人及 sales_daily_sales |
| 当前列与模板 | NEW_SYSTEM_OWNED | 列配置 → user_table_views → API → 列配置与表格 | view_key 固定 default 或命名空间 tpl: 加去首尾空白的名称（1–40 字符），applied_column_keys_json 为有序白名单，column_widths_json 为空对象，schema_version 为 1 |

## 证据及风险

迁移 backend/alembic/versions/20260913_0007_add_product_management_bff.py 和 backend/app/modules/product_management/models.py 定义账号、页面、视图联合唯一键，view_key 长度 64。产品管理 repository.py 的查询限定 product_management/default，现有接口无法直接用于每日销售。字段来自 frontend/src/pages/sales/dailySalesTypes.ts。依据数据库分层和字段标准化规范，L10 人工偏好，L12 操作审计，无业务数值转换。仅查代码，未连接数据库、旧系统或外部业务服务。

## 最终建议

短长期均使用现有 PostgreSQL 表作为唯一来源，提交成功后下次加载可见，不双写，不从未上线的本地草稿导入。逐项更新避免其他设备的旧列表覆盖全部模板。审计记录主体、动作和结果，不记录模板内容。回滚代码后保留本页记录，其他页面不受影响。
