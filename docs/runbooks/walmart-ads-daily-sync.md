# 沃尔玛 SP、SB、SV 广告日报操作与验收

## 任务中心

在「数据中心 → 任务中心 → 广告」分别配置 SP 商品广告同步、SB 品牌广告同步、SV 视频广告同步。原 SP 任务沿用原 ID 和定时。新增两项默认停用。每项有自己的运行记录、重试、开关和补数范围。三项仍走 Data Pages 共享执行锁，建议错开排期，使用相同回刷天数。单项成功仅表示本类型已取回。

在目标行选择「立即同步」。不选日期按配置执行。选择起止日期可预览补数范围，填写原因并确认后只提交该行。按洛杉矶日期处理，包含两端，单次 1 至 31 天，禁止未来日期。仅补某一天时将开始和结束都选为该日。失败后使用该行的「重试」，已冻结的窗口不会跟随重试日期移动。

沿用任务中心配置和执行权限、来源账号数据范围及操作审计。不要混用广告主 ID 与店铺 ID，不在日志粘贴响应或凭据。

## 授权与切换

本文件只说明操作，不授权生产。代码、迁移、登记、探测、定时、生产回填各自留痕。正式切换前应核实三路可用性；缺任一类型时新日期不会发布。旧全量脚本保留其他业务步骤，跳过广告事实替换，不能用它补广告。

1. 确认当前版本、旧 SP 配置和日期范围，记录变更原因与回退点。安排同一次切换完成三路任务准备，避免只发代码却未启用新任务。隔离环境验证 Alembic 版本 20261221_0127_ads_daily。下面命令从 backend 目录执行。
2. 只读探测入口为 `uv run python scripts/probe_walmart_ad_reports.py --day YYYY-MM-DD`。要求已批准的运行环境和现有领星真实调用开关。仅抽广告主清单首个广告主，SB 和 SV 分别查一页，最多三行，输出仅含状态与数量。空样本不能证明所有店铺没有投放。无批准通道时停止。
3. `uv run python scripts/bootstrap_walmart_ad_reports.py --source-account-ref <授权来源>` 默认只预览。登记另需 WALMART_AD_BOOTSTRAP_AUTHORIZED=true 和 --apply，仅登记三条报表及广告账户依赖。保留既有调度、启用状态；新配置默认禁用。未授权不执行写入。
4. 在任务中心分别保存经批准的配置，先手动试跑相同的一个完整业务日。确认广告主数、来源报表金额及日期，验证缺权限、失败重试、空报告。之后按批准时间窗分批回刷，确认历史账期保护，再单独批准定时。不得把确认范围外的费用计入历史结算。
5. 每种类型有独立覆盖证据。任务事件 ADS_WAITING_FOR_REPORTS 表示本类型已保存但三类未齐，ADS_DAILY_SNAPSHOT_READY 表示整日快照准备完毕。三类广告主范围一致后，最新有效分型快照合并替换一次。单类重跑复用另两类已验证的同日结果。检查每类 fetched_at，防止将最近一次发布的时间误作三个端点的抓取时间。

## 复验

在批准的只读会话按来源、日期查询。只核对汇总，以下为 SQLAlchemy 绑定参数。

```sql
SELECT ad_type, count(*) AS advertisers, sum(row_count) AS rows,
       sum(ad_spend_amount) AS usd, min(fetched_at) AS oldest_fetch,
       count(*) FILTER (WHERE published_at IS NULL) AS pending
FROM gov_walmart_ad_daily_coverage
WHERE source_account_ref = :account AND business_date_la = :day
GROUP BY ad_type;

SELECT ad_type, ad_spend_currency_code, count(*) AS rows, sum(ad_spend_amount) AS usd,
       sum(ad_spend_amount) FILTER (WHERE store_id IS NULL OR item_id IS NULL) AS unattributed
FROM fact_walmart_ad_item_sp_daily
WHERE source_account_ref = :account AND business_date_la = :day
GROUP BY ad_type, ad_spend_currency_code;
```

三类覆盖均存在、广告主数一致、pending 为零，按类型对平行数与 USD。确认空报表需覆盖记录显示零行，缺记录继续待核。未归属金额、混合历史类型为空、结果不齐时不得声称财务就绪。费用沿用财务单独验收流程。

## 失败与回滚

权限错误先核对接口合同与应用授权。ADS_PAGINATION_INCOMPLETE、ADS_ADVERTISER_SCOPE_SHRANK、ADS_CROSS_REPORT_COLLISION、ADS_REPLAY_TOTAL_MISMATCH 需要复核源页和归属，再按原窗重试。失败事务不发布半天数据。若已写入事实但财务校验失败，沿用任务中心财务异常处理，单独核对明细与汇总。停用相关调度，排空执行，保留事实、RAW 与审计。迁移仅允许在没有新增任务登记和数据时降级，有数据时执行保留数据的前向修复。
