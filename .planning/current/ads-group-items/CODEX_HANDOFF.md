# ADS-GROUP-1230
负责人确认 PRPs/ads-group-items.md。新增 backend/app/modules/ads_group_items 与投放管理 AdGroupItems.tsx。原活动标为演示。只读、未迁移、未改权限或生产。对照 docs/api/ads-group-items.md。
隔离 PostgreSQL 设置 ADS_GROUP_TEST_DSN 后 pytest tests/test_ads_group_items.py 2 项通过，Ruff 通过。Vitest 广告活动、商品 ID、API 文档共 7 项通过。Playwright ads-group-items.spec.ts 通过。tsc -b、变更文件 ESLint 通过。Windows 缺 fcntl，在 Linux Docker 以当前代码确认完整 OpenAPI 已注册。
评审后待批准合并与发布。上线复核同批次配置按组去重、跨店隔离、未匹配与复制。SP 最近观测不等于实时，其他广告标签仍是演示。回滚撤销该 PR。
