# 业务配置 · 通知规则中心

接口前缀 `/api/business-rules/notification-studio`。管理接口需要现有超级管理员权限和持久化的有效用户。账号从治理配置获得，未授权的账号不能写入。响应使用 success / data / error / meta / request_id。页面 key 取自前端导航，字段白名单、单位、示例、枚举值来自服务端。见数据源决策 notification-studio.md。

| 请求 | 输入 | data |
|---|---|---|
| GET 根路径 | 可选 scope_page、scope_kind、term | pages、accounts、scopes、options（查候选时省略人员与规则内容）、people（有效且绑定的人员）、installed、trial_enabled、auto_enabled、outbound（兼容字段，和 auto_enabled 相同）和当前 rules |
| POST 根路径 | id（UUID4）、version（新建 0，更新为读到的版本）、action（保存草稿、上线、暂停）、spec | 新版本号、状态和配置。旧待发记录阻止发送 |
| GET /{rule_id}/versions | 路径 ID | 近 50 个版本，选中后载入编辑，保存为下一版 |
| POST /trial | request_id（UUID4）、spec | count，固定目标的试发任务入队。同一请求标识与目标幂等。每个操作者每十分钟不超过十个目标 |
| GET /deliveries | 无 | 最近 200 条记录。包括目标、尝试次数、回执或原因；sent 只表示飞书接受请求 |

spec 字段包括 k（导航页面键）、account（新建传 null，服务端绑定当前授权集合，旧规则保留原字符串）、scope（all/store/owner/sku）、selections（按 ref 与 code 精确匹配，标签由服务端回填，指定范围必选 1 到 100 项）、maxAge（1 至 10080 分钟，草稿允许 null）、name、match（全部满足 / 任一满足）、conditions（1 至 12 个 key/op/value）、to（群机器人、飞书群、人员及采购 owner 可同时选择，合计最多十个，禁止重复）、timing、time（HH:mm）、cooldown、limit、quiet、trigger、body。金额为页面已有 USD 值，当前按原表明细判断。时间按 Asia/Taipei 展示。枚举传目录显示值数组，数值比较传 JSON 数字，未知字段、类型不符与非法组合返回 422。

403 表示权限、目标或数据账号不允许；409 包含版本冲突、维护中、缺少表或关闭发送；429 表示试发限频。响应中的 error.code 提供具体原因。模拟验证只用页面合成输入，不发消息。

## 运行与回滚

0125 合并 0123 采购试点与 0124 草稿隔离两支，0126 再与主线 PMC WFS 货件迁移汇合。仅在已知基线环境走 Alembic。未登记版本的现有数据库不要假定处于 0122。本地验证单独使用通知专用 schema，进程级 search_path 优先该 schema，再读取 public。旧草稿及试点单独管理，不自动升级或激活。

生产发布和真实联调须另行授权。执行器沿用每分钟 business_connectors.notification_tick。通知中心独立判断试发与上线，不再使用逐人维护的服务器白名单。

| 控制 | 生效范围 |
|---|---|
| BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED=false | 总停发，优先于以下两个开关。已排队消息在恢复后仍受 30 分钟时效和发送前校验约束。 |
| NOTICE_STUDIO_TRIAL_ENABLED=false | 禁止试发，不影响运行中的规则。 |
| NOTICE_STUDIO_AUTO_ENABLED=false | 停止上线、自动扫描和自动投递，允许单独试发。 |

生产环境未配置总开关时，通知中心默认允许两类操作，仅已上线且当前仍处于运行中的版本可自动执行。其他环境需显式启用总开关。单项开关默认开启，显式值仅接受 true，其他值按停发处理。API 与 Worker 需使用一致的配置。旧连接任务及采购试点仍沿用原有开关。发布前检查运行中规则和队列，若只需试发，先关闭自动发送。更改进程配置须按发布流程重载。回滚到旧版本前先关闭总开关。

管理权限、数据范围、维护门禁及限额仍然生效。已启用机器人必须存在加密地址，飞书群和未绑定人员必须出现在应用可见目录，绑定人员必须有效。动态负责人只用于正式规则，按当前来源和负责人映射解析。试发只生成带标记的示例消息和投递记录，不更改规则版本。Worker 在发送前复核目标，每批按需刷新一次目录，失效或无法验证时阻止投递。

409 的 NOTICE_TRIAL_DISABLED、NOTICE_AUTO_DISABLED 和 NOTICE_APPLICATION_UNAVAILABLE 分别表示试发暂停、自动发送暂停和应用机器人不可用。403 NOTICE_TARGET_DENIED 表示目标无效，503 FEISHU_DIRECTORY_READ_FAILED 表示目录核验失败。

不要将真实目标和凭证写入代码或日志。试发使用固定接收人。自动执行只评估上线后更新、有效期内的记录，单次扫描超过 10000 行返回 SCAN_LIMIT 并停止该次扫描。数据缺失不会按零计算。小时和每日模式按目标汇总，正文展示前五条，免打扰为 22 点至次日 8 点。

持续失败或未知回执须核对记录，不直接重复投递。应用消息重试使用同一 UUID，最多 3 次，超过 30 分钟停止。暂停、切换版本及维护门禁均阻止旧任务继续发送。回滚先停 worker 或关闭外发，暂停规则，留存规则版本和回执。有规则或投递记录时 0125 拒绝降级；本地独立 schema 通过移除进程级 search_path 退出，不删除数据。


## 通知内容和群机器人
spec.messageFields 为当前页面字段键的有序数组，省略或 null 表示跟随触发条件，空数组隐藏指标行。正文用 {页面}、{规则名称}、{业务对象} 和当前页面的字段中文名，例如 {近7天销量}。模板仅替换一次，附单位，缺值显示暂无数据。库存预警取 Listing 当前快照。

管理员使用现有 /api/business-rules/connectors 创建 feishu_webhook，规则 to 只存 webhook:<连接 UUID>。Webhook 只依赖有效连接和对应发送开关，不依赖应用通讯录。按台北日计算本通知中心的机器人限额，投递前复查连接，结果不明不自动重试，无应用消息回执 ID。人员和飞书群仍需要开启应用机器人。配置应用凭据后，可将 backend/app/modules/notification_rules/live_targets.py 中 fetch_live_targets 读取的目录开关设为 true，单独开放读取，不会开放发送。
