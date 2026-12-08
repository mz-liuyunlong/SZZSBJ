# Listing grade: finance + advertising publication evidence (v1)

This contract is deliberately **fail closed**. A provisional A/B/C/D grade from `/api/listings/evaluation-preview` is **not** an official grade. Neither `cost_status=complete` nor a numeric zero ad-spend amount demonstrates that the advertising source-day ingest has closed.

## Current data limitation

The current `data_pages_real_sync.py` may populate daily sales rows with `cost_status='missing'` and `ad_spend_amount=0` even when the upstream advertising source has not finished. The business database currently lacks a trusted explicit per-account/store/Item/MSKU/day sign-off for financial closure, advertising closure and completeness of zero-order dates. **Do not fabricate sign-off markers in production.**

## Trusted attestations (required, not yet populated by the existing ETL)

After an independent audited reconciliation process has verified complete finance and advertising source-day coverage, it may add this key to `mart_daily_sales_item_day.source_lineage_json` for each closed date:

```json
{
  "listing_grade_finance_ads_closure_v1": {
    "origin": "trusted_finance_ads_reconciliation",
    "financial_complete": true,
    "advertising_complete": true,
    "zero_sales_coverage_confirmed": true,
    "evidence_sha256": "<lowercase SHA-256 of reconciliation input evidence>"
  }
}
```

Those markers must originate in the reviewed ingestion/reconciliation process, not in user-facing browser requests. In particular, never treat missing ad records as zero ad spending. A financial day also requires complete costs, explicit USD currencies, non-null ad fields, non-null profit and no missing cost codes. The profitability evaluator uses **only attested valid days** and the persisted version of the Listing grade rules (short/medium min-valid-days, weights, thresholds).

## Publishing

`ListingGradePublicationService.publish_run(run_id)` accepts an existing **succeeded** diagnostic run and locks each scoped Listing and its snapshot. It recalculates the official grade from attested daily facts, requires agreement with the diagnostic candidate, protects archive/lifecycle exclusions and blocks stale cutoff dates. For successes it updates `mart_listing_management_current.product_grade` and `biz_listing_evaluation_snapshots.published`; C/D follow-up items derive only from published snapshots.

The explicitly invoked `listing_evaluation.publish_grade_run` task remains available. The daily evaluation scheduler can also publish verified candidates after a successful lifecycle run for the same China date, LA cutoff and rule version. Unverified candidates remain blocked; automatic publication is resumable through the persisted snapshot states. `LISTING_EVALUATION_PUBLISH_ENABLED` defaults to true in the local V3 candidate. Production enablement requires a real reconciliation producer, its tests, and deployment authorization. This scheduler change does not generate or backfill attestations.

## Lifecycle and diagnostics

The diagnostic backend now delegates lifecycle evaluation to the same WFS inventory/Item-day algorithm as the official publisher. The frontend requests read-only batches of up to 50 Listing IDs and always renders a diagnostic icon, even while the opt-in preview API is disabled. Production preview still requires `LISTING_EVALUATION_PREVIEW_ENABLED=true`, separately authorized during deployment. The 517 `HISTORICAL_FIRST_WFS_NOT_LAUNCH_VERIFIED` cases retain their genuine historical-provenance explanations. Never replace them with unproven `启动期` defaults.


## Listing 生命周期与等级任务中心（本地开发候选）

- `internal/listingLifecycleGrade` 是内部全量计算任务，不调用外部 API；复用现有任务中心配置、运行记录、工作项、租约、失败记录及账号数据权限。
- 业务规则配置时间为唯一时钟，默认北京时间 22:30。初次部署注册默认启用并排队首轮全量任务；再次注册不会重置管理员的暂停决策。
- 先生命周期、后等级；同日、同 LA 截止日及同规则版本，严格检查生命周期结束时间。已发布快照不可因重试被删除。
- 五项 Listing 环境配置默认 true，显式 false 仍为停用覆盖。现有两个独立 Beat 入口不再定时投递；不调整其他任务队列。
- 仍依赖财务及广告完整性契约，不从普通同步成功状态或数字 0 生成可信凭证。缺证据的等级不写入，任务中心记录待处理数量和原因。
- 生产注册命令为 `python -m app.modules.listing_rule_config.task_center --apply`，只能在正式部署及真实来源凭证验收通过后执行。当前补丁不执行该命令。
- 本候选尚未实现上游真实凭证生产链路，不属于生产可部署状态。

## Listing-only read checks (V6)

- Listing reads `mart_daily_sales_item_day` for the existing exact account/store/Item/MSKU identity and configured LA-date window. It reads the existing aggregate standard+SEM spend; it does not recalculate financial profits or advertising amounts.
- Preview and official publication share read-only field checks for amounts, cost completeness, explicit currencies, existing closure proof and global advertising totals. Missing/duplicate dates are reported; missing dates are never filled with zero. The configured minimum valid days and grade thresholds are unchanged.
- Reasons from blocked previews are persisted in existing Listing snapshots and summarized by the existing task-center grade step. No source database rows are changed, no extra outbound calls occur, and no new evidence/attestation is generated.
- Existing trustworthy closure evidence remains mandatory. Neither populated amounts nor a successful sync status proves complete upstream coverage; absence of the evidence remains a publication blocker. Actual production coverage must be verified before deployment.
