"""Local regression tests of the V3 adapter against the actual rule schema.

All rows are synthetic; no live DB, provider or task broker is used.
"""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from pydantic import ValidationError

from app.modules.listing_rule_config.evaluation_engine import (
    HistoryEvidence,
    evaluate_rows,
    rules_from_version,
)
from app.modules.listing_rule_config.schemas import ListingEvaluationOptions, ListingGradeRuleConfig

D = Decimal
END = date(2026, 12, 8)
KEY = dict(source_account_ref="account-1", store_id="store-1", item_id="item-1")
LISTING_ID = UUID("00000000-0000-0000-0000-000000000001")


def stock(day, qty=100, **changes):
    values = dict(KEY, snapshot_date_la=day, wfs_available_quantity=None if qty is None else D(qty))
    values.update(changes)
    return SimpleNamespace(**values)


def sales(day, qty=0, amount=0, profit=0, **changes):
    values = dict(
        KEY,
        business_date_la=day,
        msku="sku-a",
        sales_qty=D(qty),
        sales_amount=D(amount),
        gross_profit_amount=D(profit),
        ad_spend_amount=D(0),
        sem_ad_spend_amount=D(0),
        cost_status="complete",
        missing_cost_codes_json=[],
        sales_currency_code="USD",
        gross_profit_currency_code="USD",
        ad_spend_currency_code="USD",
    )
    values.update(changes)
    return SimpleNamespace(**values)


def calendar(n=30):
    return [END - timedelta(days=n - 1 - i) for i in range(n)]


def listing(stage="稳定期", **changes):
    values = dict(KEY, id=LISTING_ID, msku="sku-a", lifecycle_status=stage, product_grade="A")
    values.update(changes)
    return SimpleNamespace(**values)


def run(
    *,
    stage="稳定期",
    stocks=None,
    records=None,
    config=None,
    history=None,
    listing_row=None,
    totals=None,
):
    dates = calendar()
    return evaluate_rows(
        listing=listing_row or listing(stage),
        stock_rows=stocks if stocks is not None else [stock(d) for d in dates],
        sales_rows=records if records is not None else [sales(d) for d in dates],
        all_stores_ad_totals=totals if totals is not None else {d: D(100) for d in calendar(180)},
        cutoff=END,
        config=config or ListingGradeRuleConfig(),
        rule_version=2,
        history=history or HistoryEvidence(),
    )


class RuleConfigTests(unittest.TestCase):
    def test_old_config_reads_without_new_section(self):
        config = ListingGradeRuleConfig.model_validate({})
        self.assertIsNone(config.v3)
        rules = rules_from_version(config)
        self.assertEqual(rules.startup_days, 30)
        self.assertEqual(rules.low_turnover, D("0.3"))
        self.assertEqual((rules.short_days, rules.medium_days), (7, 14))
        self.assertEqual((rules.short_weight, rules.medium_weight), (60, 40))
        self.assertEqual((rules.short_min_valid, rules.medium_min_valid), (4, 8))
        self.assertIsNone(rules.max_inferred_days)
        self.assertNotIn("滞销期", config.included_stages)  # V2 remains unchanged.

    def test_version_round_trip(self):
        config = ListingGradeRuleConfig(
            v3=ListingEvaluationOptions(
                startup_observation_days=45,
                low_turnover_daily_qty=D("0.45"),
                max_inferred_stock_days=3,
                startup_long_stockout="resume_startup",
                mixed_profit_policy="any_loss",
            )
        )
        restored = ListingGradeRuleConfig.model_validate(config.model_dump(mode="json"))
        self.assertEqual(restored, config)
        rules = rules_from_version(restored)
        self.assertEqual(rules.startup_days, 45)
        self.assertEqual(rules.low_turnover, D("0.45"))
        self.assertEqual(rules.max_inferred_days, 3)
        self.assertEqual(rules.mixed_profit.value, "any_loss")

    def test_invalid_new_values(self):
        for value in (0, -1, "NaN", "Infinity"):
            with self.assertRaises(ValidationError):
                ListingEvaluationOptions(low_turnover_daily_qty=value)
        with self.assertRaises(ValidationError):
            ListingEvaluationOptions(startup_observation_days=0)
        with self.assertRaises(ValidationError):
            ListingEvaluationOptions(max_inferred_stock_days=-1)

    def test_existing_thresholds_reused(self):
        config = ListingGradeRuleConfig.model_validate(
            {
                "short_days": 5,
                "medium_days": 10,
                "short_min_valid_days": 3,
                "medium_min_valid_days": 6,
                "short_weight_percent": 70,
                "medium_weight_percent": 30,
                "inventory_repair": {"low_stock_max_units": 8},
            }
        )
        rules = rules_from_version(config)
        self.assertEqual((rules.short_days, rules.medium_days), (5, 10))
        self.assertEqual((rules.short_weight, rules.medium_weight), (70, 30))
        self.assertEqual(rules.low_stock, 8)


class AdapterTests(unittest.TestCase):
    def test_zero_sales_low_turnover_e(self):
        result = run()
        self.assertEqual(result.stage_candidate.stage, "滞销期")
        self.assertEqual(result.grade_candidate.grade, "E")
        self.assertEqual(result.stage_candidate.turnover.weighted_daily, D(0))
        self.assertFalse(result.publication_allowed)
        self.assertEqual(result.rule_version, 2)

    def test_low_turnover_positive_profit_overrides_a(self):
        result = run(records=[sales(d, 0, 10, 3) for d in calendar()])
        self.assertEqual(result.grade_candidate.grade, "E")
        self.assertEqual(result.grade_candidate.weighted_margin, D(30))

    def test_low_turnover_loss_d(self):
        self.assertEqual(
            run(records=[sales(d, 0, 0, -1) for d in calendar()]).grade_candidate.grade, "D"
        )

    def test_normal_turnover_a(self):
        result = run(stage="滞销期", records=[sales(d, 1, 10, 2) for d in calendar()])
        self.assertEqual(result.stage_candidate.stage, "稳定期")
        self.assertEqual(result.grade_candidate.grade, "A")

    def test_item_quantity_aggregates_distinct_mskus_finance_exact(self):
        records = []
        for d in calendar():
            records.extend([sales(d, 0, 10, 2), sales(d, 1, 100, -80, msku="sku-b")])
        result = run(records=records)
        self.assertEqual(result.stage_candidate.turnover.weighted_daily, D(1))
        self.assertEqual(result.grade_candidate.grade, "A")
        self.assertEqual(result.grade_candidate.short_profit, D(14))

    def test_cross_store_sales_rejected(self):
        with self.assertRaisesRegex(ValueError, "SALES_SCOPE_MISMATCH"):
            run(records=[sales(END, store_id="other")])

    def test_cross_account_stock_rejected(self):
        with self.assertRaisesRegex(ValueError, "STOCK_SCOPE_MISMATCH"):
            run(stocks=[stock(END, source_account_ref="other")])

    def test_cross_item_sales_rejected(self):
        with self.assertRaisesRegex(ValueError, "SALES_SCOPE_MISMATCH"):
            run(records=[sales(END, item_id="other")])

    def test_duplicate_stock_rejected(self):
        with self.assertRaisesRegex(ValueError, "DUPLICATE_STOCK_DATE"):
            run(stocks=[stock(END, 10), stock(END, 20)])

    def test_duplicate_financial_dates_pending(self):
        result = run(records=[sales(d) for d in calendar()] + [sales(END)])
        self.assertIn(END, result.ambiguous_sales_dates)
        self.assertIn("DUPLICATE_FINANCIAL_DATES", result.financial_issues)
        self.assertEqual(result.grade_candidate.action, "pending")

    def test_missing_financial_days_not_synthesized(self):
        result = run(records=[])
        self.assertIsNone(result.stage_candidate.turnover.low)
        self.assertEqual(result.grade_candidate.action, "pending")
        self.assertIn("GRADE_FINANCIAL_DATES_MISSING", result.financial_issues)
        self.assertIn(END, result.missing_sales_dates)

    def test_invalid_finance_pending(self):
        result = run(records=[sales(d, cost_status="missing") for d in calendar()])
        self.assertIn("GRADE_COST_INCOMPLETE", result.financial_issues)
        self.assertEqual(result.grade_candidate.action, "pending")

    def test_actual_global_ad_validation_reused(self):
        result = run(totals={d: D(0) for d in calendar()})
        self.assertIn("GRADE_ALL_STORE_AD_TOTAL_NONPOSITIVE", result.financial_issues)
        self.assertEqual(result.grade_candidate.action, "pending")

    def test_inference_uses_previous_stock_and_actual_sales(self):
        days = calendar()
        stocks = [stock(d, 20) for d in days[:-2]]
        records = [sales(d) for d in days[:-2]] + [sales(days[-2], 5), sales(END, 3)]
        result = run(stocks=stocks, records=records)
        self.assertEqual(
            [r.effective_stock for r in result.effective_days[-3:]], [D(20), D(15), D(12)]
        )
        self.assertEqual(result.inferred_item_sales_dates, tuple(days[-2:]))
        self.assertIn("INFERENCE_USES_ITEM_SALES_WITHOUT_DAILY_WFS_FBM_SPLIT", result.notes)
        self.assertFalse(result.publication_allowed)

    def test_real_stock_overrides_no_double_debit(self):
        days = calendar()
        stocks = [stock(d, 20) for d in days[:-2]] + [stock(END, 100)]
        records = [sales(d) for d in days[:-2]] + [sales(days[-2], 5), sales(END, 3)]
        result = run(stocks=stocks, records=records)
        self.assertEqual(result.effective_days[-2].effective_stock, D(15))
        self.assertEqual(result.effective_days[-1].effective_stock, D(100))
        self.assertEqual(result.effective_days[-1].source, "observed")

    def test_missing_sales_breaks_stock_inference(self):
        days = calendar()
        result = run(
            stocks=[stock(d) for d in days[:-2]],
            records=[sales(d) for d in days[:-2]] + [sales(END, 1)],
        )
        self.assertIsNone(result.effective_days[-2].effective_stock)
        self.assertIsNone(result.effective_days[-1].effective_stock)
        self.assertIn(days[-2], result.missing_sales_dates)

    def test_confirmed_zero_sales_rolls_stock_forward(self):
        result = run(stocks=[stock(d, 8) for d in calendar()[:-1]])
        self.assertEqual(result.effective_days[-1].effective_stock, D(8))
        self.assertEqual(result.effective_days[-1].source, "inferred")

    def test_inference_limit_is_configurable(self):
        config = ListingGradeRuleConfig(v3=ListingEvaluationOptions(max_inferred_stock_days=1))
        result = run(stocks=[stock(d, 20) for d in calendar()[:-2]], config=config)
        self.assertEqual(result.effective_days[-2].effective_stock, D(20))
        self.assertIsNone(result.effective_days[-1].effective_stock)
        self.assertEqual(result.effective_days[-1].note, "INFERENCE_LIMIT")

    def test_inference_contradiction_is_not_zero(self):
        days = calendar()
        result = run(
            stocks=[stock(d, 2) for d in days[:-1]],
            records=[sales(d) for d in days[:-1]] + [sales(END, 5)],
        )
        self.assertEqual(result.effective_days[-1].source, "conflict")
        self.assertIsNone(result.effective_days[-1].effective_stock)

    def test_invalid_stock_not_used_for_inference(self):
        days = calendar()
        result = run(
            stocks=[stock(d) for d in days[:-1]] + [stock(END, 1, wfs_available_quantity="invalid")]
        )
        self.assertEqual(result.effective_days[-1].source, "conflict")

    def test_future_rows_ignored(self):
        dates = calendar()
        result = run(
            stocks=[stock(d) for d in dates] + [stock(END + timedelta(days=1), 1)],
            records=[sales(d) for d in dates] + [sales(END + timedelta(days=1), 100)],
        )
        self.assertEqual(result.effective_days[-1].day, END)
        self.assertEqual(result.stage_candidate.turnover.weighted_daily, D(0))

    def test_archive_state_authoritative_and_clear(self):
        result = run(history=HistoryEvidence(archived=True), records=[])
        self.assertEqual(result.stage_candidate.stage, "已归档")
        self.assertEqual(result.grade_candidate.action, "clear")

    def test_manual_lock_preserves_stage(self):
        result = run(history=HistoryEvidence(manual_locked=True))
        self.assertEqual(result.stage_candidate.stage, "稳定期")

    def test_startup_receipt_count_excludes_earlier_sales(self):
        result = run(
            stage="启动期",
            history=HistoryEvidence(startup_start=END - timedelta(days=9)),
            records=[sales(d, 5, 100, 20) for d in calendar()],
        )
        self.assertEqual(result.startup_valid_days, 10)
        self.assertEqual(result.stage_candidate.stage, "启动期")
        self.assertEqual(result.grade_candidate.grade, "A")

    def test_no_receipt_no_startup_clock(self):
        result = run(stage="启动期")
        self.assertIsNone(result.startup_valid_days)
        self.assertEqual(result.stage_candidate.stage, "启动期")
        self.assertFalse(result.stage_candidate.ready)
        self.assertIn("FIRST_WFS_SELLABLE_DATE_MISSING", result.notes)

    def test_first_sellable_date_counts_without_receipt(self):
        r = run(
            stage="启动期",
            history=HistoryEvidence(first_positive_date=END - timedelta(days=9)),
            records=[sales(d, 5, 100, 20) for d in calendar()],
        )
        self.assertEqual(r.startup_valid_days, 10)
        self.assertEqual(r.stage_candidate.stage, "启动期")
        self.assertNotIn("FIRST_WFS_SELLABLE_DATE_MISSING", r.notes)

    def test_first_sellable_date_takes_precedence(self):
        r = run(
            stage="启动期",
            history=HistoryEvidence(
                first_positive_date=END - timedelta(days=9), startup_start=END - timedelta(days=1)
            ),
        )
        self.assertEqual(r.startup_valid_days, 10)

    def test_first_sellable_after_cutoff_does_not_start(self):
        r = run(
            stage="启动期", history=HistoryEvidence(first_positive_date=END + timedelta(days=1))
        )
        self.assertIsNone(r.startup_valid_days)
        self.assertFalse(r.stage_candidate.ready)
        self.assertEqual(r.stage_candidate.stage, "启动期")

    def test_first_sellable_30_valid_days_exits_to_slow(self):
        r = run(
            stage="启动期", history=HistoryEvidence(first_positive_date=END - timedelta(days=29))
        )
        self.assertEqual(r.startup_valid_days, 30)
        self.assertEqual(r.stage_candidate.stage, "滞销期")

    def test_first_sellable_29_valid_days_does_not_exit(self):
        r = run(
            stage="启动期", history=HistoryEvidence(first_positive_date=END - timedelta(days=28))
        )
        self.assertEqual(r.startup_valid_days, 29)
        self.assertEqual(r.stage_candidate.stage, "启动期")

    def test_first_sellable_manual_stage_still_protected(self):
        r = run(
            stage="启动期",
            history=HistoryEvidence(
                first_positive_date=END - timedelta(days=29), manual_locked=True
            ),
        )
        self.assertEqual(r.stage_candidate.stage, "启动期")
        self.assertEqual(r.stage_candidate.reason, "WORKFLOW_OR_MANUAL_PROTECTED")

    def test_mature_historical_no_stage(self):
        result = run(stage=None)
        self.assertEqual(result.stage_candidate.stage, "滞销期")
        self.assertEqual(result.grade_candidate.grade, "E")

    def test_historical_incomplete_not_forced_to_startup(self):
        result = run(stage=None, records=[])
        self.assertIsNone(result.stage_candidate.stage)

    def test_short_stockout_recovery(self):
        dates = calendar()
        stocks = [stock(d, 0 if 20 <= i < 28 else 100) for i, d in enumerate(dates)]
        result = run(
            stage="断货期",
            stocks=stocks,
            history=HistoryEvidence(
                stockout_previous_stage="滞销期", stockout_entered_at=dates[26]
            ),
        )
        self.assertEqual(result.stockout_observed_days, 8)
        self.assertEqual(result.stage_candidate.stage, "滞销期")

    def test_long_stockout_not_erased_by_later_short(self):
        dates = calendar(60)
        stocks = [stock(d, 0 if 3 <= i < 30 or 49 <= i < 57 else 100) for i, d in enumerate(dates)]
        result = run(
            stage="断货期",
            stocks=stocks,
            records=[sales(d) for d in dates],
            history=HistoryEvidence(stockout_previous_stage="稳定期", stockout_entered_at=dates[9]),
        )
        self.assertEqual(result.stockout_observed_days, 27)
        self.assertEqual(result.stage_candidate.stage, "修复期")

    def test_repair_completion_zero_sales(self):
        result = run(
            stage="修复期",
            history=HistoryEvidence(
                repair_entered_at=END - timedelta(days=14), repair_reasons=("stockout",)
            ),
        )
        self.assertEqual(result.repair_valid_days, 15)
        self.assertEqual(result.stage_candidate.stage, "滞销期")

    def test_legacy_monitor_repair_not_auto_migrated(self):
        result = run(
            stage="修复期",
            history=HistoryEvidence(
                repair_entered_at=END - timedelta(days=20), repair_reasons=("buybox_abnormal",)
            ),
        )
        self.assertEqual(result.stage_candidate.stage, "修复期")
        self.assertFalse(result.stage_candidate.ready)
        self.assertIn("LEGACY_MONITOR_REPAIR_REQUIRES_V3_MIGRATION_REVIEW", result.notes)

    def test_excluded_stage_clear_even_without_financial_rows(self):
        for stage in ("测品期", "清货期", "已归档"):
            self.assertEqual(run(stage=stage, records=[]).grade_candidate.action, "clear")

    def test_scope_unverified_estimate_never_publish(self):
        config = ListingGradeRuleConfig(v3=ListingEvaluationOptions(max_inferred_stock_days=3))
        result = run(stocks=[stock(d) for d in calendar()[:-1]], config=config)
        self.assertFalse(result.publication_allowed)
        self.assertIn(END, result.inferred_item_sales_dates)


if __name__ == "__main__":
    unittest.main()
