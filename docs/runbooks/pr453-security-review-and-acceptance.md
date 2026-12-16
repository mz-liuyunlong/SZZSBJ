# PR #453 接手安全复审与验收记录

- 评估范围：PR #453 的共享执行层、298 行能力登记及 2026-12-16 的 item-count 共享限流修复。
- 代码快照：格式修复后的提交 `82836641045beff1cea61a808c273bf0798434cc`；本文随后作为文档提交加入。
- 生产变更：无。PR 保持 Draft，未合并、未部署。

## 复核结论

本次共享配额修复由另一审查者做了定向只读复核，结论为实现正确、未发现代码缺陷：

- `GET /v3/items/count` 只接受官方记录的 `status` 值：PUBLISHED、UNPUBLISHED、SYSTEM_PROBLEM、IN_PROGRESS、ALL。
- `items_count_by_status` 与既有 `items_taxonomy` 契约都声明 `group=items_taxonomy`、200/min。
- 主项目保留 wire profile，`provider_rate` 按 `store + group` 生成 Redis key；同店共用配额，不同店隔离。
- 新增项是 GET；策略批准独立于登记，不改造写入风险，也不要求每加一个 GET 就重发 SCF 包。
- 本次回归断言两个请求选出的配额规则完全相同。

Walmart 官方 reference 确认了接口路径和 `status` 参数。官方限流表注明该接口与 Taxonomy 共用 200/min 配额。此代码复核不表示任一店铺已获授权。

## 范围及未覆盖项

298 行清单用于追踪能力，不把所有行转成可执行契约。当前清单统计为 37 个主项目 GET 已登记、71 个路径候选、92 项待核实、5 项排除；Reports 和 Feeds 的待核验原因见交叉表。

多数既有打包契约还未附加本 PR 的 per-operation wire quota。因此本记录不声称所有现有 Walmart 调用都已受新的动态配额控制。其余契约的参数、官方限额、店铺权限和业务迁移需按各自验收边界另行闭合。

## 最终门槛

截至本文写入时，文档/代码最终 HEAD 的 CI 正在运行。之前提交的格式门禁问题已按日志修复，但只有最终 HEAD 工作流全绿才算通过。定向审查限于共享配额修复，不替代对整项 PR 的独立安全终审。

以下事项仍未由代码审查或 CI 证明：

1. 整项 PR 的正式独立安全终审记录。
2. 逐店核验 SCF alias/hash、Publisher 与 Runtime 身份、VPC/NAT/EIP、SSM 权限、Redis 隔离与真实 API 授权。
3. PMC/WFS 费用、远程采集、SEM、Recon 和其它旧入口的分业务迁移与验收。

在这些门槛完成前，维持 Draft，不合并、不部署。
