# Ubuntu Docker 部署

测试环境和生产环境的 API、Celery Worker、Beat 使用同一个后端代码镜像。普通 Worker、同步执行 Worker、同步控制 Worker 的子进程数分别为 1、3、1，同步调度容量为 3。前端用 Node 24 构建，宿主 Nginx 提供静态文件。生产 PostgreSQL、Redis、Walmart 发布器和独立审批服务沿用各自的运行身份和数据。

## Worker 探活与切换判据

新镜像包含独立的 `app/worker_health.py`，必须与两套 Compose 同步升级。探针从容器环境读取 broker，按实际主机名定向请求本节点，等待 5 秒，只接受对应节点的 pong。首次启动宽限 120 秒，正常间隔 60 秒，单次上限 25 秒，连续 3 次失败标记异常。冷启动期可能先出现无响应，进入健康状态后再观察至少两轮。Docker 标记 unhealthy 不会自动触发 unless-stopped 重启。检查时只记录状态、耗时、退出码，禁止输出容器环境和连接串。

生产核验必须按普通、同步执行、同步控制的顺序传入三台当前容器的实际节点名。脚本拒绝额外应答者、漏订阅、错分队列或 1/3/1 进程数不符。无响应的旧进程仍需从宿主机停服记录和 Redis 在途任务单独核对。探活不覆盖业务任务成功率。失败时保持入口和 Beat 关闭，排查后复验或执行下方回退流程。

## AI 关键词恢复调度

`SZZSBJ_AI_KEYWORD_RECOVERY_ENABLED` 默认关闭。只有 Beat 的环境值为 `1`、`true`、`yes` 或 `on`（忽略大小写和首尾空格）时，才每 60 秒投递一次 `ai_runtime.recover_keyword_jobs`。关闭后不会自动重派排队任务或处理过期租约，手动创建和重试仍投递到 `ai-keyword`，保留消费者。开关不清理已有消息。

首次切换保持关闭。需要恢复时先确认消费者、积压和数据库任务状态，在 `celery-beat.env` 设置为 `1`，仅重建唯一 Beat。关闭时移除该变量或设为 `0`，同样重建 Beat。观察两个周期，核对恢复任务日志、同步与通知调度。247 的常驻 Beat 保持关闭，开关测试使用隔离 broker。

## 构建

从已审核的提交导出构建输入。下例在仓库根目录执行，`NEW` 为完整提交号。生产从已审核的 main 构建。Walmart 业务只用公共网关 V3。应用容器不安装 SSH 客户端，不挂载店铺私钥、别名或远端脚本。主机运维、发布及备份 SSH 保持独立。构建产物不含私钥。每次记录两个镜像 ID；镜像验收、迁移和上线使用同一已构建业务镜像。

```bash
set -euo pipefail
test "$(git rev-parse --verify "$NEW^{commit}")" = "$NEW"
build_dir=$(mktemp -d)
git archive "$NEW" backend/app backend/alembic backend/alembic.ini backend/Dockerfile \
    backend/Dockerfile.runtime backend/pyproject.toml backend/uv.lock \
    backend/scripts/__init__.py backend/scripts/import_after_sales_refund_items.py \
    infra/deploy/build-images.sh | tar -x -C "$build_dir"
IMAGE_TAG="$NEW" bash "$build_dir/infra/deploy/build-images.sh"
docker run --rm --network none "szzsbj-backend:$NEW" python -c \
    'import app.main, app.celery_app, app.modules.integration_sync.data_pages_business_rules_v4'
docker run --rm --network none "szzsbj-backend:$NEW" alembic heads
```

环境镜像按 Dockerfile、依赖声明、锁文件复用。Python 与 uv 镜像在 Dockerfile.runtime 中固定 OCI 索引 digest。升级时用 docker buildx imagetools inspect 核对新版本及目标平台，再更新 digest、重建环境镜像并复验。代码构建上下文仅包含应用 Python 模块、三份运行数据、两份运行脚本及 Alembic。镜像之外的部署记录、凭据和宿主文件单独管理。使用 current 软链接的测试站点在干净发布检出执行 `bash frontend/build.sh build`，验收后用 `bash frontend/build.sh publish` 切换静态版本，保留旧静态目录。build 在该 Git worktree 的私有目录记录完整 SHA 和文件清单摘要，开始新构建时使旧记录失效。publish 会校验将要激活的副本。检出、构建记录或 dist 不匹配时，重新构建并验收。

## 247 测试环境

现用 Compose 项目为 `szzsbj`，基础文件为 `infra/deploy/docker-compose.yml`。以实际容器标签为准，读取当前 release 的配置清单后，继承站点归档卷、外部服务隔离和 release.env；不要用裸模板替换现有栈。管理员维护分服务 env。仅向授权人员展示环境变量名。

```bash
docker inspect szzsbj-api-1 --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'
```

2026-12-22 验收的入口为 `/opt/szzsbj/state/staging-1cfa80f037e6/compose.sh`。该入口固定旧版本，适用于该版本的状态检查。下次发布须核对目标代码与测试机上四路财务集成快照的差异；新 release 使用新镜像标签并保留原站点覆盖文件。设 `SYNC_CAPACITY=3`、Beat 关闭，等 active、reserved、scheduled 和待消费队列清空，再更新 API 和三个 Worker。测试模板的普通队列默认包括 integration、media、operation-logs、notifications、ai-keyword。变更消费者前检查新增队列的积压及出站隔离。使用当前 release 的 compose.sh exec -T api python - < infra/deploy/verify_queues.py 验证同一 broker 的所有声明队列有消费者，再按 Celery stats、registered 核对各节点及并发。复查结算利润样本与登录态权限。

## 生产分级入口

按[部署规则](../../docs/DEPLOYMENT_RULES.md)分别传入线上后端、线上前端、目标 main 的完整 SHA，运行 `python3 -B infra/deploy/release_tier.py "$BACKEND" "$FRONTEND" "$NEW"`。纯前端走该文档中的固定目录发布器，完成后结束，不执行下文。固定目录生产站点不使用测试站点的 current 软链接命令。

## 数据库备份入口

沿用定时备份。普通发版、网关策略调整及仅新增表、字段或索引不执行额外数据库导出。按[数据库备份分级](../../docs/DEPLOYMENT_RULES.md#数据库仅破坏性变更加备)传入附带数据操作。以 backup-if-needed.sh 替换历史发布包的固定备份命令及备份表数校验，禁止直接复用旧版无条件导出脚本。审批、网关策略和配置留档仍独立执行。

## 生产首次切换及后端发版

使用 `infra/deploy/compose.production.yml`，项目名固定为 `szzsbj-production`。发布账号在生产 Linux 主机使用本机 Docker daemon。宿主网络使应用可以沿用现网回环地址，API 仅监听回环；业务容器复用原 broker、控制 Redis 和文件暂存 Redis。按服务准备 `api.env`、`celery-worker.env`、`integration-sync.env`、`integration-sync-control.env`、`celery-beat.env`，核对原 unit 的全部有效配置。发布器和独立审批端的身份不得授予业务容器或 Docker 权限。

1. 记录现网各组件 SHA、前端指针、启动参数、队列消费者和在途任务，列出到目标 main 的差异。核对已有定时备份状态、Redis、审计 outbox、归档、媒体历史、Beat 状态及权限的备份和恢复证据。建好对应目录，验证容器 UID 10001 的读写和历史文件回读。检查各服务额外依赖的目录或本地证书；如有，准备站点只读挂载或独立持久卷。保留旧 unit 定义供发布器校验和首次切换回退。停服前核实现场选用的 POLICY_STAGE 及其停服判据。首次从旧 systemd 切换时，先核对并处理旧普通 Worker 遗留的 `notifications` 队列积压：2026-12-22 实测旧 systemd 普通 Worker 的 `--queues` 不含 `notifications`，该队列积压 82,803 条 `business_connectors.notification_tick`（每分钟一条的空 tick）。起新普通 Worker 前，用 `BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED=false` 的停发模式消费清空这些积压，再恢复正常发送开关；未清空前不得直接起新 Worker。
2. 在仅发布人员可读的 `RELEASE_ENV` 文件设置 `IMAGE_TAG`、`API_PORT`（现网 Nginx upstream）、`RUNTIME_ENV_DIR`、`MEDIA_STORAGE_ROOT`、`WALMART_ARCHIVE_ROOT`、`WALMART_OUTBOX_ROOT`、`BEAT_STATE_DIR` 和 `GENERAL_QUEUES`（必须显式包含通知队列 `notifications`；当前普通 Worker 的完整取值为 `integration,media,operation-logs,notifications,ai-keyword`，不得沿用旧 systemd 普通 Worker 的 `integration,media,operation-logs`）。现场确认所有启用队列有消费者，包括 notifications 和 ai-keyword。普通 Worker 只承接已授权给它的队列，两个专用队列各有自己的 Worker。确认 env 中数据库及各类 Redis 指向正确实例。若启用站点覆盖，在下列 `prod` 命令追加对应的 `-f`，并核对合并结果。保持发布锁覆盖整个窗口，禁止并行切换。
3. 运行下列预览。策略发布器使用目标版本的宿主机虚拟环境、独立审批代码和已审核规则。核对审批端与业务端均启用文件暂存、目标注册表、各活跃店铺差异清单及 `RELEASE_POLICY_PREFLIGHT=PASS`。操作身份、现网两个固定入口与预期回执见 [网关发布手册](../../docs/runbooks/walmart-v3-read-approval.md)。

   ```bash
   set -euo pipefail
   prod() { docker --host unix:///var/run/docker.sock compose -p szzsbj-production \
       --env-file "$RELEASE_ENV" -f infra/deploy/compose.production.yml "$@"; }
   prod --profile beat config -q
   test "$(prod config --images | sort -u)" = "szzsbj-backend:$NEW"
   for svc in api celery-worker integration-sync integration-sync-control celery-beat; do
       prod --profile beat run --rm --no-deps -T --entrypoint python "$svc" -c \
           'import os, sys; sys.exit(0 if os.getenv("CELERY_BROKER_URL", "").strip() else "CELERY_BROKER_URL missing")'
   done
   bash infra/deploy/production-policy.sh preview "$NEW"
   ```

4. 获授权后先停唯一 Beat，保持入口可用，排空 broker 的 active/reserved/scheduled、业务队列与独立审批队列。排空超时则核实兼容性并恢复原调度。排空后暂停入口，立即复核队列和财务基线，若有新增任务则中止切换并按兼容性检查恢复。确认稳定后再停 Worker、API 和审批服务。首次切换对旧业务 unit（含 2026-12-22 应急新增的 `szzsbj-notification-worker.service`）执行 stop、disable，并停用其他保活入口；保留 unit 文件，禁止 mask 或删除。仓库版发布器对所列 unit 逐个要求 LoadState=loaded、ActiveState=inactive、SubState=dead 且 MainPID、ControlPID 均为 0。独立审批端按自己的恢复流程重新启动。已容器化的版本使用 `prod --profile beat stop`。复核旧 unit、审批端和 Docker 容器均停止。在变更前运行 `bash infra/deploy/backup-if-needed.sh "$BACKEND" "$FRONTEND" "$NEW" --data-change "$DATA_CHANGE" || exit 1`。仅破坏性变更调用已审核的范围备份程序。仅当目标有迁移且本次获授权时，用已构建镜像执行 Alembic，核对 current 与目标 head。保持 Redis 运行。
5. 通过下列入口同步策略，核对 `RELEASE_POLICY_STAGE=SUCCESS`。随后以原独立身份启动同版审批服务，核对 `--follow-deployment`、状态与重启次数。确认稳定后才启动业务容器并复验。

   ```bash
   bash infra/deploy/production-policy.sh apply "$NEW"
   # 此处完成独立审批服务的启动与稳定性检查。
   prod up -d --no-build --wait --wait-timeout 420 api celery-worker integration-sync integration-sync-control
   nodes=()
   for svc in celery-worker integration-sync integration-sync-control; do
       host=$(prod exec -T "$svc" python -c 'import socket; print(socket.gethostname())' </dev/null)
       test -n "$host"
       nodes+=("$svc@$host")
   done
   prod exec -T api python - "${nodes[@]}" < infra/deploy/verify_queues.py
   bash infra/deploy/production-policy.sh verify "$NEW"
   ```

6. 核对复验回执的 TARGET、STATUS=UNCHANGED、STORES 等于已审核活跃店铺数、CHANGED_STORES=0；现网独立入口还须核对 PREVIOUS。普通发布跳过外部回验。仅网关手册规定的网关专项变更逐店验库存、结算日期、大文件回读（每店三项）。复查每个节点的实际队列、进程数和注册任务，以及历史原件、审计积压、财务权限和对平。切换前端并检查深链。验收通过后按原授权恢复入口及唯一 Beat（`prod --profile beat up -d --no-deps celery-beat`），观察至少两个自然调度周期。记录 SHA、镜像 ID、业务回执和未验证项。

**中断与回退。** 策略同步前失败，保持入口暂停，核实旧版本仍兼容库结构，停止新容器后才恢复旧服务、原 Beat 状态和静态版本。策略已写入或回执不明时保持停派，按原 SHA 核实登记状态；按网关手册修复同版或用审核后的还原提交前向发布。保留原队列、控制键、审计、迁移和文件卷。回退演练应验证旧 broker 中每笔任务的归属和历史文件回读。
