# 分服务发布手册

默认维持原五容器模式。生产站点需另行审批安装、演练及启用，不能直接覆盖当前站点发布脚本。仅使用本模型启动的站点可进入七容器流程。主机有独立运行脚本时先盘点并安排暂停与恢复，禁止把业务库 queued 记录视为运行中或清除队列。

## 首次迁移

1. 固定基线版本和已审批目标。记录所有容器 ID、镜像 ID、启动时间、队列、任务租约、策略登记、静态目录和服务开关。保留原运行配置、镜像和可回退版本。提前设定异常告警和维护责任人。
2. 叠加 compose.production.yml、compose.split.yml 和已审站点覆盖，启用 beat profile。Compose 要支持 !override。为 sync-lingxing 和 sync-walmart 各准备最小权限的独立运行配置。首次升级先在五容器配置下安装兼容版本，保持 SYNC_SPLIT=0。暂停旧生产者派发，等待旧消费者完成在途工作，确认旧同步队列无滞留的跨来源消息。使用七容器配置和 SYNC_SPLIT=1 先启动三个单并发消费者，再启动控制、API 和调度等生产者，核对开关及订阅。新队列只在拆分模式下声明，禁止用旧模式抢先启动新消费者。严禁同时运行两个 Beat。
3. 核对 verify_queues.py 的节点顺序为普通、综合、控制、领星、沃尔玛。执行位分别为 1。各同步来源按登记 provider 路由，综合含 internal、Shopify、WooCommerce、飞书。广告进度任务归领星。现有普通队列里的专用任务仍在原 Worker，审查服务影响时也须计入。
4. 受信发布机在 /var/lib/release-control/services.json 记录 services 下七个服务的 image（szzsbj-backend:完整SHA），x-images 下各实际镜像 ID，x-release 为最近已确认的后端发布，x-static 指向实际静态目录所在提交，x-policy 指向独立策略登记提交。该文件必须最后叠加到日常 Compose 启动命令。候选构建仅用基础配置和目标标签。锁定根目录权限，服务进程不可写。不得仅靠环境变量开启拆分而不创建消费者。
5. 回退时先恢复旧路由，保留新队列消费者至所有已发消息执行完毕或按原租约机制恢复。核对未派发记录、业务效果、队列和唯一 Beat，方可撤离新服务，恢复原综合并发及部署记录。

## 分服务权限与应用预检

准备和正式切换前，发布工具用受影响服务的环境启动一次性 Python 进程，不启动候选 Worker 或第二个 Beat。运行中服务、候选镜像和切换后服务都要能加载应用配置。同步 Worker 另执行只读的 `SELECT 1`。探针只返回规定的四个开关，错误只报告服务及阶段。

| 服务 | 沃尔玛文件暂存授权 |
| --- | --- |
| API、普通 Worker、综合同步、调度控制、沃尔玛同步 | 必须为 1 |
| Beat、领星同步 | 缺省或 0，禁止为 1 |

七容器模式必须启用独立执行与控制队列。按 provider 验证六种来源的路由。沃尔玛 Worker 禁止带入领星应用密钥或商品列表执行授权。不能用扩大权限修复预检失败。原 WFS 开关冲突检查保持不变。

在 `prepare` 或 `deploy` 预检失败时，修正对应服务配置、重新准备并复核。此时未暂停接单。若已换镜像，切换后检查失败会触发受影响服务回退并复验。保留清单、配置摘要和独立审批要求。安装时须带上同版本 `service_probe.py`，不要混用旧清单。

## 日常切换

沿用 release.py 的 plan、prepare、deploy、verify 和独立授权。受信 /etc/release-control/impact/<目标完整 SHA>.json 必须精确指定 base、target、compatible=true 和 files。files 用变更文件全路径映射到全部受影响服务名数组。先审核调用方、任务兼容、共享依赖和原有热修复。示例仅说明格式，不构成授权。

    {"base":"<上次后端版本>","target":"<目标>","compatible":true,"files":{"backend/app/modules/example/router.py":["api"]}}

分服务路径只接受已审核的纯后端业务修改。缺文件、标记漂移、共享配置、跨层、迁移或网关变动均停下专项审核，不退回旧脚本全栈切换。普通 API 切换仍有单实例重启间隙。检查完整版本链、各实例镜像、健康及未受影响实例的启动时间。两轮自然调度后复验任务及入口。

站点命令需支持基于分服务清单的 baseline、preflight、candidate、snapshot、backup-release、health、registered 和 schema。worker_drain.py 仅暂停指定消费者接单，等待 active、reserved、scheduled 清空，超时恢复订阅。替换成功由新消费者自动订阅。失败自动回到原镜像，原镜像不可用或发布器被强制中断时暂停重复切换，核实日志后用 resume 调用 scoped-restore 按清单恢复。单独保留原审批和回退门禁。站点未实现上述命令时不可启用。
