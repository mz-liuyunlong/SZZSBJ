# 业务配置 · 通知规则中心

接口前缀 `/api/business-rules/notification-studio`。管理接口需要现有超级管理员权限和持久化的有效用户。账号从治理配置获得，未授权的账号不能写入。响应使用 success / data / error / meta / request_id。页面 key 取自前端导航，字段白名单、单位、示例、枚举值来自服务端。见数据源决策 notification-studio.md。

| 请求 | 输入 | data |
|---|---|---|
| GET 根路径 | 可选 scope_page、scope_kind、term | pages、accounts、scopes、options（查候选时省略人员与规则内容）、people（有效且绑定的人员）、installed、trial_enabled、auto_enabled、outbound（兼容字段，和 auto_enabled 相同）和当前 rules |
| POST 根路径 | id（UUID4）、version（新建 0，更新为读到的版本）、action（保存草稿、上线、暂停）、spec | 新版本号、状态和配置。旧待发记录阻止发送 |
| GET /{rule_id}/versions | 路径 ID | 近 50 个版本，选中后载入编辑，保存为下一版 |
| POST /trial | request_id（UUID4）、spec | count，固定目标的试发任务入队。同一请求标识与目标幂等。每个操作者每十分钟不超过十个目标 |
| GET /deliveries | 无 | 最近 200 条记录。包括目标、尝试次数、回执或原因；sent 只表示飞书接受请求 |

spec 字段包括 k（导航页面键）、account（新建传 null，服务端绑定当前授权集合，旧规则保留原字符串）、scope（all/store/owner/sku）、selections（按 ref 与 code 精确匹配，标签由服务端回填，指定范围必选 1 到 100 项）、maxAge（1 至 10080 分钟，草稿允许 null）、name、match（全部满足 / 任一满足）、conditions（1 至 12 个 key/op/value）、to（群机器人、飞书群、人员及采购 owner 可同时选择，合计最多十个，禁止重复）、timing、time（HH:mm）、cooldown、limit、quiet、trigger、body。金额为页面已有 USD 值，当前按原表明细判断。时间按 Asia/Taipei 展示。枚举传目录显示值数组，数值比较传 JSON 数字，未知字段、类型不符与非法组合返回 422。条件字段与消息展示字段的候选键都来自 GET 返回的 `data.pages[k]`（服务端 studio_sources.DATA 受控字段白名单），label/unit/choices 同见 pages，前端不硬编码字段清单；条件字段下拉支持按中文 label 搜索（showSearch、optionFilterProp="label"）。2026-12-24 字段覆盖补齐后 8 页共 124 个字段（原 56 + 新增 68），新增字段清单与来源见 docs/delivery/notification-studio-field-coverage-requirements.md 与 docs/data-sources/decisions/notification-studio.md。同日四组菜单覆盖再追加 4 页 35 个字段（DATA 8→12 页、124→159 字段），见下节。

403 表示权限、目标或数据账号不允许；409 包含版本冲突、维护中、缺少表或关闭发送；429 表示试发限频。响应中的 error.code 提供具体原因。模拟验证只用页面合成输入，不发消息。

## 字段覆盖（2026-12-24）

字段目录以 GET 返回的 `data.pages[k]` 为准，键集合来自后端 `studio_sources.DATA` 的受控白名单，条件字段与 messageFields 共用。按《通知规则字段覆盖需求规格》（docs/delivery/notification-studio-field-coverage-requirements.md）本轮新增 68 个字段：pmc_purchase_board 7（采购交期、实际采购交期、实际采购交期不稳定、审批周期、金额、单价、收货进度）、data_center_task_center 1（触发）、products_listing_management 8（划线价、在售价、近30天广告费、生命周期、listing等级、购物车状态、是否被跟卖、发货方式）、sales_daily_sales 23、sales_order_profit 16、products_product_management 3（头程运费、每日仓储费、产品等级）、warehouse_inventory_alert 10（与 Listing 同源快照，另补齐 average_rating 平均评分 / review_count 评论数）；warehouse_wfs_fee_alert 本轮新增 0。新增字段均来自现有表既有列的 SELECT 投影或同表算式派生，不改表结构、不新增数据库迁移。库存预警沿用 Listing 当前快照字段，不是新页面。

逐页字段数（本轮前 → 本轮后）：pmc_purchase_board 8→15、data_center_task_center 8→9、products_listing_management 8→16、sales_daily_sales 7→30、sales_order_profit 8→24、warehouse_wfs_fee_alert 4→4、products_product_management 7→10、warehouse_inventory_alert 6→16；合计 56→124（新增 68）。逐字段台账（键、label、单位、来源列）见《通知规则字段覆盖需求规格》§3.1；独立验证 PASS 与质量评审 verdict=pass 见 docs/delivery/notification-studio-field-coverage-verification.md 与 docs/delivery/notification-studio-field-coverage-review.md，最终交付见 docs/delivery/notification-studio-field-coverage-handoff.md。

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
spec.messageFields 为当前页面字段键的有序数组，省略或 null 表示跟随触发条件，空数组隐藏指标行。正文用 {页面}、{规则名称}、{业务对象} 和当前页面的字段中文名，例如 {近7天销量}、{采购交期}。本轮新增字段同样可用于 messageFields 与正文变量（例如 strike_price_amount / 划线价）。模板仅替换一次，附单位，缺值显示暂无数据。库存预警取 Listing 当前快照。

管理员使用现有 /api/business-rules/connectors 创建 feishu_webhook，规则 to 只存 webhook:<连接 UUID>。Webhook 只依赖有效连接和对应发送开关，不依赖应用通讯录。按台北日计算本通知中心的机器人限额，投递前复查连接，结果不明不自动重试，无应用消息回执 ID。人员和飞书群仍需要开启应用机器人。配置应用凭据后，可将 backend/app/modules/notification_rules/live_targets.py 中 fetch_live_targets 读取的目录开关设为 true，单独开放读取，不会开放发送。

## 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖（2026-12-24）

按《通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖：全量可接入性审计与需求规格》（docs/delivery/notification-studio-four-groups-coverage-requirements.md）§3 与同团队的数据源决策（docs/data-sources/decisions/notification-studio-four-groups-decision.md）§3，把 4 个可接入页按 t1 §3.5 的次序追加到 `studio_sources.DATA` / `QUERIES` / `SCOPES` 与 `studio_runtime.TITLES`（既有 8 个 key 与 124 个字段的顺序、metadata 不变）。字段清单不前端硬编码：`GET /api/business-rules/notification-studio` 的 `data.pages[k]` 由 `studio_api.py` 的 `pages=DATA` 原样返回，`label` / `unit` / `choices` 同见 `pages`；前端 `groups` 由 `navigation` + `data.pages` 自动过滤，新增 4 页自动出现在左侧「业务数据源」并带出各自字段。

| page_key | 页面 | 字段数 | 字段键 | 来源表 | SCOPES |
|---|---|---:|---|---|---|
| `ads_sem_campaigns` | SEM 广告活动 | 6 | impressions、clicks、ad_spend、sales、ctr、roas | `ods_walmart_sem_performance_daily`（`missing_since IS NULL`） | store |
| `sales_review_accelerator` | 评价加速器 | 2 | reviews_collected、status | `ods_walmart_review_accelerator_snapshots`（`date_range='7DAYS'`） | store |
| `products_new_product_analysis` | 新品表现 | 13 | score、sales_units、sales_orders、sales_amount_usd、ad_spend_usd、ad_clicks、ad_spend_ratio_pct、acos_pct、profit_usd、profit_margin_pct、roi、returned_units、return_rate_units_pct | `biz_new_product_performance_current`（join `biz_new_product_registry`） | store、sku |
| `products_launch_tracking` | 打品跟踪 | 14 | wfs_available_qty、purchase_suggested_qty、purchase_approved_qty、cumulative_sales_units、cumulative_sales_orders、cumulative_sales_amount_usd、cumulative_ad_spend_usd、cumulative_ad_clicks、cumulative_profit_usd、cumulative_roi、cumulative_profit_margin_pct、returned_units、return_rate_units_pct、final_result | `biz_new_product_tracking_current`（join `biz_new_product_registry`） | store、sku |

`ctr` = `round(100.0*clicks/nullif(impressions,0),2)`、`roas` = `round(sales/nullif(ad_spend,0),2)` 是同表同列算式（0 分母返回 NULL，不补 0）；其余字段是来源表既有列。`store_name` 对 SEM / 评价加速器取自既有店铺维表 `dim_lingxing_stores`（scope=store 用），新品两页取 `biz_new_product_registry.store_name`；`local_sku` 取 `biz_new_product_registry.sku`。`status` 的 choices 是页面显示值（ENROLLED=报名中、COMPLETED=已完成、EXPIRED=已过期、UNENROLLED=已退出、CANCELLED=已取消），`final_result` 的 choices 为「打品成功 / 打品失败」。`sample` / `initial` / `op` 只是 UI 演示合成值，不是业务阈值。缺值保持 NULL → `evaluate` 返回 None → `MISSING_FACTS`，不得当 0。

本轮只接 t1 §3 的 4 页：5 个需数据源决策页（products_woocommerce_product_management、products_clearance_center、ads_sem_billing、ads_keyword_library、ads_campaigns）与 21 个 ComingSoon 占位页不写 DATA，未编造字段。0 新表、0 索引、0 Alembic 迁移；未改 `navigation.ts`、`studio_api.py` 返回协议与 `evaluate` / `OPS` / `Condition` 类型。

## #511 投递边界

在设置 → 角色管理 → 业务配置授权。notice-edit 管理规则，notice-trial 试发，编辑加 notice-send 可上线。notice-deliveries 授予发送记录，工作室普通账号仅查本人记录。权限、规则版本与接收人绑定在发送前复核。试发用模板和示例值，正式发送按当前接收人可见字段渲染，敏感条件无权不发。群及机器人需 notice-channel 选择可公开字段，变更接收对象后重新确认。未配置字段的旧群规则仅保留原安全任务提醒。旧明文不重发。排查时查看状态、目标、版本和回执，勿复制凭据。
