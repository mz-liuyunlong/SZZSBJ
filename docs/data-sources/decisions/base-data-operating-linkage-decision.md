# 基础数据变更与经营数据自动联动：数据源决策（待批准）

- 调查日期：2026-12-14
- 调查人：业务技术负责人 AI
- 目标 method/path：不新增公网 API；现有数据写入入口与内部任务中心执行能力
- 业务用途：已确认的十项基础数据发生变化后，可靠更新受影响的经营数据和历史利润。
- 接口总体状态：BLOCKED_BY_OWNER_DECISION
- 是否包含 NEED_OWNER_DECISION：是（WFS 实际扣费低价附加费和未结算部分归属证据尚未完成）
- 负责人批准状态：基础业务目标已确认；本文件及配套 PRP 待明确批准。
- 代码基线：c4585aaa0dc1df700ec1e9a562a79ccf0bf53af3；DEV 当前未提交的阶段性修复须保留。
- 后续 PRP：PRPs/base-data-operating-linkage-v1.md

## 1. 调查与旧决策关系

现有页面为产品管理、Listing、每日销售、订单利润、清货、新品追踪及 WFS 异常。现有 API 和权限不改；新增内部执行任务复用 integration task center。历史旧页面、旧 API、旧接口文件和旧 MySQL 不作为本任务来源，不查询、不接入。旧文档 product-management-product-detail-sync-decision.md 的手动采购优先、按重量推导头程和禁止自动历史重算条款，与负责人最新确认的业务口径冲突；本决策批准后仅在上述经营范围内明确替代这些条款，保留旧文档和审计历史。财务已锁定月结不受影响。

已调查的入口：sku_detail/publisher.py、product_management/daily_sales_costs.py、integration_sync/listing_product_tags_sync.py、integration_sync/data_pages_business_rules_v2.py/v4.py、business_rules/service.py、fx_rates/reader.py、warehouse_wfs/settlement_repository.py、integration_sync/execution_registry.py、listing_rule_config/task_center.py、settlement_profit/order_review/recalc_queue.py。当前 DEV 的实际差异以本地静态预检为准。没有调用真实外部 API、修改真实数据库、读取密钥或旧系统。既有用户提供的生产只读日志不等于新的生产操作授权。

## 2. 数据集分类和血缘

| 字段组 | 权威来源及写入方 | 分类 | 经营计算口径 | 边界与新鲜度 |
|---|---|---|---|---|
| 头程金额 | dwd_lingxing_sku_product_info_current.us_first_leg_cost / us_first_leg_currency；SKU detail publisher | REBUILD_SYNC | 原始金额与币种不变；0有效；缺失不填0；不得除装箱数或按重量推导；换汇按销售业务月 | 新快照、身份变化触发全受影响历史 |
| 采购金额 | 同表 purchase_cost_cny / purchase_cost_currency_code；SKU detail publisher | REBUILD_SYNC | 领星为唯一权威，人工旧优先级取消；币种明确，非支持币种或缺失标记异常 | 同上 |
| 负责人及开发人 | 同表 owner_uid/name、product_developer_uid/name；SKU detail publisher | REBUILD_SYNC | 当前归属，同一身份同一组姓名/UID；清空不回退旧归属 | 展示、筛选、导出及历史经营归属一致；不变更权限政策 |
| SKU匹配 | dwd_lingxing_sku_identity_index、products、当前SKU、Listing有效身份 | NEW_SYSTEM_OWNED | 同账号唯一身份；内部别名需有效确认；冲突隔离；旧别名与新别名共同定位影响范围 | 映射增删、失活、修正均触发；不自动猜测绑定 |
| 产品标签 | dwd_lingxing_sku_global_tags，通过 current.source_snapshot_id | REBUILD_SYNC | 最新唯一身份的标签快照；已确认空列表有效；冲突/未知不作为确认无标签 | 与自定义标签分离；不自动执行归档、清货或撤销审批 |
| 汇率 | fact_lingxing_fx_rate.my_rate；领星汇率同步 | REBUILD_SYNC | USD/CNY 按 America/Los_Angeles 业务日所属月份读取；不得用今天汇率填历史 | 该月变更、补齐、删除时重算该月全部受影响日期；缺失明确提示 |
| 仓储标准费用 | ref_product_pricing_rule_versions.wfs_storage_rates_json 及计费天数；产品规则发布 | NEW_SYSTEM_OWNED | 业务日期对应适用月份与版本；未配置规则保留已批准默认；已配置但缺失/冲突显式异常 | 不改财务实际仓储费；现有经营预估计费基础不擅自扩大 |
| WFS标准费用 | 现有产品管理标准费率、包装重量尺寸和批准的规则配置 | NEW_SYSTEM_OWNED | 经营预估使用一致标准；规则版本/有效期及尺寸变化纳入影响范围 | 需核对动态计算与人工重算的 override/费率契约，不能声称完全统一 |
| WFS实际费用 | fact_walmart_wfs_fee_actual + gov_wfs_settlement_collections + 当前订单行 | REBUILD_SYNC | 订单销售日归属；验证采集范围、完整性、数量、币种；去重；仅覆盖已证实件数 | 不用结算日替代销售日，不改原始快照；见第3节阻塞条件 |
| 平台佣金 | ref_store_commission_rule_versions；现有费用规则发布/停用 | NEW_SYSTEM_OWNED | 现有商品优先、价格区间次之、店铺最后；业务日生效；默认规则沿用 | 新旧规则影响范围并集；停用同样入队 |
| 日销售/订单利润与Listing投影 | fact_walmart_sales_item_daily 等现有事实、mart_daily_sales_item_day、mart_order_profit_sku_day、mart_listing_management_current | NEW_SYSTEM_OWNED | 使用现有正式 V4 经营计算及核验，历史按受影响业务日重算；保留SEM来源/锁定财务 | 不回写外部事实，不新增权威费用来源 |
| 联动意图及任务进度 | 拟新增的治理层持久化记录；业务写入方与现有任务中心 | NEW_SYSTEM_OWNED | 来源更新和入队同事务，日期工作项独立提交、重试、恢复、可对账 | 不使用 Redis 作为唯一持久记录；不复用财务账期队列 |
| 旧RAW与历史财务结算 | 现有受控归档与锁定结算结果 | ARCHIVE_ONLY | 不作为本任务在线费用替代来源；不覆盖财务实际及已锁数据 | 如需专门对账另行审批，仅使用必要证据 |

长期策略：新 PostgreSQL 唯一经营读取来源，现有同步维护权威数据，计算投影可重建。无旧库迁移或退出日期；本次不增加外部API调用。

## 3. 仍须明确的边界

- WFS 数据核查：101407 条事实、55776 个订单商品组合、36228 个重复组合、225188.13 USD 潜在重复累计；48201 个唯一销售日匹配，7575 个未匹配，30970 个销售日与结算日不同。64975 个每日销售行的实际 WFS 字段全部为空。以上是历史用户日志，不代表生产利润已重复扣费。
- NEED_OWNER_DECISION：正式采用实际 WFS 时，实际配送费用是否已包含低价附加费，以及混合售价、送样、跨窗口调整、部分覆盖的证据与保守处理。建议实际费用上线单独门禁：以真实对账证据证明费用组成，并验证最新权威集合、冲突及数量覆盖；缺证据时不启用实际成本，不推断为0。现有 DEV WFS 合成测试通过并不等于该门禁通过。
- 规则时间：采购/头程及人员使用当前权威事实更新经营历史；汇率按对应业务月；佣金等有生效期的配置按业务日期规则版本。负责人已确认全历史经营重算目标，不授权重写月结财务。
- 产品标签不确定不得解释为确认标签清空；需验证新品追踪与侵权生命周期在 unmatched/ambiguous 时的保护措施。

## 4. 风险与批准

- 本阶段只提出联动基础设施方案，不发布、不新增迁移、不接生产数据。全量历史重算不能设置任意截断日期；可分页、限并发、分批提交，不得永久跳过。
- 同一事务内数据变更与任务意图必须原子提交。变化过程中重复任务合并但不能吞掉新版本。故障后可追溯、重试、对账。
- 权限：继续按现有 account/data scope；后台系统任务不得成为越权读取入口，任务日志脱敏。
- 总体状态保持 BLOCKED_BY_OWNER_DECISION，直到未决数据口径得到确认。可由负责人批准拆分第一阶段，仅实现不接入实际 WFS 的基础设施与合成测试；正式完整联动及真实数据发布仍保留门禁。
- 负责人决定：待确认。此前批准的业务目标不等同于批准新增治理表、迁移及完整 PRP。


## 5. 最新负责人决定（2026-12-14，覆盖本文件早期的待批准状态）

负责人在第十五批预检完成后回复「批准」，明确授权先开发统一自动联动基础设施、迁移代码与合成测试，按账号隔离并保留真实费用发布门禁。

- 第十六批独立基础设施子范围：READY_FOR_PRP，NEW_SYSTEM_OWNED；对应 PRP 已批准该子范围。
- 完整业务数据源决策仍为 BLOCKED_BY_OWNER_DECISION：实际 WFS 低价附加费、覆盖与真实对账尚未完成，不视为已批准。
- 允许生成治理层表及迁移文件；不允许在真实数据库执行迁移、重算、部署或发布实际 WFS。
- 不自动触发归档、清货、新品审批，不修改锁定财务、广告事实或权限策略。
