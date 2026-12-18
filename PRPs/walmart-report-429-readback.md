# 报表申请 429 查单与台账结案

## 范围与处理规则

仅覆盖已启用全量授权网关的新 report_request_create。V3 关联请求号有效、HTTP 429 且没有报表回执时，先保持 unknown。只接受空错误体或可识别的单一限流错误。原始报表类型、关联号和查单证据保存在既有台账 note 中。历史请求、其他写操作、混合错误及超时不自动处理。不新增数据库字段、HTTP 路由、调用方白名单或云函数配置。

## 运行与验收

- 同版部署主服务、任务执行进程和 Celery Beat。复用 integration 队列、生产公共网关及已选店铺。每五分钟扫描一次。运行身份 walmart-report-readback 仅可对当前店铺调用 report_requests_list。外部协议见 [Get All Report Requests](https://developer.walmart.com/us-marketplace/reference/getrequestsstatus)。
- 按网关收到 429 的 UTC 时间前后十分钟查同一报表类型的所有状态。申请耗时达到九分钟则保留人工核验。最早十五分钟首次查，第二次距原响应至少一小时，两次之间至少十分钟。不会自动重新申请。若供应商要求更长等待期，原限流控制继续生效。
- 只有两次不同关联号的 HTTP 200 且完整空列表才结为 failed。接受直接空数组、仅含 requests、reportRequests、reportRequestList 或 reportRequestStatuses 之一的空数组对象，可附整数 totalCount=0。未取得现场响应样本，首次上线应对照脱敏结果检查格式。空列表是查单证据，仍存在平台延迟可见风险。
- 非空或格式冲突的响应保持 unknown，转人工核对，不按时间近似匹配成功。查单网络异常或非 200 后续再查，最多五次或 24 小时。人工处理和并发任务通过行锁、尝试次数及查单标识隔离。审核查看台账状态、原始 HTTP 码、note 与网关 GET 审计，不记录完整报表或凭据。
- 验收覆盖同一编号重用、查单异常、过期任务、撤销店铺、混合回执及 PostgreSQL 并发争抢。回退时先停新定时任务并排空在途查询，回退同版服务。保留未决记录和审计，不批量解锁。
