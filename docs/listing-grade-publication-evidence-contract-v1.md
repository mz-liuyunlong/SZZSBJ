# Listing grade: Daily Sales publication inputs (v2)

## Authoritative source

Listing rating reads only the existing `mart_daily_sales_item_day` rows, scoped to
source account, store, Item, MSKU and LA date. Daily Sales owns the calculation and
the ingestion of financial and advertising data. Listing does not inspect or change
upstream reports, mirror tables, APIs, synchronization jobs or financial calculations.

A valid day requires an existing unique row, nonnegative finite sales and standard/SEM
spend, finite profit, complete costs, an empty missing-cost list, explicit USD
currencies, and positive total standard+SEM spend across all stores on the same day.
A numeric zero in an existing valid Daily Sales row is accepted; absent rows or
null amounts are never filled with zero. No extra closure marker is required.
These are rating input checks, not a claim that provider ingestion independently
closed. Historical closure markers remain historical data and are not created or
modified by Listing.

## Publishing

Preview, official publication and release inspection use the same Daily Sales
valid-day criteria. The persisted rule version, short/medium window lengths,
minimum valid days, weights and ABCD thresholds remain unchanged. Missing or
invalid days do not count toward valid days; duplicate dates block the listing.

`ListingGradePublicationService.publish_run(run_id)` accepts a succeeded diagnostic
run, locks the listing and snapshot, rereads Daily Sales, and requires candidate
agreement. Existing archive, lifecycle, scope, rule and stale-cutoff guards remain.
Only successful publication updates the grade and published snapshot. C/D follow-ups
remain limited to published snapshots. A digest of actual used Daily Sales inputs
is appended to the publication audit; it is not an upstream closure certificate.
No source rows are changed.

## Lifecycle and diagnostics

The diagnostic backend now delegates lifecycle evaluation to the same WFS inventory/Item-day algorithm as the official publisher. The frontend requests read-only batches of up to 50 Listing IDs and always renders a diagnostic icon, even while the opt-in preview API is disabled. Production preview still requires `LISTING_EVALUATION_PREVIEW_ENABLED=true`, separately authorized during deployment. The 517 `HISTORICAL_FIRST_WFS_NOT_LAUNCH_VERIFIED` cases retain their genuine historical-provenance explanations. Never replace them with unproven `启动期` defaults.


## Listing 生命周期与等级任务中心（本地开发候选）

- `internal/listingLifecycleGrade` 是内部全量计算任务，不调用外部 API；复用现有任务中心配置、运行记录、工作项、租约、失败记录及账号数据权限。
- 业务规则配置时间为唯一时钟，默认北京时间 22:30。初次部署注册默认启用并排队首轮全量任务；再次注册不会重置管理员的暂停决策。
- 先生命周期、后等级；同日、同 LA 截止日及同规则版本，严格检查生命周期结束时间。已发布快照不可因重试被删除。
- 五项 Listing 环境配置默认 true，显式 false 仍为停用覆盖。现有两个独立 Beat 入口不再定时投递；不调整其他任务队列。
- 评级仅使用每日销售的有效日数据，不再要求额外闭合凭证；缺失、重复、异常金额、成本或有效天数不足时阻止发布，任务中心记录原因。
- 生产注册命令为 `python -m app.modules.listing_rule_config.task_center --apply`，正式部署及每日销售真实数据验收后执行；本 PR 不操作生产。
- 生产数据覆盖、CI 和任务注册尚需实际验收；不新增上游凭证生产链路。

## Listing-only read checks

The read-only release inspection uses the same rule version, China schedule cycle
and LA cutoff as the formal task. Verify real Daily Sales coverage before release.
No external API calls, extra upstream report dependencies, or changes to finance,
SP or SEM business code are introduced.

## LA daily recalculation correction (2026-12-14)

Listing consumes published Daily Sales facts, not upstream task/anomaly status or cross-store advertising totals as item-level rating gates. Natural-day windows and valid zero days are preserved; rating uses configured minimum valid days. Actual invalid rows remain invalid. The authoritative result is unique by Los Angeles business cutoff (T-2), not China execution date. Recalculation updates the same run and Listing snapshots, preserving stable IDs and previous successful results if the replacement fails. Task center retains independent execution logs. The daily lifecycle transition is updated without adding a second transition for that cutoff. Existing workflow idempotency remains in place. Migration 0120 preserves legacy duplicate rows, marking only the latest usable run canonical; it does not delete historical snapshots. No upstream writes are authorized. Production acceptance remains required.
