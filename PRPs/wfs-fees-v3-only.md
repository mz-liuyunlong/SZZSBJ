# 财务 WFS 费用网关收口
2026-12-26，负责人确认的第二阶段 B。沿用[数据源决定](../docs/data-sources/decisions/finance-walmart-gateway-decision.md)及[迁移设计](finance-walmart-gateway-migration.md)，仅 WFS。保持原始来源、金额、账期、评价快照、去重、权限和开关。五项操作只经 V3。保留原网关选店及授权交集，未迁移店暂停。历史申请号续查，未知不得重发。测试覆盖手动、定时、补拉、评价、429、去重及回滚。独立前后端 PR。禁止生产、云端和真实调用。
