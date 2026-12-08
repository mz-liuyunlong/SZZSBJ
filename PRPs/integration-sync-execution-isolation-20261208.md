# PRP — 任务中心执行队列隔离与投递治理（2026-12-08）

## Goal / Why
生产 12-05、12-07 成本流水长期排队；12-08 财务重算连续占用共享 integration Worker，其他接口积压。现有独立调度与旧任务优先投递已落地，本次修复执行资源共享和积压时反复投递。具体历史任务各阶段等待原因仍以生产事件为准。

## Scope
- 保持 integration-control 既有开关；新增默认关闭的 INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED，开启后仅 integration_sync.execute_sync_run 路由到 integration-sync，专用并发 1 Worker。
- 开启后使用 PostgreSQL 事务级 advisory lock 串行化投递预约；已有运行或尚未过期的预约时不继续投递；从可执行的持久化 queued 记录按创建时间选择最旧任务。手动触发也遵守同一预约入口。
- 保留现有 600 秒消息有效期和预约恢复规则、各 handler 的执行时限和租约。消息过期不等于业务任务过期；仅在同配置、同账号、同接口的新成功 WFS 成本流水任务完整覆盖旧窗口且有完整成功计数时，取消从未执行的旧定时任务，并记录覆盖任务 ID。其他接口、人工补数据、重试、部分覆盖或有历史执行证据的任务一律保留。
- 财务重算留在原队列，由财务负责人另行实现正式暂停/独立队列、并发限制和数据版本防覆盖。不修改结算、ODS、计算公式、权限、前端、通知、AI、Listing 自动化。任务历史窗口不能由公共层盲目过期或合并。
- 本次无新 API、字段、数据源、DDL 或迁移。既有 gov_integration_sync_runs、gov_integration_sync_run_events、gov_integration_sync_locks 保持权威；不读取旧系统。页面/权限/业务接口不变。

## Implementation / validation
- celery_app.py：专用队列 opt-in 注册、精确路由。
- integration_sync/tasks.py：显式投递使用统一队列选择，保持默认兼容。
- integration_sync/repository.py：仅 opt-in 路径增加全局预约互斥、容量及公平选择，不改变业务 handler 认领；execution.py 在 Worker 认领行锁内再次核验覆盖证据，取消状态与审计同事务提交。
- 单元测试：开关默认兼容、队列路由、容量繁忙、预约锁争抢、旧任务优先、成功与过期后恢复；真实 PostgreSQL 双会话竞争、WFS 完整/部分覆盖、人工补录与 Worker 取消保护、真实 Redis 消息过期后重新投递、发布失败恢复测试已加入现有 Domestic chain PostgreSQL CI 文件；必须在最新 SHA 实际执行且无跳过。
- 全量 ci-preflight.sh all 与最新 SHA CI 必须通过后方可转 Ready。当前连接器环境无法克隆私库，预检未运行；不得声称通过。

## Release / rollback
默认关闭兼容旧部署。部署前与财务负责人确认正式暂停保护；不可因重启原 Worker 恢复财务重算。禁止清 Redis。停止旧发布者，核对旧 integration 上的同步消息和运行中的任务；必须安全消化旧消息/等待其过期并保留 DB queued 记录。所有生产者和消费者使用同一开关；先启动并核验 integration-sync 专用并发 1 消费者，然后统一启用路由。不得同时让旧、新队列执行历史同步消息。核对控制调度、真实同步成功、队列深度、未完成任务及财务状态。回滚同样先停止新投递、安全交接运行和旧消息，关闭开关恢复原路由；不可清队列、重置任务或解除财务暂停。部署另行授权。

## Acceptance
旧 Worker 被长财务任务占用时，专用同步 Worker 仍执行；多个发布者最多形成一个有效预约；运行中不反复投递；预约过期可恢复；最旧可执行任务先被选中；手工历史补录不被误取消。单 Worker 内长接口仍可能影响其他接口，后续按真实耗时评估分段执行/受控并发，不在本 PR 盲目扩大并发。历史版本防覆盖由各业务 handler 保证；本 PR 不声称修复 ODS 覆盖。

### 上线交接核验清单（生产操作另行授权）

1. 核对 main SHA、最新 CI、无迁移；确认当前生产临时 finance pause guard / emergency Worker 状态，必须先有经过验证的正式暂停保护，不能直接重启旧 Worker。保留旧服务配置、环境文件及队列清单。
2. 专用 Worker 使用同一 release、同一生产 broker/DB、与原 Worker 相同的运行身份和受控环境，单独 systemd unit，命令为 `celery -A app.celery_app:celery_app worker --queues=integration-sync --concurrency=1 --prefetch-multiplier=1 --hostname=sync-execution@%h`。必须在该 Worker 自己的环境开启 INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED=1；原 Worker 暂不消费新队列。禁止复制或打印密钥。
3. 暂停旧调度发布路径和手工发布入口，等待正在执行的同步安全结束；对旧 integration 队列的同步消息按任务 ID、到期时间和 DB 状态核对，不能清空 Redis。无法安全交接则停止发布、保留数据库任务并中止切换。财务、通知、AI 队列及其已有消息不动。
4. 专用 Worker 启动后，用 Celery inspect ping / active_queues 核验只消费 integration-sync；控制 Worker 仍只消费 integration-control。所有发布者统一开启 execution queue flag，恢复发布前确认旧消息不会与新执行路径并发；Beat 保持已有控制队列开关。不得启动 Listing 自动化。
5. 在授权的现有接口任务上检查 queued→running→succeeded、租约释放、预约事件、真实写入量与队列深度；确认财务暂停仍生效、其他队列不变。观察连续两个调度周期；出现失败、重复运行、跨队列消费或财务意外恢复时立即停止新发布并执行安全回滚。
6. 回滚先停止新发布、等待新 Worker 安全结束、核验剩余新消息及 DB 状态、停止新 Worker，再统一恢复旧发布路由。绝不直接删除旧消息、业务记录、重置 running 或解除财务暂停。

CI 通过是代码验收，不是生产切换成功证明。发布负责人应在部署记录逐项标明 PASS/FAIL/NOT RUN。
