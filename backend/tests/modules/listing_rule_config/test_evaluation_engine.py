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
        self.assertEqual((rules.short_min_valid, rules.medium_min_valid), (3, 6))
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

    def test_global_ad_totals_are_not_an_item_rating_gate(self):
        result = run(totals={d: D(0) for d in calendar()})
        self.assertEqual(result.financial_issues, ())
        self.assertEqual(result.grade_candidate.grade, "E")
        missing = run(totals={})
        self.assertEqual(missing.financial_issues, ())
        self.assertEqual(missing.grade_candidate.grade, "E")

    def test_item_sales_cannot_debit_wfs_stock(self):
        days = calendar()
        stocks = [stock(d, 20) for d in days[:-2]]
        records = [sales(d) for d in days[:-2]] + [sales(days[-2], 5), sales(END, 3)]
        result = run(stocks=stocks, records=records)
        self.assertEqual(
            [r.effective_stock for r in result.effective_days[-3:]], [D(20), None, None]
        )
        self.assertEqual(result.inferred_item_sales_dates, ())
        self.assertEqual(result.effective_days[-1].note, "WFS_ONLY_SALES_NOT_VERIFIED")
        self.assertFalse(result.publication_allowed)

    def test_real_stock_overrides_no_double_debit(self):
        days = calendar()
        stocks = [stock(d, 20) for d in days[:-2]] + [stock(END, 100)]
        records = [sales(d) for d in days[:-2]] + [sales(days[-2], 5), sales(END, 3)]
        result = run(stocks=stocks, records=records)
        self.assertIsNone(result.effective_days[-2].effective_stock)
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

    def test_zero_sales_alone_cannot_prove_wfs_stock(self):
        result = run(stocks=[stock(d, 8) for d in calendar()[:-1]])
        self.assertIsNone(result.effective_days[-1].effective_stock)
        self.assertEqual(result.effective_days[-1].source, "unknown")
        self.assertEqual(result.stage_candidate.turnover.weighted_daily, D(0))

    def test_inference_horizon_does_not_authorize_mixed_sales(self):
        config = ListingGradeRuleConfig(v3=ListingEvaluationOptions(max_inferred_stock_days=1))
        result = run(stocks=[stock(d, 20) for d in calendar()[:-2]], config=config)
        self.assertIsNone(result.effective_days[-2].effective_stock)
        self.assertIsNone(result.effective_days[-1].effective_stock)
        self.assertEqual(result.effective_days[-1].note, "WFS_ONLY_SALES_NOT_VERIFIED")

    def test_mixed_sales_exceeding_wfs_stock_are_not_wfs_evidence(self):
        days = calendar()
        result = run(
            stocks=[stock(d, 2) for d in days[:-1]],
            records=[sales(d) for d in days[:-1]] + [sales(END, 5)],
        )
        self.assertEqual(result.effective_days[-1].source, "unknown")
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

    def test_historical_incomplete_defaults_to_startup_without_a_clock(self):
        result = run(stage=None, records=[])
        self.assertEqual(result.stage_candidate.stage, "启动期")
        self.assertIn("DEFAULT_STARTUP_FALLBACK", result.notes)
        self.assertIsNone(result.startup_valid_days)
        self.assertEqual(result.grade_candidate.action, "pending")

    def test_locked_mature_start_does_not_fall_back_on_missing_sales(self):
        result = run(
            stage=None,
            records=[],
            history=HistoryEvidence(first_positive_date=END - timedelta(days=29)),
        )
        self.assertNotEqual(result.stage_candidate.stage, "启动期")
        self.assertNotIn("DEFAULT_STARTUP_FALLBACK", result.notes)
        self.assertEqual(result.stage_candidate.turnover.weighted_daily, D(0))
        self.assertEqual(result.grade_candidate.grade, "E")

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

    def test_monitor_repair_waits_for_verified_recovery(self):
        result = run(
            stage="修复期",
            history=HistoryEvidence(
                repair_entered_at=END - timedelta(days=20), repair_reasons=("buybox_abnormal",)
            ),
        )
        self.assertEqual(result.stage_candidate.stage, "修复期")
        self.assertFalse(result.stage_candidate.ready)
        self.assertIn("MONITOR_RECOVERY_PENDING:buybox_abnormal", result.notes)

    def test_excluded_stage_clear_even_without_financial_rows(self):
        for stage in ("测品期", "清货期", "已归档"):
            self.assertEqual(run(stage=stage, records=[]).grade_candidate.action, "clear")

    def test_scope_unverified_stock_remains_unknown(self):
        config = ListingGradeRuleConfig(v3=ListingEvaluationOptions(max_inferred_stock_days=3))
        result = run(stocks=[stock(d) for d in calendar()[:-1]], config=config)
        self.assertFalse(result.publication_allowed)
        self.assertEqual(result.inferred_item_sales_dates, ())
        self.assertIsNone(result.effective_days[-1].effective_stock)
        self.assertEqual(result.effective_days[-1].source, "unknown")


if __name__ == "__main__":
    unittest.main()


# Phase 10B: the SKU business identity may initialize a new Listing, but can
# never donate the other Listing's launch clock or operating grade.
def test_normal_sku_new_link_is_not_default_fallback():
    r = run(
        stage=None,
        stocks=[],
        records=[],
        history=HistoryEvidence(sku_operating_since=END - timedelta(days=100)),
    )
    assert r.stage_candidate.stage == "启动期"
    assert r.stage_candidate.ready
    assert "SKU_OPERATING_STARTUP_INHERITED" in r.notes
    assert "DEFAULT_STARTUP_FALLBACK" not in r.notes
    assert r.startup_valid_days is None
    assert r.grade_candidate.action == "pending"


def test_future_sibling_date_does_not_establish_normal_sku():
    r = run(
        stage=None,
        stocks=[],
        records=[],
        history=HistoryEvidence(sku_operating_since=END + timedelta(days=1)),
    )
    assert r.stage_candidate.stage == "启动期"
    assert "DEFAULT_STARTUP_FALLBACK" in r.notes
    assert "SKU_OPERATING_STARTUP_INHERITED" not in r.notes
    assert r.startup_valid_days is None


def test_stale_precommercial_label_requires_current_sku_evidence():
    for stage in ("测品期", "打品期"):
        r = run(
            stage=stage,
            stocks=[],
            records=[],
            history=HistoryEvidence(workflow_verified_absent=True),
        )
        assert r.current_stage == stage
        assert r.stage_candidate.stage == "启动期"
        assert r.stage_candidate.ready
        assert "DEFAULT_STARTUP_FALLBACK" in r.notes
        assert "STALE_PRECOMMERCIAL_STAGE_REEVALUATED" in r.notes


def test_stale_precommercial_manual_lock_is_preserved():
    r = run(
        stage="测品期",
        stocks=[],
        records=[],
        history=HistoryEvidence(workflow_verified_absent=True, manual_locked=True),
    )
    assert r.stage_candidate.stage == "测品期"
    assert "DEFAULT_STARTUP_FALLBACK" not in r.notes


def test_sibling_age_never_replaces_target_launch_date():
    r = run(
        stage=None,
        history=HistoryEvidence(
            first_positive_date=END - timedelta(days=2),
            sku_operating_since=END - timedelta(days=100),
        ),
    )
    assert r.stage_candidate.stage == "启动期"
    assert r.startup_valid_days == 3
    assert "DEFAULT_STARTUP_FALLBACK" not in r.notes


def test_missing_workflow_evidence_is_not_a_verified_absence():
    r = run(stage="打品期", stocks=[], records=[], history=HistoryEvidence())
    assert r.stage_candidate.stage == "打品期"
    assert "DEFAULT_STARTUP_FALLBACK" not in r.notes


def test_phase10d5_historical_recovery_uses_actual_calendar_date():
    dates = calendar(65)
    recovery = dates[-4]
    rows = [stock(d, 0 if recovery - timedelta(days=25) <= d < recovery else 20) for d in dates]
    result = run(stage="稳定期", stocks=rows, history=HistoryEvidence(first_positive_date=dates[0]))
    assert result.current_stage == "稳定期"
    assert result.stage_candidate.stage == "修复期"
    assert result.stage_candidate.reason == "HISTORICAL_LONG_STOCKOUT_RECOVERY"
    assert result.repair_valid_days == 4
    assert "HISTORICAL_STOCKOUT_RECOVERY_DATE:" + recovery.isoformat() in result.notes
    assert "stockout" in result.stage_candidate.repair_causes


def test_phase10d5_old_recovery_is_not_reopened():
    dates = calendar(80)
    recovery = dates[-15]
    rows = [stock(d, 0 if recovery - timedelta(days=25) <= d < recovery else 20) for d in dates]
    result = run(stage="稳定期", stocks=rows, history=HistoryEvidence(first_positive_date=dates[0]))
    assert result.stage_candidate.stage != "修复期"
    assert not any(note.startswith("HISTORICAL_STOCKOUT_RECOVERY_DATE:") for note in result.notes)


def test_phase10d5_protected_stage_not_overwritten():
    dates = calendar(65)
    recovery = dates[-4]
    rows = [stock(d, 0 if recovery - timedelta(days=25) <= d < recovery else 20) for d in dates]
    for stage in ("测品期", "打品期", "清货期", "已归档"):
        result = run(
            stage=stage, stocks=rows, history=HistoryEvidence(first_positive_date=dates[0])
        )
        assert result.stage_candidate.stage == stage
    result = run(
        stage="稳定期",
        stocks=rows,
        history=HistoryEvidence(first_positive_date=dates[0], manual_locked=True),
    )
    assert result.stage_candidate.stage == "稳定期"
