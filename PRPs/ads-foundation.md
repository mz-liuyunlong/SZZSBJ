# 广告 0158 持久化
依据 initial/ads-foundation.md 和 docs/data-sources/decisions/ads-foundation.md。
范围仅 SQLAlchemy Core、Alembic、测试和文档。一次建立全部广告数据结构。
现有权限、账号店铺映射、原始证据、利润、生命周期、库存和词库仍是权威来源。
来源到目标、字段口径与模块见 docs/ads-foundation.md。无新增服务或写入者。
验收包括单迁移头、真实 PostgreSQL 创建、约束及多来源隔离、空库回退、非空保护。
不联系外部服务，不分配权限。配置历史与决策证据保留，过期数据禁止自动决策。
