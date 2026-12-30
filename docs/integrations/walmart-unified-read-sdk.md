# Marketplace 读取

按 [V3 网关接入规范](../../backend/app/integrations/walmart/INTEGRATION.md) 构造受限身份和生产网关。单次读取用 call，分页用 pages。不要在同步任务中实现独立调用客户端。按店审批、核验库存后方可进入任务范围，详见[自动接入](../runbooks/walmart-v3-enrollment.md)。
