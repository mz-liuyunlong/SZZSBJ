# 结算利润 V3 补充 PRP · 已发布广告日报入账

状态：负责人已于 2026-12-21 明确批准此补充 PRP 及仅广告分支快进，限本地联测。任务 fin-sp-ads-1221，独立分支 codex/fin-sp-ads-1221。主执行角色为后端工程师。只做本地开发和测试。

## 需求与数据源

从店铺月利润看 SP、SB、SV 和 SEM 的实际花费。复用 PRPs/finance-settlement-profit-v3.md §0.3、PRPs/walmart-ads-daily-sync.md 的财务后续切片及 docs/data-sources/decisions/walmart-ads-daily-sync-decision.md、finance-settlement-profit-v3-decision.md 两项已批准决策。#477 于本次施工期间进入 origin/main，目标依赖 ecbc64de 和迁移 0127。此前的日报扩展只用于验证旧基线，不作为本方案财务来源。

## 范围与实现

复用现有店铺月输入、计算、汇总、对平和页面。站内金额只取 fact_walmart_ad_item_sp_daily 已标记的 ad_type，匹配同来源账号、洛杉矶业务日、广告主、类型在 gov_walmart_ad_daily_coverage 已发布的批次。核对全广告主该日该类型行数和 USD 花费后，再按店铺、商品归集，不把其他店铺金额带入结果。缺失归属、发布证据不足、对不上、币种异常、未分类均标记待核，禁止读取原始报文兜底、旧视频重复入账和缺数补零。各类型独立，整日有效空报表与未到报表区分。SEM 保持现行有效记录规则，返还另列，账单扣款只核差。冻结期、审批、数据权限和汇率规则不变。

## 交付与约束

只修改该分支结算利润广告取数、计算、测试、现有页面和相关说明。版本可追溯，不新增入口、表、迁移或外部同步，不做生产补数。项目内 backend-module-designer、react-component-architect 与本地 Playwright 可用。仅在临时测试库执行已有迁移。

## 验收与回退

测试各类型独立入账、重复及错账、同日多广告主与多店、空报表、缺发布批次、未知和非美元、仅有花费无销量、SEM 退款、对账、重跑、封账。用两商品总利润 53 美元样例检查与其他三线的集成。失败时保留缺口信息；撤回本次消费端变更，不回退同步表、不改已结月份。
