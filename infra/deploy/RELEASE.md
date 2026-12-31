# 分级发布与准备

工具在受信 Linux 发布机上的完整、干净、已审查 main 检出执行。首次启用前由运维在隔离环境验收站点命令，保留旧入口。不要从 PR 检出运行生产命令。需要 Python 3.13、Git、GitHub CLI（可返回 dispatch URL 的版本）、Docker Compose、uv 离线缓存及独立发布身份。锁定本机 Docker daemon，清空非站点的 Compose 覆盖。CI 不持有站点权限。仓库不安装站点文件。

```sh
export TARGET=$(git rev-parse HEAD)
make release-plan
make release-prepare
make release-status
```

Windows 设置非敏感的 `RELEASE_HOST` 为本机受信 SSH 别名，`python infra/deploy/release.py plan --target <完整提交号>` 将动作和提交号转交给主机上已安装的 `/usr/local/sbin/release-control`。不自动建立 SSH 信任。入口未安装时继续使用原手册。Linux 可直接使用同一 Python 命令。

`plan` 对比前后端实际版本。仅文档不切换，纯前端仅用原子静态发布器。`blocked`、`review`、未判明的动态迁移、审批策略差异及未经审核的热修复必须走人工复核流程。历史 0159 动态函数替换仍须独立复核。后端准备会读线上容器，建立版本目录，在等待 CI 时预构建镜像并逐个执行候选容器开关检查。不会停服或执行迁移。重跑复验同一清单。若复验失败，保留原记录，由负责人审查、归档失效准备目录后再准备，禁止覆盖已使用的发布目录。

正常从终端运行时，`release-prepare` 在 systemd 单元启动后立即返回。此时只代表已启动。用 `release-status` 查看 `preparation.json`，依次为 starting、building、checking-ci、staging-static、ready。前端构建在 CI 中执行，后台等待完整 CI 成功后下载同次制品。已有清单复验可直接进入 ready。失败、无状态或长时间未更新时查 `journalctl -u release-$TARGET`，尤其是站点加载或计划核对阶段的早期错误。旧版清单需先重跑准备以生成就绪回执。

## 主机契约

`/etc/release-control/site.json` 及引用的可执行文件必须归 root 所有，父目录不可由其他账号写入。只在受信主机配置以下字段。

- `site_command` 为绝对路径，调用约定为 `命令 动作 目标SHA 状态目录 [参数...]`。非零立即停止。命令自行加载站点身份，标准输出只返回规定的结果，诊断保留在主机受保护日志。
- `release_env` 和 `compose_files` 分别指现网版本文件与有序 Compose 主文件、站点覆盖文件的绝对路径。`origin` 是生产 HTTPS 源站地址。`policy_stage` 和 `policy_check` 指向现网独立发布和校验入口。`operations` 是经复核的每店操作数。
- `patches` 为运行时热修复相对路径到 `sha256`、`target`、`expires`（Unix 秒）的映射，默认为空。每个热修复都要核对运行文件、五个容器、目标冲突和到期时间。不得将补丁内容写入清单。
- 站点 `baseline 旧后端SHA` 返回 JSON，`schema` 为实际 Alembic 版本，`policy` 为已核验的登记 SHA，`config_digest` 为站点有效配置和入口文件的稳定 SHA256，`rollback_ready` 仅在旧镜像、静态目录、审批备份、队列和数据兼容性均确认时为 true。`candidate 镜像ID` 核对镜像内目标迁移头、审批登记、原件回读、持久卷与禁写开关，任何不符返回非零。

清单在 `/var/lib/release-control/<SHA>/manifest.json`。其中 CI 必须为本仓库 main 同一提交的完整手动工作流，全部作业成功并含三个浏览器分片、两组数据库检查和汇总。制品仅从该运行获取，核验版本及摘要后安全展开，再校验入口资源。超期制品需重跑相同提交并重新准备。执行前确保目标已审查且 GitHub CLI 绑定到当前 origin，不允许通过环境变量替换仓库。

## 启用检查与授权

仓库提供编排器和 SSH 入口模板 `release-control`。现网专用操作由站点维护，未配置前不能使用此入口切换。Linux 发布机以独立受信身份运行，使用系统级 systemd、受保护的工作目录和本机 Docker。`/var/lib/release-checkouts/<SHA>` 须由运维预置为审核过的完整检出，禁止业务账号写入。`systemd-run` 使用独立单元执行准备、发布和恢复。确认单元能找到 Python、uv、Docker、gh、受信的 Git origin 和对应身份，不把发布凭据转发给业务容器。先在隔离站点演练 `plan → prepare → deploy → verify`，包括排空超时、策略回执丢失和前端回退，再另行审批是否启用。保留原手册和受保护站点入口。

`site.json` 的 `stores` 为已复核的基线名单。未指定 `active_snapshot` 时按基线发布。配置后按受信快照中的 active 名单发布和回验，覆盖全部基线，且与 rules.stores 键集合一致，店号唯一，范围 1 至 200 家。CN2502 按同一流程审核，只有映射不能启用。只有验证共享限流额度且明确设置 `two_stores_approved` 为布尔真，才并行两家店；默认单店串行。`operations` 按该次批准的登记填写。策略清单变化走原有人工评审流程。

发布负责人核对完整清单、版本差异、回退路径和风险后，由独立授权流程写入受保护的 `/etc/release-control/approvals/<SHA>.json`。字段 `manifest` 为准备输出的 SHA256，`deploy` 为布尔真，`expires` 为 Unix 到期秒数。迁移还须单独确认 `migration` 等于清单中的 `head`。禁止自动生成批准记录或使用其他版本批准。

```sh
make deploy-prod
make release-status
make release-verify
```

`deploy-prod` 只消费 ready 且摘要一致的清单。缺清单或校验失败立即退出，不触发 CI、下载制品或构建镜像。缺批准时停在准备完成阶段，退出码 2。通过 `journalctl -u release-$TARGET` 查看提示。清单、阶段、异常类型与耗时报告在该次状态目录，`failure.json` 为上次异常历史，最终结果以 `state.json` 和 `report.json` 为准。`approval_wait_seconds` 为清单生成到开始执行的时间，包含人工等待和再次校验。`online_drain_seconds` 记录停派后在线排空和版本复核耗时。API 窗口为入口暂停到恢复的回执时间差。`release-verify` 仅复核当前服务和站点，不重新迁移或切换。

## 站点命令验收表

站点命令必须拒绝未知动作，失败返回非零，除有指定输出的动作外均须精确返回 `OK`。以下操作依赖站点当前的 Nginx、服务名、授权、Redis 和本地存储，不得把生产配置或上次发布脚本复制进 Git。接入时必须逐项按表测试。所有状态写入限于本次目录，受保护的备份由站点独立保存。

| 动作及额外参数 | 必须完成的检查或动作 |
|---|---|
| `preflight` | 确认本次所需站点命令全部可用，审批端跟随登记，唯一调度、文件暂存、数据库备份及恢复路径健康；需要范围备份时确保已设置可执行 `DB_BACKUP_HOOK` |
| `snapshot` / `backup-release` | 只读记录有代表性的历史账期、利润汇总、权限、队列和原件摘要；另行备份切换入口、审批历史与配置、旧版镜像和静态指针 |
| `pause` / `idle` / `freeze-check` | 停 Beat 后先在 API 在线时轮询 idle，最多等约 180 秒。暂停 API 并核实维护响应后再查一次 idle，非空即中止。对所有 Worker 的 active、reserved、scheduled、broker 未确认消息、审批队列、在途业务锁和远端任务返回 `IDLE` 或 `BUSY`，缺应答应失败；最后确认财务基线和队列稳定 |
| `owner-stop` / `stopped` | 停审批端并核实旧服务与全部容器停止，队列已空，Redis 保持运行 |
| `schema` / `schema-check` | 返回数据库当前单一版本；检查目标迁移对象、保护触发器和数据兼容性 |
| `activate-tag 旧SHA` | 按原版本比对后原子切换 Compose 镜像指针，仅允许旧值或本次已生效的目标值 |
| `owner-start` / `owner-health` / `health` | 幂等启动独立审批端，确认登记和暂存、无重启循环，验证 API 健康和未登录权限拒绝 |
| `registered` / `compare-snapshot` / `verify-business` | 验证节点注册任务、吞吐配置；对比切换前的财务、权限和历史文件摘要；独立复验当前业务只读请求 |
| `probe 店铺 操作` / `audit-pending` | 仅 `gateway_review=true` 时通过受权网关只读核对库存、报表日期、库存健康文件非空并回读，成功返回 `PASS`，限流返回 `RATE_LIMIT`，其他失败必须报错；所有后端发布均检查本地审计积压为零。普通发布报告的 `store_probe_status` 为 `not_applicable`，不发起外部回验。并发时站点也必须执行共享限流 |
| `activate-static` / `before-open` / `open` | 保持维护，幂等切换静态目录，核验入口、深链、权限、队列与配置，再恢复入口并确认真实响应 |
| `cycles` | 从本次恢复时间起观察自然派发和成功消费，返回完整周期数，至少 2 次，不主动造任务 |
| `compatible 旧SHA` / `restore 旧SHA` | 仅确定库、策略和旧镜像均兼容时返回 `SAFE`；恢复旧镜像、审批、静态指针、入口和唯一调度，验证服务健康 |
| `recovery-check 阶段` | 只读核实原版本、审批回执、数据库、镜像、配置、入口和调度与该阶段相符。找不到证据必须停止 |

## 故障恢复

断线先查看单元和 `release-status`，禁止同一时间启动另一套发布入口。迁移或策略写入前排空失败，只有确认兼容才自动恢复。`migrating`、`schema-verified`、`static-pending`、`opening`、`restoring-beat` 等阶段的中断交由负责人核对原始回执后人工处理，禁止重放。`policy-pending`、`policy-confirmed`、`checking`、`observing` 可在排除故障并确认同一清单仍获授权后使用 `make release-resume`。策略不明时先对原目标只读复验，不能确认就保持暂停。已切换登记时使用审核后的前向修复版本，不能直接降级。恢复不自动修改生产开关或补采数据。
