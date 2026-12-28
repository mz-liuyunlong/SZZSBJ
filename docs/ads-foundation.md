# 广告持久化 0158 · 评审与交接

本次只建立广告存储。未授权写平台、分配权限、执行同步、迁移生产、回填日报或接管投放。主线已有 0094 的写入者按广告主和活动 ID 更新，直接更换主键会破坏其冲突处理。预算、策略、归属等改用带来源的扩展实体，不改变原表或旧写入路径。已有审批工作台、关键词基础和财务数据继续复用。

## 29 项验收映射

每张物理表的行粒度见 PostgreSQL 表注释，约束与字段类型见 backend/app/modules/ads_foundation/schema_0158.py。表格中“复用”不代表已有完整数据。

| # | 业务 | 数据来源与新增存储 |
|---|---|---|
| 1 | 账号和店铺 | 复用 dim_walmart_advertisers、dim_lingxing_stores、biz_walmart_ad_account_store_mapping。仅 confirmed 参与写入范围，未确认不推断店铺 |
| 2 | 活动、组、商品 | biz_walmart_ad_campaign_catalog 对应 biz_ads_campaign_config，按来源、广告主、类型、活动唯一。biz_ads_ad_group 按活动和组唯一。dwd_walmart_ad_item_config_ext 对应 bridge_ads_campaign_listing，含广告资格、审核证据关联和商品归属 |
| 3 | 商品与词 | 复用 dim_kw_term、biz_sku_keyword、biz_kw_source_event、biz_kw_decision_history，多商品共用词但各有独立商品关系 |
| 4 | 投放、搜索和否定词 | biz_ads_target 记录当前与历史作用域。fact_ads_delivery_daily 区分 searched_keyword 和 bidded_keyword |
| 5 | 搜索词流转 | biz_ads_term_action 保存目标活动、组、词、出价、时间和操作。bridge_ads_term_action_source 每行一条来源活动证据。同一个决策组可以分别转精准和否定，不能共用执行结果 |
| 6 | 广告位、倍数、策略 | biz_ads_bid_setting 记录位置、页面、设备、分时等配置。multiplier 是倍数，adjustment_ratio 是增幅，1.2 倍对应 0.2。活动默认策略存配置表 |
| 7 | 商品定向 | biz_ads_target 的 product、category、automatic 及 expression。negative 为否定，不带出价 |
| 8 | Listing 方案 | biz_ads_plan_version 关联既有分析和文案版本，biz_ads_plan_unit 对应树节点，biz_ads_plan_target 对应词和表达式。未到货无需平台 ID |
| 9 | 模板版本 | biz_ads_plan_version 按计划族和版本唯一，实例引用模板版本，复制后只读原版 |
| 10 | 分层预算 | biz_ads_budget_pool 表示范围及有效期，bridge_ads_budget_campaign 表示活动共享关系，fact_ads_budget_entry 按事件去重预占、释放和消耗。内部额度不等于平台预算 |
| 11 | CPA 及经营目标 | biz_ads_listing_goal_version 为阶段目标。fact_ads_listing_economics_daily 保存每日成本、订单贡献与参考 CPC 版本。成本来自 mart_daily_sales_item_day 或 mart_order_profit_sku_day 同一口径，避免重复扣费 |
| 12 | 日报 | 复用 fact_walmart_ad_item_sp_daily、fact_walmart_ad_item_sp_daily_ext 和 gov_walmart_ad_daily_coverage。mart_ads_campaign_daily 保存每活动、日、窗口、币种的最新已发布汇总 |
| 13 | 小时快照 | fact_ads_intraday 按真实起止时刻存储，区分 cumulative 累计和 delta 增量，夏令时回拨小时不冲突 |
| 14 | 归因修订 | hist_ads_metric_revision 仅保存发生变化的版本，按来源、完整维度键、窗口和日期追溯，禁止跨版本求和 |
| 15 | 关联销售 | fact_ads_purchase_attribution 仅接收平台实际提供的广告商品与购买商品联合明细。原有汇总不能反推明细 |
| 16 | 配置与日志 | hist_ads_config_version 记录前后有效期、指纹和快照。audit_ads_operation_event 按事件键保存脱敏回执、尝试和外部变化。外部只知道观察时间时不虚构操作者 |
| 17 | 规则及限制 | biz_ads_rule_version 默认关闭，fact_ads_decision 默认模拟，保留输入、建议、跳过理由和版本引用。无 AI 专属存储 |
| 18 | 写入与回执 | biz_ads_operation 按幂等键唯一，默认草稿。audit_ads_operation_event 保存回执。超时先核实，再决定是否重试 |
| 19 | 库存联动 | 复用 listing_wfs_first_stock、mart_listing_management_current、fact_walmart_listing_inventory_daily。biz_ads_plan_binding 绑定稳定部署键。自动和手动分别建任务，重复到货先复核绑定 |
| 20 | 效果复盘 | fact_ads_action_review 记录基线、窗口、归因截止、干扰因素和多次修订，不能据时间先后推断因果 |
| 21 | 异常处理 | biz_ads_incident、audit_ads_incident_event 记录异常、分配、处置和恢复，通知复用已有体系 |
| 22 | 审批、锁定、撤销 | 复用 app_approval_requests、app_approval_step_decisions、app_approval_events。操作引用请求和快照摘要。biz_ads_control 支持人工锁、缺货停投及紧急停止；仅缺货允许库存恢复；撤销生成关联原操作的补偿操作 |
| 23 | 分时日历 | biz_ads_calendar 存时区、时间窗、重复规则、优先级及恢复版本 |
| 24 | 批量处理 | biz_ads_batch 保留请求级信息，子任务独立确认、重试和撤销。统计由子任务得到 |
| 25 | 推广及测品 | biz_ads_project、bridge_ads_project_listing、mart_ads_trial_daily 保存目标、商品、试投起点、分配口径、费用与结果。可关联 ops_operation_product_plans |
| 26 | 交接 | hist_ads_listing_owner 保存每个负责人一段有效期及交接快照。多人并行允许，按存在性过滤，不能倍增金额 |
| 27 | 关键词排名 | fact_ads_keyword_rank 按词、Listing、自然或广告、来源、搜索环境与时刻存排名。未知名次为空 |
| 28 | 来源与质量 | gov_ads_delivery_coverage 按批次和维度存页数、行数、成熟度、状态及发布时间，复用 gov_integration_sync_runs、ods_api_raw_blobs 等证据。不完整批次不可覆盖当前已发布批次 |
| 29 | 页面设置 | 复用 user_table_views 的用户、页面、列与列宽，biz_ads_view_filter 按来源和视图保存排序及过滤。不得据设置授予权限 |

## 字段和消费约定

- source_account_ref 为租户来源，provider 为实际采集通道。外部 campaign_id 等为文本，内部 campaign_ref 为 UUID。scope_key、object_key、entity_key、deployment_key、target_key 等由写入方对维度元组规范化编码。需包括广告主、广告类型、上级对象、作用范围及实际粒度；计划部署键跨版本稳定，自动与手动分别编码。配置指纹排除采集时间。版本历史按左闭右开，数据库排斥约束同时限制已关闭和未关闭的同键重叠区间。
- 原始记录 L0/ODS → 规范配置与明细 → FACT → MART L9。USD 等币种用三位大写码，金额为十进制定点数。预算、出价、效果、CPA 未知取空，零是明确数值。没有归因订单时实际 CPA 为空。盈亏平衡 CPA 取广告前每单贡献，目标 CPA 扣目标利润，乘同口径订单转化率得到参考 CPC。成本缺失不得用于自动决策。
- 配置和历史版本分开。洛杉矶业务日不随服务器时区变化，事件时刻均带时区。当前采集每天两次，任务成功后按受影响日、广告主和类型原子重算，保留上一完整批次。页面默认洛杉矶今日，以活动名单左关联效果。按账户和店铺授权过滤后分页，分子分母汇总后计算比率，不能混用多个报表维度。这里仅定义数据契约，未部署写入者或读取者。
- 后续同步服务写配置及报表，发布服务写汇总，计划和操作服务写计划与意图，执行器追加事件。审批、用户及来源凭据由现有系统管理。审批单、原始响应、采集批次等逻辑引用需在业务层复核所属账号、审批状态、内容摘要、数据权限和有效期。不能把一对非空字段当成授权。事件只追加，不记录令牌、原始敏感请求或密钥。财务结算、数据保留及审计继续遵循原制度，迁移不清理历史。
- 原本地未发布 0158 的两张表纳入同一迁移，保留报表字段，扩展多窗口、多批次、未决店铺和更多维度。V2 已撤销原草案及旧写入程序。勿同时保留旧修订或运行 V1 的按位置写入。若环境已应用私有 0158 或有同名表，应先停止并对账，不可直接标记版本。V6 一次性脚本仍只写旧目录，不会填充本次新增表。
- 当前只增加表及其索引、约束，不做回填。部署前核实唯一版本头及现有对象，迁移后核对 39 张新表及旧目录行数。空表降级遇锁立即退出，任一非空拒绝全体删除。已产生业务数据时保留表，回退应用并采用后续修订恢复。schema_0158 是不可变快照，后续模型变更不得回写已发布快照。
- 在 backend 运行 python -m pytest tests/db/test_alembic_scaffold.py tests/db/test_ads_foundation.py。ADS_FOUNDATION_TEST_URL 指向本机独立 PostgreSQL 测试库且库名以 _test 结尾才运行事务隔离的数据库测试。

## 0158 数据库验收边界

- 兼容 PostgreSQL 14 的索引语法，本地实测 PostgreSQL 16。分组或商品为空时排斥约束仍按同键校验。版本使用原生 GiST 排斥约束，对来源及业务键做带长度的规范编码并用 64 位摘要区分，极端碰撞可能拒绝无关区间。无需安装扩展。配置历史、投放目标、归属、规则等仅允许关窗或缩短有效期，审计、决策、复盘和预算流水禁止覆盖、删除和清空。版本更新先关闭再新增。
- 计划父子按同版、同类型、同币种的活动→组→商品关联。文案必须属于相同分析批次。只有实例可绑定到同店活动。预算父级和币种创建后固定，按父级先于子级建立。活动共享额度和分录校验币种、归属，实际并发预占、累计余额及撤销结算仍由未来预算服务负责。
- 使用默认 READ COMMITTED，在同一来源、提供方、广告主、广告类型、业务日、维度和窗口下先建 pending 批次，再写带 run_id 的事实。缺失指标保存 NULL，至少一个结构化指标有值。维度原生字段和扩展 JSON 同时保留。发布核对实际行数、预期行页数，config 不写日报，只核采集计数。切换时在同一事务将旧批次置 superseded，再发布新批次并重算汇总，失败整体回滚。旧商品日报沿用 gov_walmart_ad_daily_coverage 的已发布批次，新活动日报按 campaigns 关联。多次跑数只读当前发布批次。
- 复用审批类型字段，未来注册 ads_operation 时 business_ref 为操作 UUID 文本。快照含 scope_key、action、desired_state，摘要等于已有审批记录的 snapshot_hash。数据库校验来源、对象、状态、摘要和快照，不替代审批服务的身份、权限和签名校验。自动执行必须引用同范围的非模拟 execute 决策，proposal 含 action 和 desired_state。免审还需有效、启用且明确免审的同范围规则。批次记录选取条件、参数、失败策略及补偿来源。子操作保留租约、重试、超时和核验状态。未接入任何真实执行器。
- 触发器只挂在新表，函数随空库降级移除。user_table_views 删除时同步移除相应筛选设置。原有列配置、账号店铺映射、商品日报和审批记录均不改写。回归覆盖错误关联、跨组转词、双窗口、替换发布、审批篡改、模拟决策、预算、版本及降级保护。
