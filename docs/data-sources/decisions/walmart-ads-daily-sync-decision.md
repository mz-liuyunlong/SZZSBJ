# Walmart 商品广告日报数据源决策

- 调查日期 2026-12-21，调查人 Codex，业务用途为补齐广告花费，并向后续结算提供按日可核查的输入。
- 接口总体状态：READY_FOR_PRP
- 是否包含 NEED_OWNER_DECISION：否
- 负责人批准状态：已批准。2026-12-21 负责人确认三个专用接口、洛杉矶业务日、店铺与商品归集 USD、分类型去重、缺数不置零，先同步和可重跑补数，再独立接财务，保护已结账历史。取代旧同步表等待方案。另授权通过现有受控渠道只读抽查 SB/SV，不含生产写入、部署、回填、重算。
- 本文件位于 docs/data-sources/decisions/walmart-ads-daily-sync-decision.md，后续 PRP 为 PRPs/walmart-ads-daily-sync.md。

## 前置调查

| 项 | 证据和结论 |
|---|---|
| 旧页面 | 本次不迁移界面，旧广告费用页面不作为取数入口。 |
| 旧 API | 旧广告费用 GET 与 SP 共用，仅有静态血缘记录。 |
| 旧接口文件位置 | 依据 [旧血缘 LX-LINEAGE-005/007](../legacy-lingxing-lineage-review.md) 中 src/adsFeeReportRoutes.ts 的定位，未访问旧系统。 |
| 读取表 | 原 raw_lingxing_api、fact_ads_product_daily 仅作背景；新系统已有 fact_walmart_ad_item_sp_daily、dim_walmart_advertisers。 |
| 表写入方 | 旧血缘指向 src/syncSbSvAdsDaily.ts；新库由 integration_sync 的 execution.py 和 data_pages_real_sync.py 写入。 |
| cron / 脚本 / 外部 API | 线上任务 walmartAdItemSpList 仅登记 SP 路径。现代码 SP 请求混带 sba、video，违反接口分流要求。 |
| 人工写库入口 | 不适用。禁止通过 SQL 人工拼接广告费用。 |
| 外部平台重新获取可能性 | 官方契约支持按广告主及日期分页。是否有权限、历史可取区间及实际投放需实测。 |
| 少量配置数据可行性 | 广告主映射仅用于归属，无法替代费用事实。 |
| 短期策略 | 三个端点按类型分开取数，完整性通过后发布。现存混拉 SV 不累加。 |
| 长期策略 | 统一由新系统定时取数、可重复按日补数，不回读旧系统。 |

## 数据集与切换条件

| 数据集 | 分类 | 权威、短期与长期、切换条件 |
|---|---|---|
| SP、SB、SV 商品花费 | REBUILD_SYNC | 各自专用日报为唯一来源。按相同广告主及业务日分型取齐后发布。跨类型身份冲突先阻断。历史旧记录没有覆盖证据时不能作为已补齐。 |
| 广告主与店铺 | REBUILD_SYNC | 沿用领星广告主清单与现有映射，缺失或歧义不可摊给其他店铺。 |
| 运行及覆盖状态 | NEW_SYSTEM_OWNED | 由广告同步写入，绑定业务日、来源账号、广告主、类型，成功才代表该范围完成。 |
| 既有混拉 RAW | ARCHIVE_ONLY | 仅留审计和对比，不与新事实相加。 |

## 血缘与风险

[SP](https://apidoc.lingxing.com/api-docs/MultiPlatform/Advertisement/walmart-reportAdItemSpList_17/)、[SB](https://apidoc.lingxing.com/api-docs/MultiPlatform/Advertisement/walmart-reportAdItemSbList_16/)、[SV](https://apidoc.lingxing.com/api-docs/MultiPlatform/Advertisement/walmart-reportAdItemSvList_18/) 分别 POST /basicOpen/multiplatform/ads/reportAdItem{Sp,Sb,Sv}List。对应契约 LX-0CB86D55776C、LX-EAFAEC4B71CF、LX-40C3F27491DD。依据 [分层](../database-layering-standard.md)、[字段标准](../field-standardization-standard.md) 与 [财务口径](finance-settlement-profit-v3-decision.md)。

| 字段组 | 转换与目的 | 写入、读者与风险 |
|---|---|---|
| advertiserId、itemId、campaignId、adGroupId、adItemId、key | 保留字符串标识，账户 + 日期 + 广告主 + 广告实体，校验 campaignType 与请求匹配。L7 广告主关联店铺。 | Celery 广告任务写 L8，身份冲突阻断，禁止 SKU 猜测。 |
| startDate=endDate、campaignType、adSpend | America/Los_Angeles 自然日，sponsoredProducts、sba、video 分别对应 SP、SB、SV。同店商品按类型求和，USD numeric(18,4) 正花费，不换汇，非 USD 不发布为美元。 | 按已有任务滚动刷新，UTC 留痕。广告刷新有延迟，失败、缺页、未知和零严格区分。 |
| 覆盖与金额 | L2 脱敏响应按既有策略保留，任务记录取数批次；L8 发布可核对行数与总额。 | 财务 L9 后续按实际日期归账期，缺口继续标记。SEM、账单和广告赠额不相加。 |

权限沿用任务中心、来源账号及受限运维执行范围。无新增业务 API 或开放 RAW。按批次和日期核对行数、去重、金额、缺失映射和延迟。默认不执行生产补数。异常时暂停新路径并保留历史及审计，复验后重放。生产只读已另获授权，2026-11-20 至 12-20 扩展明细中未见 SB，不能据此断定无投放。
