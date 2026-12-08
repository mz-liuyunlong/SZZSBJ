-- Authorized operator only. Read-only deployment diagnostics; never creates evidence.
\set ON_ERROR_STOP on
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '120s';
SET LOCAL lock_timeout = '5s';

SELECT current_database() AS database,
       current_setting('transaction_read_only') AS read_only,
       (CURRENT_TIMESTAMP AT TIME ZONE 'America/Los_Angeles')::date - 2 AS cutoff_la;

SELECT version, effective_from, config_json
FROM biz_listing_grade_rule_versions
WHERE effective_from <= CURRENT_TIMESTAMP
ORDER BY version DESC LIMIT 1;

-- Read the exact existing scoped Item/MSKU/date inputs. Readiness is a lower-level
-- input coverage diagnostic, not an official grade or a new source attestation.
WITH rule AS (
    SELECT COALESCE(
        (SELECT config_json FROM biz_listing_grade_rule_versions
         WHERE effective_from <= CURRENT_TIMESTAMP
         ORDER BY version DESC LIMIT 1), '{}'::jsonb
    ) AS cfg
), params AS (
    SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'America/Los_Angeles')::date - 2 AS cutoff,
           COALESCE((cfg->>'short_days')::int, 7) AS short_days,
           COALESCE((cfg->>'medium_days')::int, 14) AS medium_days,
           COALESCE((cfg->>'short_min_valid_days')::int, 4) AS short_min,
           COALESCE((cfg->>'medium_min_valid_days')::int, 8) AS medium_min,
           COALESCE(cfg->'included_stages',
               '["打品期","启动期","上升期","稳定期","下滑期","修复期"]'::jsonb) AS stages
    FROM rule
), ads AS (
    SELECT d.business_date_la,
           SUM(COALESCE(d.ad_spend_amount, 0) + COALESCE(d.sem_ad_spend_amount, 0)) AS spend
    FROM mart_daily_sales_item_day d CROSS JOIN params p
    WHERE d.business_date_la BETWEEN p.cutoff - (p.medium_days - 1) AND p.cutoff
    GROUP BY d.business_date_la
), eligible AS (
    SELECT l.id, l.source_account_ref, l.store_id, l.item_id, l.msku
    FROM mart_listing_management_current l CROSS JOIN params p
    LEFT JOIN listing_archive_states a ON a.listing_id = l.id
    WHERE NOT COALESCE(a.is_archived, false)
      AND l.lifecycle_status NOT IN ('清货期', '已归档')
      AND p.stages ? l.lifecycle_status
), observed AS (
    SELECT l.id, d.business_date_la,
           COUNT(*) AS rows_per_day,
           COUNT(*) FILTER (
               WHERE jsonb_typeof(d.source_lineage_json->'listing_grade_finance_ads_closure_v1')
                   = 'object'
                 AND (d.source_lineage_json->'listing_grade_finance_ads_closure_v1')
                     ->>'origin' = 'trusted_finance_ads_reconciliation'
                 AND (d.source_lineage_json->'listing_grade_finance_ads_closure_v1')
                     ->'financial_complete' = 'true'::jsonb
                 AND (d.source_lineage_json->'listing_grade_finance_ads_closure_v1')
                     ->'advertising_complete' = 'true'::jsonb
                 AND (d.source_lineage_json->'listing_grade_finance_ads_closure_v1')
                     ->'zero_sales_coverage_confirmed' = 'true'::jsonb
                 AND (d.source_lineage_json->'listing_grade_finance_ads_closure_v1')
                     ->>'evidence_sha256' ~ '^[0-9a-f]{64}$'
           ) AS proof_rows,
           COUNT(*) FILTER (
               WHERE d.sales_amount >= 0 AND d.ad_spend_amount >= 0
                 AND d.sem_ad_spend_amount >= 0
                 AND d.gross_profit_amount IS NOT NULL
                 AND d.sales_amount::text NOT IN ('NaN', 'Infinity', '-Infinity')
                 AND d.gross_profit_amount::text NOT IN ('NaN', 'Infinity', '-Infinity')
                 AND d.ad_spend_amount::text NOT IN ('NaN', 'Infinity', '-Infinity')
                 AND d.sem_ad_spend_amount::text NOT IN ('NaN', 'Infinity', '-Infinity')
                 AND d.cost_status = 'complete'
                 AND d.missing_cost_codes_json = '[]'::jsonb
                 AND d.sales_currency_code = 'USD' AND d.gross_profit_currency_code = 'USD'
                 AND d.ad_spend_currency_code = 'USD'
                 AND ads.spend > 0 AND ads.spend::text NOT IN ('NaN', 'Infinity', '-Infinity')
           ) AS fields_ok_rows
    FROM eligible l CROSS JOIN params p
    JOIN mart_daily_sales_item_day d
      ON d.source_account_ref = l.source_account_ref AND d.store_id = l.store_id
     AND d.item_id = l.item_id AND d.msku IS NOT DISTINCT FROM l.msku
     AND d.business_date_la BETWEEN p.cutoff - (p.medium_days - 1) AND p.cutoff
    LEFT JOIN ads ON ads.business_date_la = d.business_date_la
    GROUP BY l.id, d.business_date_la
), counts AS (
    SELECT l.id, l.source_account_ref, l.store_id,
           COUNT(o.business_date_la) AS observed_days,
           COUNT(*) FILTER (WHERE o.proof_rows > 0) AS proof_days,
           COUNT(*) FILTER (WHERE o.rows_per_day > 1) AS duplicate_days,
           COUNT(*) FILTER (
               WHERE o.rows_per_day = 1 AND o.fields_ok_rows = 1
           ) AS fields_valid_medium,
           COUNT(*) FILTER (
               WHERE o.rows_per_day = 1 AND o.fields_ok_rows = 1
                 AND o.business_date_la >= p.cutoff - (p.short_days - 1)
           ) AS fields_valid_short,
           COUNT(*) FILTER (
               WHERE o.rows_per_day = 1 AND o.proof_rows = 1 AND o.fields_ok_rows = 1
           ) AS valid_medium,
           COUNT(*) FILTER (
               WHERE o.rows_per_day = 1 AND o.proof_rows = 1 AND o.fields_ok_rows = 1
                 AND o.business_date_la >= p.cutoff - (p.short_days - 1)
           ) AS valid_short
    FROM eligible l CROSS JOIN params p
    LEFT JOIN observed o ON o.id = l.id
    GROUP BY l.id, l.source_account_ref, l.store_id
)
SELECT c.source_account_ref, c.store_id, COUNT(*) AS eligible_current_stage,
       COUNT(*) FILTER (WHERE observed_days = 0) AS no_financial_rows,
       COUNT(*) FILTER (WHERE observed_days < p.medium_days) AS missing_dates,
       COUNT(*) FILTER (WHERE proof_days = 0) AS no_closure_proof,
       COUNT(*) FILTER (WHERE duplicate_days > 0) AS duplicate_dates,
       COUNT(*) FILTER (
           WHERE duplicate_days = 0 AND fields_valid_short >= p.short_min
             AND fields_valid_medium >= p.medium_min
             AND (valid_short < p.short_min OR valid_medium < p.medium_min)
       ) AS blocked_by_closure_coverage,
       COUNT(*) FILTER (
           WHERE duplicate_days = 0 AND (fields_valid_short < p.short_min
             OR fields_valid_medium < p.medium_min)
       ) AS blocked_by_input_fields,
       COUNT(*) FILTER (
           WHERE duplicate_days = 0 AND valid_short >= p.short_min
             AND valid_medium >= p.medium_min
       ) AS input_window_ready
FROM counts c CROSS JOIN params p
GROUP BY c.source_account_ref, c.store_id
ORDER BY c.source_account_ref, c.store_id;

SELECT i.interface_key, i.outbound_enabled, c.source_account_ref, c.is_enabled,
       c.schedule_enabled, c.schedule_cron, c.next_run_at
FROM gov_integration_interfaces i
LEFT JOIN gov_integration_sync_configs c ON c.interface_id = i.id
WHERE i.provider = 'internal' AND i.interface_key = 'listingLifecycleGrade';

SELECT status, trigger_type, queued_at, started_at, finished_at,
       records_seen, records_written, error_code
FROM gov_integration_sync_runs
WHERE provider = 'internal' AND interface_key = 'listingLifecycleGrade'
ORDER BY queued_at DESC LIMIT 10;

ROLLBACK;
