# Marketplace 业务入口

使用 [V3 接入规范](../../integrations/walmart/INTEGRATION.md)。persistence.build_production_gateway 组装数据库审计、写入台账及持久化待发队列。unified.approved_read 的 SCF_READ_ENABLED 与 SCF_APPROVED_READ_KEYS 仅限制该只读业务功能，不能切换协议、扩大店铺范围或启用写入。未批准时保持关闭。
