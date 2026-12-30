# 跨店跟卖交接
迁移 0166（接续清货到期迁移 0165） 新增操作表和独立高风险动作，不默认授予普通角色。部署时先迁移，再同步升级 API、消费 integration 的普通 worker 和 beat。核对 API 和 worker 的经审查店铺 ID 映射一致、目标已启用 V3 委托审批、Feed 文件通道、读取权限和独立写权限。不要向前端暴露凭据。未配置不切换出口。
Beat 每 15 秒触发一次，复用 integration 队列。PostgreSQL 咨询锁与行锁限制并发，按 next_at 续查；无队列内睡眠。外部写依赖独立账本。每阶段单商品 Feed，未知结果停止，人工复核。无批量商品合并 Feed，较大批次可能排队。数据库操作历史与领星 Listing 独立。
[数据源](../../data-sources/decisions/listing-match.md) · [接口](../../api/listing-match.md) · [验收和回退](../../sop/listing-match.md)
完整 CI 的 backend-if-present 执行 tests/modules/listing_match。数据库用例通过 initdb、pg_ctl 在临时目录启动回环地址的独立 PostgreSQL，仅使用合成数据，结束后关闭。缺少 PostgreSQL 服务端程序会失败。覆盖跨店同 MSKU 的领星入库、库存、WFS 费用、月结利润和并发去重。Playwright 拦截 API，不连接 Walmart。
核实流程复用 integration 调度。checking 只读回查，不发 Feed。无回执时不可从 404 直接判失败。按任务 ID、阶段、尝试次数核对独立写账本与远端最终状态。证据不足保留 review 和唯一占位，禁止手工清理。
