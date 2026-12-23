# CN2501 单店闭环接口 PRP

2026-12-23 负责人确认本机接口方案并授权实施。后续指示暂停一切紫鸟实测，仅允许代码与隔离模拟验证。

沿用 [产品 PRP](ads-billing.md) 的范围、UI、SOP、性能与回滚要求。[数据源决策](../docs/data-sources/decisions/ads-billing-decision.md) 本机 READY_FOR_PRP。仅在本机隔离库、专用队列和专机进程使用。范围止于单次任务和页面，定时保留开关，默认关闭。授权不含生产。

|方法及路径|入参 → 返回|授权|
|---|---|---|
|POST /api/integrations/sync-configs/{config_id}/run|沿用 TriggerRequest → run_id|integrations:execute 及来源范围|
|POST /api/ads/billing/device/claim|空 → run_id、一次领取标识、广告主、店铺编码、日期窗口或空|仅绑定该店的专机，独立临时凭据|
|POST /api/ads/billing/device/{run_id}/heartbeat|领取标识 → 阶段|有效持有者|
|POST /api/ads/billing/device/{run_id}/result|领取标识与单批有界账单、活动或受控失败码 → 已接收或终态|同上，同批可幂等重放|
|GET /api/ads/billing/device/{run_id}/receipt|领取标识 → 服务端阶段与计数|同上，禁止跨任务|
|GET /api/ads/billing/invoices|按权限返回单店可见店铺及账单集合（首期本机窗口有上限，页面本地过滤、分页及聚合）|page:ads:billing:view 与来源范围|
|GET /api/ads/billing/invoices/{id}|版本 UUID → 对应当前版本活动行|同上|

统一 Pydantic 信封与 request_id，meta.source 为 ads_billing，来源表为任务交接和两张事实表。403 设备或范围不符、404 不可见、409 租约或批次冲突、422 结构校验失败。金额保留源精度，映射见决策。屏蔽卡信息及原始响应。仅本机试点使用进程级随机设备认证及回环转发，远端推广须独立安全评审。服务端接收单包后异步核账发布，失败保持历史，重复上报不重复入库。复用现有 Celery、运行锁、审计事件、任务配置、PageShell、Ant Design 和 ProTable。测试含跨店、失效、金额差异、重放、页面搜索和抽屉。撤销凭据、停任务及隔离服务即可停止试点，迁移由 Alembic 处理。
