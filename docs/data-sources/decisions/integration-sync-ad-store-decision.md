# ADS-STORE-1222 站内广告归店数据源决策

2026-12-22，Codex。接口总体状态：READY_FOR_PRP。是否包含 NEED_OWNER_DECISION：否。
负责人经主会话确认自动归店及独立 PR，限本地合成测试。未授权生产回填、重算、部署、SKU 分摊或新增表。

[补充 PRP](../../../PRPs/ads-store-1222.md) · [日报决策](walmart-ads-daily-sync-decision.md) · [分层](../database-layering-standard.md) · [字段标准](../field-standardization-standard.md)

## 前置调查

| 调查项 | 结论 |
|---|---|
| 旧页面、旧 API、旧接口文件 | 三项均不适用。延续新系统日报，无旧库或旧代码依赖。 |
| 页面与入口 | 现有结算利润 GET /api/finance/settlement-profit/reconcile 读取持久化核对结果。重算读数入口为 store_month/sources.py 的 read_ads。 |
| 读取表、写入方、定时及外部来源 | 见下表。沿用 SP/SB/SV 独立日任务，无新任务。 |
| 人工写入、外部重新获取 | 不提供手工改事实入口。缺页或无匹配时保持待核，不请求外部平台。 |
| 少量配置可行性 | 广告主可能对应多个店铺。禁止配置固定店铺兜底。 |
| 短期及长期策略 | 保持当前事实为唯一金额源。按发布页做只读身份解析。后续有经批准的权威归属键后，按同一来源键平行复核通过再切换。 |

## 数据集与契约

| 数据集 | 分类 | 写入及用途 |
|---|---|---|
| fact_walmart_ad_item_sp_daily、gov_walmart_ad_daily_coverage | REBUILD_SYNC | integration_sync 的 ad_daily.stage_report 及 _write_ads 发布。按账号、LA 日、广告主、渠道核对行数、USD 金额、发布时间。费用仅用 L8 事实。 |
| dwd_walmart_ad_source_observations | REBUILD_SYNC | sku_ad_foundation_runtime.save_ad_source_page 记录来源行。只在内部取发布清单引用的对应接口、页、广告主及日期的身份佐证。原始页仍为 ARCHIVE_ONLY，不直接提供业务查询。 |
| dim_lingxing_stores、dim_walmart_listings | REBUILD_SYNC | 既有 Data Pages 同步维表，同账号有效 Walmart 店铺及商品校验。 |
| biz_walmart_ad_account_store_mapping、L6 归店判断 | NEW_SYSTEM_OWNED | 既有广告基础层维护映射，拒绝与已确认映射冲突的候选。读取时判定，无新写入。 |
| mart_settlement_reconcile_store_period.detail | NEW_SYSTEM_OWNED | 原重算服务保存分期 L9 核差结果。月结保护不变，已有保存结果不因代码上线自动改写。 |

## 身份与字段血缘 v1

1. 捕获当前发布 run_id、pages.id、观测 source_ordinal 与事实 source_line_hash。
2. mpSellerName 对 store_name，advertiserId 对 advertiser_id，campaignType 对 ad_type。
3. ID 按字符串保留，费用 Decimal，USD numeric(18,4)。
4. 空白店号和商品标识按未知处理，缺金额拒绝。SV 占位组合需核对来源键、MSKU、广告商品键及无同店 Listing。
5. 名称首尾去空格后精确匹配，不折叠大小写，不模糊匹配。
6. sp/sb/sv 由既有发布契约校验。直接店号优先。无店号且证据不足待核。
7. 单位为美元，无倍率变换。
8. 仅 USD，拒绝缺失、负数、非法金额及币种冲突，不换汇。
9. LA 业务日归属，UTC 发布时刻，日期不从同步时间推算。
10. 以账号、日、广告主和来源哈希唯一定位。缺店号需唯一店名且同日同广告主已核验的独立正额商品行仅指向该店，可跨渠道。无证据、多个店、拒绝、映射冲突或重复页矛盾均待核。
11. 核实当前页原始身份哈希、渠道和金额。重复不叠加，零金额缺店号不阻断费用完整性，原始质量记录保留。
12. 内部保留来源键、批次、归属方法和证据页行引用。对外仅返回授权店铺每期各渠道金额。姓名、明细及其他店铺不得返回。

来源与观测分步落库。观测延迟时本次保留待核，后续重新读取只用当次事实快照指定页。店铺维度沿用现有有效值，无历史改名推断。有效日期冲突时不计入唯一归属。
