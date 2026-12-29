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

## 主机契约

`/etc/release-control/site.json` 及引用的可执行文件必须归 root 所有，父目录不可由其他账号写入。只在受信主机配置以下字段。

- `site_command` 为绝对路径，调用约定为 `命令 动作 目标SHA 状态目录 [参数...]`。非零立即停止。命令自行加载站点身份，标准输出只返回规定的结果，诊断保留在主机受保护日志。
- `release_env` 和 `compose_files` 分别指现网版本文件与有序 Compose 主文件、站点覆盖文件的绝对路径。`origin` 是生产 HTTPS 源站地址。`policy_stage` 和 `policy_check` 指向现网独立发布和校验入口。`operations` 是经复核的每店操作数。
- `patches` 为运行时热修复相对路径到 `sha256`、`target`、`expires`（Unix 秒）的映射，默认为空。每个热修复都要核对运行文件、五个容器、目标冲突和到期时间。不得将补丁内容写入清单。
- 站点 `baseline 旧后端SHA` 返回 JSON，`schema` 为实际 Alembic 版本，`policy` 为已核验的登记 SHA，`config_digest` 为站点有效配置和入口文件的稳定 SHA256，`rollback_ready` 仅在旧镜像、静态目录、审批备份、队列和数据兼容性均确认时为 true。`candidate 镜像ID` 核对镜像内目标迁移头、审批登记、原件回读、持久卷与禁写开关，任何不符返回非零。

清单在 `/var/lib/release-control/<SHA>/manifest.json`。其中 CI 必须为本仓库 main 同一提交的完整手动工作流，全部作业成功并含三个浏览器分片、两组数据库检查和汇总。制品仅从该运行获取，核验版本及摘要后安全展开，再校验入口资源。超期制品需重跑相同提交并重新准备。执行前确保目标已审查且 GitHub CLI 绑定到当前 origin，不允许通过环境变量替换仓库。
