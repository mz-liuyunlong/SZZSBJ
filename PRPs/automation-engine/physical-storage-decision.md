# 自动化引擎物理存储映射（D01 已批准隔离开发）

本表是迁移前的物理设计审查件。负责人于 2026-12-01 批准按本映射开发迁移并在隔离库测试；不批准生产迁移、部署、自动运行或真实外发。依据 `database-design.md` 的 29 项逻辑职责与仓库现有迁移/服务核对。结论：29 项职责均需要独立 `automation_*` 物理表；复用现有身份、权限和凭据的**权威引用**，不复制其主表，不在业务表加通知列。最终 migration revision 必须从合并前最新唯一 Alembic head 分配，不能预留 `0106` 等编号。

| # | 逻辑职责 | 拟用物理表 | 复用 / 不复用判断 |
|---:|---|---|---|
| 1 | 数据源目录 | `automation_sources` | 现有业务 registry 为字段权威；本表只存已审核引用及启用指针 |
| 2 | 数据源版本 | `automation_source_versions` | 现有 registry 无通用不可变发布版本；新表存批准快照 |
| 3 | 指标目录 | `automation_metrics` | 正式指标字典保持权威；只存自动化自定义指标指针 |
| 4 | 指标版本 | `automation_metric_versions` | 不覆盖正式指标定义；新表存编译依赖与版本 |
| 5 | 模板目录 | `automation_templates` | `biz_notification_templates` 是旧 `event_key` 格式；不改旧表 |
| 6 | 模板版本 | `automation_template_versions` | 旧表只保留单行当前内容，不能承载不可变历史 |
| 7 | 规则目录 | `automation_rules` | 旧 `nr2_` 规则仍保留原表；新表默认 disabled |
| 8 | 规则版本 | `automation_rule_versions` | 旧版本语义不同；新表冻结配置与依赖 |
| 9 | 触发水位 | `automation_trigger_state` | 不能借用业务同步水位，独立 epoch/lease |
| 10 | 事件 | `automation_events` | 不复用业务 outbox；只收获批事件引用/最小证据 |
| 11 | 执行批次 | `automation_runs` | 不复用 Task Center 的同步 run，避免混淆执行语义 |
| 12 | 异常实例 | `automation_instances` | 无同等通用 episode 存储 |
| 13 | 动作 | `automation_actions` | `biz_notification_deliveries` 为旧发送记录，保持只读历史 |
| 14 | 动作成员 | `automation_action_items` | 新动作分组所需，旧表无成员关系 |
| 15 | 发送尝试 | `automation_action_attempts` | 旧投递记录无不可变逐次尝试/fence 语义 |
| 16 | 配额桶 | `automation_rate_buckets` | 新模块独立配额，不改旧渠道限额 |
| 17 | 审计事件 | `automation_audit_events` | `biz_config_audit` 仅 actor/action/object/time，缺前后版本及结果 |
| 18 | 全局设置 | `automation_settings` | 新模块独立双开关，默认 runtime/outbound 均关闭 |
| 19 | 通道注册 | `automation_channels` | `biz_connectors` 仅支持 Feishu webhook/OpenAI；可引用获批 `connector_id`/secret ref，不复制密钥 |
| 20 | 收件绑定 | `automation_recipient_bindings` | `app_users`/飞书目录是人员真源；这里只存 app-scoped 引用；钉钉未授权时不激活 |
| 21 | 收件偏好 | `automation_recipient_preferences` | 不在 `app_users` 加通知偏好列 |
| 22 | 群授权 | `automation_group_grants` | 群目录不能代替 scope/字段/到期授权；无批准默认拒绝群发 |
| 23 | 预览明细 | `automation_preview_items` | 预览与正式执行分离；不可借用业务表 |
| 24 | 实例历史 | `automation_instance_history` | 不复用旧投递历史；记录状态变更而非消息 |
| 25 | 聚合窗口 | `automation_aggregation_windows` | 新动作专用冻结窗口 |
| 26 | 聚合成员 | `automation_aggregation_members` | 新窗口专用 occurrence 去重 |
| 27 | 配额预占 | `automation_rate_reservations` | 与本模块配额桶成对，避免网络超时重复计数 |
| 28 | 规则依赖索引 | `automation_rule_dependencies` | 从不可变规则版本派生，不修改业务 registry |
| 29 | 命令回执 | `automation_command_receipts` | 新模块幂等命令记录，不复用业务审批回执 |

## 现有权威资源与影响边界

- `app_users`、`app_roles`、`app_permissions`、`app_role_permissions`、IAM/飞书目录继续负责身份与权限。自动化只添加自己命名空间的 permission keys，**不自动授予任何现有角色**，也不改其他模块原有 key 或数据范围。
- `biz_connectors` 继续保存获批旧渠道凭据；新通道只保存安全引用，不迁移/读取明文。`biz_notification_templates`、`biz_notification_routes`、`biz_notification_deliveries`、`biz_config_audit` 原样保留；旧规则只在单独批准的导入器中**读取**，导入后的新规则默认禁用。
- `app_approval_notifications` 仅是审批通知，不承载通用站内收件箱。D04 通用 inbox 的权威载体须单独核实；在确认前站内真实投递关闭，且**不擅自新增第 30 张表**。
- 上述 29 张表均仅使用新命名空间；业务 MART/ODS/RAW 不新增列、触发器、外键或索引；无生产数据复制/回填/外发。新表外键只指向本模块表，业务对象以经批准的稳定 key 引用，降低跨模块锁与迁移影响。

## DDL 验收门禁

1. 负责人已确认本映射及 29 新物理表的必要性；若以后决定复用某表，先重写此表并证明版本、隔离、审计和回滚语义等价，再编码迁移。
2. 从最新 main 唯一 Alembic head 分配 revision；迁移只新增表、索引、约束及本模块 permission catalog，不写业务表、不授予旧角色。
3. 新表运行及外发默认关闭。孤立测试库验证空库升级、从当前 head 升级、关键 FK/unique/check/默认值；非空数据 downgrade 必须拒绝破坏性删除。
4. 历史规则导入、真实通知、生产迁移、部署、数据处理均另行授权。D03 字段、D04 群范围、D06 实际限额和保留期不因 D01 通过而自动开放。

## 待集中决策

| 决策 | 建议 | 未确认时行为 |
|---|---|---|
| D01 29 表映射 | 已批准上表；技术上全部独立，身份/权限/凭据保持引用 | 可写隔离 migration，生产仍禁用 |
| D03 具体字段与通知用途 | 按 B01–B24 逐字段确认权威、粒度、权限和敏感级 | source/version 不标 approved，不供真实运行 |
| D04 群与站内 inbox | 群按 source/scope/字段/应用审批；站内先核对现有通用 inbox | 群发和站内投递关闭 |
| D06 参数 | 负责人已批准 500 行/chunk、30 秒源查询、10k 对象/run；预览明细 7 天、运行详情 90 天、审计摘要 365 天作为**隔离开发及压测的可配置初值** | 不自动清理或启用真实发送；正式生产策略仍待批准 |

这些 D06 数字来自现有 `database-design.md` 的建议预算，尚无生产负载证据；必须经隔离压测、容量与合规审查后才能作为正式限额。
