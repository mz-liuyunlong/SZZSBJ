# 同步任务独立调度 Worker：#400 强制发布验收

项目负责人于 2026-12-07 确认：#400 首次正式部署必须启用独立调度队列，不能仅合入代码而继续沿用共享调度 Worker。
本文件是待执行的发布 SOP，不是生产执行记录。没有授权自动登录、部署、重启或改写生产数据。
已有发布流程、生产服务实际路径、运行用户、环境文件及 broker 拓扑必须在发版前由部署负责人核实；仓库当前不包含生产 systemd 配置，禁止猜测路径或复制密钥。

## 1. 发布门禁

- #400 通过完整 CI、代码复审和隔离 PostgreSQL 生命周期验收；批准合并后只部署包含该合并的最新 main release。
- 核实现有 API、worker、beat 运行版本、实际服务解释器、运行身份、工作目录及环境文件来源；不输出环境变量值、broker URL、数据库连接串或凭证。
- 核实 Celery 为 prefork 执行池，现有任务优雅停止窗口、剩余资源、单一 Beat 实例、worker 现有显式队列绑定以及旧 scheduler tick 的消费情况。不得通过强杀活跃任务消除卡死；若不能安全排空或完成版本切换，停止发布。
- 备份即将变更的 unit/drop-in 文件及上一 release 的切换方法；原有 notifications、ai-keyword、media、operation-logs 与 integration 队列绑定保持不变。不得开启 Listing 自动化、清理 Redis、执行未授权迁移或改写历史业务数据。
- 本次没有新增数据库表；此 SOP 不改变业务配置及既有定时 cron。

## 2. 新服务配置（部署负责人按实际路径填充后审核）

新增专用 systemd 服务名建议为 `integration-sync-control.service`。以下为模板，尖括号字段必须替换为已核实的现有 release 信息，不是可直接安装的生产 unit：

```ini
[Unit]
Description=Integration scheduler control worker
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=<existing-service-user>
WorkingDirectory=<new-release-backend-directory>
EnvironmentFile=<existing-runtime-environment-file>
EnvironmentFile=<private-control-worker-env-file>
ExecStart=<new-release-backend-python> -m celery -A app.celery_app:celery_app worker --queues=integration-control --pool=prefork --concurrency=1 --hostname=sync-control@%H --loglevel=INFO
Restart=on-failure
RestartSec=5
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
```

专用环境文件只增加 `INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED=1`，不复制 secret。它必须在共享环境文件之后加载；环境文件权限沿用生产安全标准。Worker 启动时仅消费 `integration-control`，并发 1，不启动内嵌 Beat。
保留原有业务 Worker 的队列与启动参数。先给专用 Worker 单独启用开关，原 Beat 仍按旧路径运行；禁止先切换 Beat 再创建消费者。不得在生产使用 uv run 安装或同步依赖。

## 3. 启动、只读消费者验证及切换

经发布审批后，由部署负责人安装已审核的 unit、daemon-reload 并 enable --now 专用 Worker。检查 systemd active、enabled、MainPID 和本次 release 一致。
在同一 release、同一授权运行身份及同一 broker 环境下，使用实际服务 Python 解释器执行下列只读探针。通过受保护方式载入环境，不直接 cat 环境文件，也不在 shell history 输入密钥。
`SYNC_CONTROL_NODE` 设为实际精确的 worker 节点名（例如 systemd %H 展开的 sync-control@主机名）；不得仅凭 systemd active 就切换。

```python
import os

from app.celery_app import INTEGRATION_CONTROL_QUEUE, celery_app

node = os.environ["SYNC_CONTROL_NODE"]
inspector = celery_app.control.inspect(destination=[node], timeout=5.0)
ping = inspector.ping() or {}
queues = inspector.active_queues() or {}
registered = inspector.registered() or {}
assert ping.get(node, {}).get("ok") == "pong", "CONTROL_PING_FAILED"
assert {q["name"] for q in queues.get(node, [])} == {
    INTEGRATION_CONTROL_QUEUE
}, "CONTROL_QUEUE_BINDING_FAILED"
assert "integration_sync.scheduler_tick" in registered.get(node, []), "SCHEDULER_NOT_REGISTERED"
print("SYNC_CONTROL_WORKER_READY=YES")
```

此外，对旧业务 Worker 执行同样的定向 active_queues 只读核对：与发版前队列集合相同，未消费 integration-control。若探针失败，不得切换。禁止用手动执行真实同步任务、purge、flushdb 作为健康探针。

只有上述检查全部通过后，才给现有唯一 Beat 的独立环境配置增加 `INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED=1`，并按批准的 release 切换流程重启 Beat。环境变量不得全局启用或覆盖其他 Worker 的参数。核对新 Beat 的实际加载配置：只有 `integration-sync-scheduler` 的 options.queue/routing_key 改成 integration-control，interval 仍为 60 秒，其余调度不变。生产部署时记录实际配置来源、unit 名称及结果，不记录密钥。

## 4. 发布后验收（必须全通过）

- 专用 Worker active/enabled、精确 ping 成功、队列绑定仅 integration-control、任务注册正确；业务 Worker 原队列保持原状。
- Beat 实际配置指向 integration-control；仅存在一个 Beat。检查新版本的 control worker 日志，观察至少连续两个 scheduler_tick 成功（真实定时消息，非人工投递）；确认旧业务 Worker 不再收到新发布的 scheduler tick，区分切换前的滞留消息。
- 调度任务实际成功、数据库及 broker 访问无异常。只读核对任务中心运行记录，确认合资格旧 queued 任务有合理补派进展、没有调度错误，Walmart SEM、领星、WooCommerce 和飞书仍可正常调度；无自然到期任务时记录未验证项，不擅自触发真实业务同步。
- 检查专用 Worker 日志、错误及资源使用；必要时由部署负责人观察正常任务窗口，确认无队列积压异常。
- 发布记录必须包含 release SHA、CI 结果、服务状态、consumer 检查、Beat 路由检查、两个成功 tick 的时间、回滚准备和未验证项。
- 未满足以上门禁，不得宣布 #400 发布验收完成；不允许把独立 Worker 当成以后再做的可选项。

## 5. 切换失败或回滚

切换前失败：不改变现有 Beat 路由；处理专用 Worker 的错误后重新验证。
切换后失败：按已审批的回滚流程先恢复 Beat 的旧路由配置，再重启唯一 Beat 并核对旧 integration 路由和原业务消费者，确保调度恢复；保留专用消费者至其在途工作安全完成，避免双 Beat 和未知任务中断。专用 Worker 停用必须确认没有活跃调度任务且不再收到新消息。不得清空 broker 或强制篡改 running 记录。紧急恢复共享调度仅是回滚，不满足本次最终交付，修复后必须重新启用独立调度并验收。

## 6. 旧版本无租约任务处理

新版本仅自动回收有过期租约或有持久 worker-start 事件且缺失租约的异常运行，保留原 ProductList 历史回收规则。旧版采购、国内仓、飞书可能没有这类证据；不能只按任务年龄将其判失败。发布前以只读查询列出旧 running 无租约记录及其分步状态，核对现有 worker active/reserved、独立补数进程、运行日志及已提交数据；记录明确的 run ID、负责人和停止证据。未能证明旧任务停止的，禁止修复该记录。任何一次性生产状态修复需单独审核、限定 run ID、保留审计及已成功分步，禁止批量盲改。发布验收须明确记录遗留任务是否已经处置，或由负责人接受未解决的阻塞。
