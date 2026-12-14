# 店铺子服务器线路（公共层）

刘云龙定的线路：主服务器不直接请求 Walmart，只取短期 Token、下发一条请求、收结果；实际请求由**该店子服务器**发起（固定出口，店铺 IP 隔离）。

```
主服务器 ──取短期 Token──▶ 该店 Token 云函数（token_client.store_token_invoker）
主服务器 ──SSH（wmt-<店> 别名），Token + 一条请求走标准输入──▶ 子服务器 python3 wfs_store_exec.py --store <店>
子服务器 ──HTTPS──▶ marketplace.walmartapis.com
子服务器 ──一行 JSON──▶ 主服务器
```

## 谁在用

| 调用方 | 操作（`operations`，构造时必填） | 网关组装 |
|---|---|---|
| PMC · WFS 建货件（#424） | `wfs_inbound_shipment_create`、`inbound_shipments`、`wfs_shipment_label`（`transport.OPERATIONS`） | `app/modules/pmc_wfs/gateway.py` |
| 财务 · WFS 费用报表（2026-12-12） | `report_requests_list`、`report_request_create`、`report_request_status_get`、`report_download`、`review_accelerator_items`（`transport.REPORT_OPERATIONS`） | `app/modules/wfs_fees/report_sync/store_route.py` |

两边都套 `WalmartGateway`：授权、调用审计、契约校验（`reviewed_registry`）照旧。没有回落到云函数直连的分支。

## 文件

- `transport.py`：`StoreServerTransport`（`ProtectedGateway`）、就绪检查 `readiness`、`NOT_SENT_CODES`。`app.modules.pmc_wfs.store_server` 是它的别名。
- `store_exec.py`：子服务器执行脚本。**只用 Python 标准库、单文件、不 import app**。装到子服务器的目标文件名是
  `/opt/szzsbj/walmart/wfs_exec/wfs_store_exec.py`（root 所有、0644）。`app.modules.pmc_wfs.wfs_store_exec` 是它的别名。

## 规矩（PMC 代码AI 条件 C1～C7）

- **改 `store_exec.py` 要 PMC 代码AI 一起审。** 主服务器每次执行前核对子服务器脚本的 sha256（`script_sha256()` 读本目录 `store_exec.py`），
  版本一变，子服务器换脚本之前 PMC 建货件会 `WFS_STORE_EXECUTOR_MISMATCH` 停住。
- **发布**：先把新 `store_exec.py` 放到每一台已配子服务器上、核 sha256、`--self-test` PASS，再重启后端 / worker。
- **回退**：后端回退到旧版本时，子服务器脚本也换回旧版（2026-12-12 之前是 `9080d912…`），先换脚本再重启。
- `NOT_SENT_CODES` 只放「一定没发出」的码（交出请求前的 4 个就绪码 + 操作不允许 + 脚本 `sent=false` 的拒绝码）。
  报表下载出错（`WFS_EXEC_DOWNLOAD_*`）都是 `sent=true`，**不进这个集合**——否则 PMC 会把可能已发出的写操作当没发、可能重复建货件。
- PMC 3 个操作的上限和超时不变：JSON 1MB、PDF 4MB、错误体 64KB、HTTP 60 秒、SSH 120 秒、指纹核对 30 秒、查询参数白名单。
  财务操作：HTTP 45 秒、ZIP 3.5MB，SSH 超时由财务按操作传（`op_timeouts`）。
- 公共层只出 `WFS_STORE_*` / `WFS_EXEC_*` 码；各业务在自己的适配层翻译。
- SSH 写法与已上线的子服务器下发（`legacy_execution._ssh`）一致（刘云龙 2026-12-12，#433）：`ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -- <别名> <build_ssh_command 拼好的远端命令>`，有测试逐项比对，改动要保持一致。
