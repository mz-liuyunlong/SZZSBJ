# 跨店跟卖交接
迁移 0165（接续 WFS 费用审核迁移 0164） 新增操作表和独立高风险动作，不默认授予普通角色。部署时先迁移，再同步升级 API、integration worker 和 beat。核对 API 和 worker 的经审查店铺 ID 映射一致、目标已启用 V3 委托审批、Feed 文件通道、读取权限和独立写权限。不要向前端暴露凭据。未配置不切换出口。
Beat 每 15 秒触发一次，复用 integration 队列。PostgreSQL 咨询锁与行锁限制并发，按 next_at 续查；无队列内睡眠。外部写依赖独立账本。每阶段单商品 Feed，未知结果停止，人工复核。无批量商品合并 Feed，较大批次可能排队。数据库操作历史与领星 Listing 独立。
[数据源](../../data-sources/decisions/listing-match.md) · [接口](../../api/listing-match.md) · [验收和回退](../../sop/listing-match.md)
测试使用合成数据与隔离 PostgreSQL，DOMESTIC_CHAIN_DB_TESTS=1 及专用测试库时执行迁移用例。Playwright 拦截 API，不连接 Walmart。
