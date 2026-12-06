# 新品表现备注 PRP（本地候选）

依据：docs/data-sources/decisions/new-product-performance-remark-decision.md。负责人确认备注列、气泡编辑、清空、500字符、独立存储及修改留痕，要求执行本地开发。

范围：新品详情全部状态，状态与操作之间一列。复用 Ant Design Popover、Button、Input.TextArea、Alert 和现有 ProTable；不新增共享 UI 或依赖。单元格局部状态，不在输入时重渲染全表。列表批量备注、保存一次 PUT、精确身份缓存更新。无导出、筛选或其他模块改动。

数据：独立 L10 版本表；最新版本为当前备注，所有版本保留。新增 Alembic 0107 候选（如其他 PR 占号则先重排）。不自动执行迁移；代码上线前需先迁移目标库。原业务口径、权限配置、评分/采购/打品及数据库现有行保持不变。

验收：无备注、编辑、取消、清空、刷新、跨状态、跨店同 SKU 隔离、冲突、拒绝越权、500字边界、无逐行请求。测试：pytest、Vitest、tsc、CI preflight、独立本地页面验收。真实数据库及部署需另行授权。
