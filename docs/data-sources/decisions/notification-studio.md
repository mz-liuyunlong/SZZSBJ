# 通知规则中心 V2 · 接口数据源决策
2026-12-18 用户选定 V2 交互原型并要求实施。结论为本地开发使用新系统已有页面的持久数据，真实外发与生产发布未授权。仅使用有明确单位和唯一键的字段，未获批的阈值、猜测映射和原型示例不进入运行值。
- PMC 采购看板 dws_purchase_board 按账号、单号、明细、计划去重。只评估已归店、S2/S3/S4 且已逾期的行。仅使用上线后更新的快照，必须由操作者指定最大数据年龄。历史重算无法可靠区分时不默认开放自动发送。
- 任务中心 gov_integration_sync_runs 取已结束的运行，按 id，账号和接口区分。只处理上线后结束的运行。
- Listing 使用 mart_listing_management_current 当前可售、在途和销量，按账号、店铺、item。每日销售 mart_daily_sales_item_day、订单利润 mart_order_profit_sku_day 保持洛杉矶业务日和原表粒度，仅使用 USD，对空值返回未知。
- WFS费用异常 mart_walmart_wfs_fee_checks 使用核对状态与行数（待重审：该表是财务费用核对表，现有 4 个字段是核对状态与行数，与本页 WfsFeeAlertPage 的 Case 状态等列目录 `wfsFeeAlertColumnFields` 不是同一来源；本轮不改该页字段，另立数据源决策，见 2026-12-24 条）。产品管理 dws_product_management_pricing_current 通过 identity_id 对应 dwd_lingxing_sku_identity_index，只使用实际测算字段。
- 规则版本、执行状态与投递存于 ops 层。旧规则和试点保持原表原接口。仅管理权限可操作，记录操作者，上线时明确选择账号，执行时复查。飞书应用目录为群和人员来源，采购负责人需要账号与 owner_uid 到有效用户的明确映射。

## 2026-12-19 通知编辑调整
库存预警使用 Listing 同粒度当前快照。各页新增同一来源的数量、销量、状态或费用字段，条件和消息共用受控字段清单。群机器人复用服务配置的加密 Webhook 和审计，规则仅引用连接 ID。飞书目录允许单独开启读取。本地禁止外发。

## 2026-12-19 运营监控范围
新建规则默认监控保存时有权限的数据，仍按管理权限和同步治理校验，旧版单账号范围不扩张。范围选项来自各适配器同源字段，店铺按店铺 ID，SKU 按本地 SKU，采购按采购 SKU，Listing 与库存预警的负责人只按同账号本地 SKU 对应的产品管理唯一负责人 UID，采购按采购负责人 UID。用已有通知 GET 提供可搜索的候选值。筛选和状态按来源隔离，规则级限额共享。默认有效期 24 小时为本地编辑默认值，可在高级设置修改，不作为刷新承诺，外发关闭。

## 2026-12-21 通知中心试发与自动发送
负责人确认按页面选择核验目标，取消通知中心逐人配置白名单。使用现有管理员权限、数据权限、已启用群机器人、飞书应用可见目录和有效人员绑定。动态负责人仍要求账号和负责人映射。试发只投递带标记的示例，不写规则版本。运行中的当前版本才产生自动消息。两类开关独立，显式总停发优先，非生产默认关闭。既有连接任务和采购试点策略保持不变。
验收覆盖未获授权、目标失效、暂停、限流、维护、重复请求、前端确认和发送记录。使用隔离库和合成目录，禁止测试实际投递。回滚先停发并检查队列，再回退通知服务和页面。无数据库变更。

## 2026-12-24 通知规则字段覆盖补齐
按《通知规则字段覆盖需求规格》（docs/delivery/notification-studio-field-coverage-requirements.md）补齐 8 页页面列表列到通知规则条件字段与消息展示字段的覆盖。新增 68 个 DATA 字段、DATA 合计 56 → 124：pmc_purchase_board 7（purchase_cycle_days、sku_cycle_days、sku_cycle_unstable、approval_cycle_days、amount_allocated、unit_price、progress_percent）；data_center_task_center 1（trigger_type）；products_listing_management 8（strike_price_amount、sale_price_amount、ad_spend_30d_amount、lifecycle_status、product_grade、buybox_status、is_hijacked、fulfillment_type_name）；sales_daily_sales 23（average_price、sample_qty、sample_amount、refund_amount、return_rate_30d、ad_spend_amount、sem_ad_spend_amount、total_ad_spend_amount、ad_ratio、wfs_fee_total_amount、wfs_low_price_surcharge_amount、wfs_fee_unit_amount、commission_fee_amount、purchase_cost_total_usd、purchase_cost_unit_cny、first_leg_cost_total_usd、first_leg_cost_unit_cny、storage_fee_total_amount、storage_fee_unit_amount、gross_profit_amount、gross_margin、roi、cost_status）；sales_order_profit 16（average_price、ad_spend_amount、sem_ad_spend_amount、total_ad_spend_amount、ad_ratio、wfs_fee_total_amount、wfs_low_price_surcharge_amount、commission_fee_amount、purchase_cost_total_usd、first_leg_cost_total_usd、storage_fee_total_amount、total_cost_amount、average_profit_per_order、gross_margin、roi、cost_status）；products_product_management 3（first_leg_fee_cny、daily_storage_fee_per_unit_usd、product_grade）；warehouse_inventory_alert 10（与 Listing 同源快照的 8 个 M-LST 键，另补 average_rating、review_count）。
以上新增均来自现有表既有列，QUERIES 同页同源补 SELECT 投影或同表算式派生；无新表、无新 join、无数据库迁移。warehouse_wfs_fee_alert 本轮新增 0，其现有 4 字段的来源与本页列目录不符（见上条「待重审」），须另过数据源决策。库存预警沿用 Listing 当前快照字段（该页无自有页面组件，不是新页面）。新增 sample/initial/op 仅为 UI 演示合成值，不是业务审批阈值。

逐页新增字段数：pmc_purchase_board 7、data_center_task_center 1、products_listing_management 8、sales_daily_sales 23、sales_order_profit 16、warehouse_wfs_fee_alert 0、products_product_management 3、warehouse_inventory_alert 10；DATA 合计 56 → 124。独立验证 PASS、质量评审 verdict=pass（docs/delivery/notification-studio-field-coverage-verification.md、docs/delivery/notification-studio-field-coverage-review.md）；最终交付见 docs/delivery/notification-studio-field-coverage-handoff.md。

## 2026-12-24 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖
按《通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源覆盖：全量可接入性审计与需求规格》（docs/delivery/notification-studio-four-groups-coverage-requirements.md，t1）§3 与《通知规则 · 产品 / 销售 / 广告 / 仓库 菜单数据源接口数据源决策与接入规范》（docs/data-sources/decisions/notification-studio-four-groups-decision.md，t2，草案）§3，本轮只把 4 个可接入候选页登记为通知规则数据源（追加在 DATA/QUERIES/SCOPES 与 TITLES 的既有 8 个 key 之后，DATA 8→12 页、124→159 字段，新增 35 字段）：
- `ads_sem_campaigns`（SEM 广告活动）6 字段：impressions、clicks、ad_spend、sales、ctr、roas；来源 `ods_walmart_sem_performance_daily`（`missing_since IS NULL`）；SCOPES `["store"]`；`ctr`=round(100.0*clicks/nullif(impressions,0),2)、`roas`=round(sales/nullif(ad_spend,0),2) 为同表同列算式。
- `sales_review_accelerator`（评价加速器）2 字段：reviews_collected、status；来源 `ods_walmart_review_accelerator_snapshots`（`date_range='7DAYS'`）；SCOPES `["store"]`；status 显示值 ENROLLED=报名中、COMPLETED=已完成、EXPIRED=已过期、UNENROLLED=已退出、CANCELLED=已取消。
- `products_new_product_analysis`（新品表现）13 字段：score、sales_units、sales_orders、sales_amount_usd、ad_spend_usd、ad_clicks、ad_spend_ratio_pct、acos_pct、profit_usd、profit_margin_pct、roi、returned_units、return_rate_units_pct；来源 `biz_new_product_performance_current` JOIN `biz_new_product_registry`；SCOPES `["store","sku"]`。
- `products_launch_tracking`（打品跟踪）14 字段：wfs_available_qty、purchase_suggested_qty、purchase_approved_qty、cumulative_sales_units、cumulative_sales_orders、cumulative_sales_amount_usd、cumulative_ad_spend_usd、cumulative_ad_clicks、cumulative_profit_usd、cumulative_roi、cumulative_profit_margin_pct、returned_units、return_rate_units_pct、final_result；来源 `biz_new_product_tracking_current` JOIN `biz_new_product_registry`；SCOPES `["store","sku"]`。
以上字段均为来源表既有列或同表同列算式；SEM / 评价加速器的 `store_name` 取自既有维表 `dim_lingxing_stores`（scope=store），新品两页取 `biz_new_product_registry.store_name`。无新表、无新列、无新索引、无数据库迁移、无新 API、无新权限点；沿用 DATA/QUERIES/SCOPES/TITLES 与 evaluate/collect。5 个需数据源决策页（products_woocommerce_product_management、products_clearance_center、ads_sem_billing、ads_keyword_library、ads_campaigns）与 21 个 ComingSoon 占位页未写 DATA、未编造字段。sample/initial/op 仅为 UI 演示合成值，不是业务阈值；缺值保持 None → MISSING_FACTS。
