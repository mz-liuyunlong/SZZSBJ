# PMC · WFS 建货件走店铺子服务器（C2c）部署与回滚

适用：PMC 待创建货件「确认创建 / 回查 / 取箱唛」的 Walmart 写入。只服务 PMC 建货件，不改公共 Walmart 模块、其他接口和现有同步任务。线路由刘云龙 2026-12-11 确定，HK2612 先行（Rocky 定）。

## 线路

主服务器 → 该店 Token 云函数取短期 Token（复用 `token_client.store_token_invoker`，云函数及其出口限制由底层负责人管理）→ 主服务器 root 已有的 SSH 别名（`wmt-<店>`）把 Token 和一条请求交给子服务器上的执行脚本 → 子服务器请求 Walmart → 一行 JSON 结果回传。

- 主服务器代码：`backend/app/integrations/walmart/store_server/transport.py`（`StoreServerTransport`，作为 `WalmartClient` 的受保护网关，授权、写入台账、调用审计全部沿用 `WalmartGateway`）；PMC 的 `backend/app/modules/pmc_wfs/store_server.py` 是它的别名（2026-12-12 起）。
- 子服务器脚本：`backend/app/integrations/walmart/store_server/store_exec.py`（只用 Python 标准库；PMC 只用建入库单、按单号查、取箱唛 3 个操作；逐项校验后才联网；Token 只从标准输入读）；PMC 的 `backend/app/modules/pmc_wfs/wfs_store_exec.py` 是它的别名。安装路径见 `transport.REMOTE_SCRIPT`。

## 2026-12-12：线路搬到公共层，和财务共用（方案乙）

- Rocky 定方案乙、刘云龙同意：`StoreServerTransport` 和执行脚本搬到 `backend/app/integrations/walmart/store_server/`（`transport.py`、`store_exec.py`，见该目录 README）。
  `pmc_wfs/store_server.py`、`pmc_wfs/wfs_store_exec.py` 改成模块别名，PMC 的代码、测试、行为都不变；PMC 网关显式传它的 3 个操作。
- 执行脚本加了财务 WFS 费用报表的 5 个只读 / 建报表请求操作（PMC 3 个操作的校验、上限、超时不变）。**子服务器上的目标文件名不变**，只换内容，
  装的是公共的 `store_exec.py`；脚本指纹因此变化，`9080d912…` 那张安装票作废，按新文件重出。
- **发布、回退都要连子服务器脚本一起换**：发布先换脚本、核 sha256、`--self-test` PASS，再重启后端 / worker；回退时把脚本换回旧版。
  否则 PMC 建货件会 `WFS_STORE_EXECUTOR_MISMATCH` 停住。
- **以后改执行脚本要 PMC 代码AI 一起审。**
- SSH 写法（#433，与 `legacy_execution._ssh` 一致）随传输层一起搬到公共层 `transport._ssh`，PMC 的测试 `test_ssh_argv_is_the_same_form_as_the_existing_dispatch` 照旧钉住。

## 只走这一条线路（#424 终审）

- 建货件、按单号查、取箱唛只走店铺子服务器线路。`*_WALMART_WFS_ROUTE` 没设或删掉，就停止建货件：页面置灰写原因，确认创建 503 `WFS_STORE_SERVER_ROUTE_OFF`，不占箱子；不会因为统一 Walmart 通道的协议变量自动换成云函数直接请求 Walmart（代码里已没有那条分支）。
- 线路关掉时已确认但还没发出的票（排队中）：定时任务把它们判失败、箱子放回，原因写明，线路恢复后可点重试；已发出待核实的票不动，线路恢复后继续回查。

## 线路没准备好时不占箱子

不调 Walmart 的就绪检查（`StoreServerTransport.readiness`）：店铺配了子服务器、SSH 连得上、子服务器上的执行脚本存在且与本次发布一致、Token 取得到。

- 确认创建 / 重试 / 补操作：占箱子之前先查，不通过就 503，带具体错误码（`WFS_STORE_SERVER_SSH_FAILED` 连不上、`WFS_STORE_EXECUTOR_MISMATCH` 脚本不在或版本不对、`WFS_STORE_TOKEN_UNAVAILABLE` 取不到 Token、`WFS_STORE_SERVER_NOT_ROUTED` 店铺没配子服务器），不占箱子。
- worker 执行：开始前再查一次，不通过就不发任何请求，排队中的票判失败、箱子马上放回；发建货件请求之前再查一次，不通过同样不发、判失败放回箱子。
- 就绪检查通过后，正式执行时在把请求交给执行脚本之前又失败（再取 Token 失败、脚本指纹不符、SSH 连不上），或执行脚本在联网前明确拒绝（`sent=false`）：一定没发出。统一网关先把台账记成 unknown，PMC 适配层认出这些码（`store_server.NOT_SENT_CODES`）后立即收成 failed，票判失败、箱子放回，可用同一单号重试（#424 复审）。
- 只有请求已交给执行脚本之后才出问题（SSH 中途断开、没有可信答复），才按结果不明处理（见下）。

## 复用已有的子服务器线路（刘云龙 2026-12-12）

- SSH 别名、私钥、known_hosts：直接用主服务器 root 已配好的 `wmt-<店>`（`~/.ssh/config` 里的别名和私钥），不另配。2026-12-12 只读核查：生产没有设置旧采集管线的 `*_WALMART_REMOTE_ROUTES`，子服务器上也没有旧采集脚本（`remote_dispatch` 要求的 run_worker.py）；root→`wmt-hk2612` 可用，另外 7 家目前 host key 校验不过。
- SSH 写法与已有下发 `legacy_execution._ssh` 一致：`ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -- <别名> '<build_ssh_command 拼好的远端命令>'`，有测试逐项比对。不直接调用 `legacy_execution._ssh`，因为它把输出截到 16KB，装不下建货件答复和箱唛 PDF。
- 同日在 HK2612 上用两种写法核对执行脚本指纹，都返回 0、指纹一致（9080d912…）。

## 保留的安全机制

- 权限：确认创建要 `action:pmc:wfs-pending-packing:create`；网关按操作权限、店铺范围再授权一次。
- 幂等 / 防重复：确认创建的幂等键、箱子占用唯一约束、写入台账 `create:<单号>`（同一单号第二次写入在发出前被拒）。
- 结果不明：就绪检查通过后，请求交给子服务器却没有可信答复（SSH 中途失败、超时、网络错误）按 unknown 记台账，只能按单号回查，回查只有 Walmart 明确「没有」才计次，查询出错不计次、不放箱子。
- 审计：每次调用照常写调用记录（有持久化 outbox）。
- 脚本完整性：每次执行前 `sha256sum` 核对子服务器脚本与本次发布一致，不一致不取 Token。

## 部署要求（按顺序）

1. 底层负责人：HK2612 Token 云函数可被主服务器调用（部署状态与安全配置由底层负责人确认）。
2. 部署AI：在 HK2612 子服务器创建脚本目录（root 所有，0755），放入本次发布的 `wfs_store_exec.py`（root 所有，0644），核对 sha256 与发布一致；`python3 <脚本> --store HK2612 --self-test` 输出 `SELF_TEST`/`PASS`。不需要额外依赖。
3. 刘云龙：主服务器环境变量 `*_WALMART_WFS_ROUTE=store-server`、`*_WALMART_WFS_STORE_HOSTS={"HK2612":"wmt-hk2612"}`，重启后端和 worker。
   - SSH 别名、私钥、known_hosts 都从**后端 / worker 进程的运行用户**的 `~/.ssh` 取（传输层用最小环境：`HOME` 取进程的 HOME、`PATH=/usr/bin:/bin`）。2026-12-11 核查：后端、celery worker、任务中心同步三个服务都以 root 运行，root 有 `wmt-hk2612`。运行用户如有变化，由刘云龙确认。
   - 设变量前，以该运行用户非交互执行：`ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -- wmt-hk2612 "sha256sum <store_server.REMOTE_SCRIPT>"`（与后端实际发出的写法相同），必须直接成功（主机已在 known_hosts、私钥无口令或已在 agent），且输出的 sha256 与本次发布的 `wfs_store_exec.py` 一致。
4. 任务中心登记「WFS 创建结果拉取」并打开定时（见 PRP 5c）。
5. 真实测试前核对请求头：执行脚本发 `WM_SEC.ACCESS_TOKEN`、`WM_SVC.NAME`、`WM_QOS.CORRELATION_ID`、`WM_MARKET`、`Accept`、`Content-Type`。由部署AI对照现有云函数执行器实际发出的请求头确认没有缺项（例如个别接口要求的 `WM_CONSUMER.CHANNEL.TYPE`），有差异先写进上线清单再改。
6. Rocky 书面批准单店真实测试 → `WFS_CREATION_MODE=single`，按上线清单「单店真实测试方案」核对。

## 回滚

- 立即停写：`WFS_CREATION_MODE=off` 或删掉 `*_WALMART_WFS_ROUTE`，重启后端和 worker；页面置灰，不会换成别的线路；已建货件不动，排队中没发出的票判失败、箱子放回，已发出待核实的票等恢复后继续回查。
- 子服务器脚本可留可删（它不会自己运行，没有主服务器下发就不联网）。
- 代码回退：撤回本 PR 即可，不涉及数据库迁移。

## 需要审批的事项

- 生产环境变量设置（第 3 步）：刘云龙。
- 单店真实建货件（第 5 步）：Rocky 书面逐次批准。
