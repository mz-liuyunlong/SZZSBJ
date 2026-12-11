# PMC · WFS 建货件走店铺子服务器（C2c）部署与回滚

适用：PMC 待创建货件「确认创建 / 回查 / 取箱唛」的 Walmart 写入。只服务 PMC 建货件，不改公共 Walmart 模块、其他接口和现有同步任务。线路由刘云龙 2026-12-11 确定，HK2612 先行（Rocky 定）。

## 线路

主服务器 → 该店 Token 云函数取短期 Token（复用 `token_client.store_token_invoker`，云函数及其出口限制由底层负责人管理）→ 主服务器 root 已有的 SSH 别名（`wmt-<店>`）把 Token 和一条请求交给子服务器上的执行脚本 → 子服务器请求 Walmart → 一行 JSON 结果回传。

- 主服务器代码：`backend/app/modules/pmc_wfs/store_server.py`（`StoreServerTransport`，作为 `WalmartClient` 的受保护网关，授权、写入台账、调用审计全部沿用 `WalmartGateway`）。
- 子服务器脚本：`backend/app/modules/pmc_wfs/wfs_store_exec.py`（只用 Python 标准库；只认建入库单、按单号查、取箱唛 3 个操作；逐项校验后才联网；Token 只从标准输入读）。安装路径见 `store_server.REMOTE_SCRIPT`。

## 保留的安全机制

- 权限：确认创建要 `action:pmc:wfs-pending-packing:create`；网关按操作权限、店铺范围再授权一次。
- 幂等 / 防重复：确认创建的幂等键、箱子占用唯一约束、写入台账 `create:<单号>`（同一单号第二次写入在发出前被拒）。
- 结果不明：子服务器没有可信答复（SSH 失败、超时、脚本指纹不符、Token 取不到、网络错误）一律按 unknown 记台账，只能按单号回查，回查只有 Walmart 明确「没有」才计次，查询出错不计次、不放箱子。
- 审计：每次调用照常写调用记录（有持久化 outbox）。
- 脚本完整性：每次执行前 `sha256sum` 核对子服务器脚本与本次发布一致，不一致不取 Token。

## 部署要求（按顺序）

1. 底层负责人：HK2612 Token 云函数可被主服务器调用（部署状态与安全配置由底层负责人确认）。
2. 部署AI：在 HK2612 子服务器创建脚本目录（root 所有，0755），放入本次发布的 `wfs_store_exec.py`（root 所有，0644），核对 sha256 与发布一致；`python3 <脚本> --store HK2612 --self-test` 输出 `SELF_TEST`/`PASS`。不需要额外依赖。
3. 刘云龙：主服务器环境变量 `*_WALMART_WFS_ROUTE=store-server`、`*_WALMART_WFS_STORE_HOSTS={"HK2612":"wmt-hk2612"}`，重启后端和 worker。
   - SSH 别名、私钥、known_hosts 都从**后端 / worker 进程的运行用户**的 `~/.ssh` 取（传输层用最小环境：`HOME` 取进程的 HOME、`PATH=/usr/bin:/bin`）。2026-12-11 核查：后端、celery worker、任务中心同步三个服务都以 root 运行，root 有 `wmt-hk2612`。运行用户如有变化，由刘云龙确认。
   - 设变量前，以该运行用户非交互执行：`ssh -o BatchMode=yes -o StrictHostKeyChecking=yes wmt-hk2612 -- sha256sum <store_server.REMOTE_SCRIPT>`，必须直接成功（主机已在 known_hosts、私钥无口令或已在 agent），且输出的 sha256 与本次发布的 `wfs_store_exec.py` 一致。
4. 任务中心登记「WFS 创建结果拉取」并打开定时（见 PRP 5c）。
5. 真实测试前核对请求头：执行脚本发 `WM_SEC.ACCESS_TOKEN`、`WM_SVC.NAME`、`WM_QOS.CORRELATION_ID`、`WM_MARKET`、`Accept`、`Content-Type`。由部署AI对照现有云函数执行器实际发出的请求头确认没有缺项（例如个别接口要求的 `WM_CONSUMER.CHANNEL.TYPE`），有差异先写进上线清单再改。
6. Rocky 书面批准单店真实测试 → `WFS_CREATION_MODE=single`，按上线清单「单店真实测试方案」核对。

## 回滚

- 立即停写：`WFS_CREATION_MODE=off` 或删掉 `*_WALMART_WFS_ROUTE`，重启后端和 worker；页面置灰，已占箱子和已建货件不动，提交中的票等恢复后继续回查。
- 子服务器脚本可留可删（它不会自己运行，没有主服务器下发就不联网）。
- 代码回退：撤回本 PR 即可，不涉及数据库迁移。

## 需要审批的事项

- 生产环境变量设置（第 3 步）：刘云龙。
- 单店真实建货件（第 5 步）：Rocky 书面逐次批准。
