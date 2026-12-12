"""Unit tests for authoritative Daily Sales inputs and publication guards."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.modules.listing_rule_config.financial_read_check import (
    financial_day_issues,
    financial_window_issues,
)
from app.modules.listing_rule_config.grade_publication import PROOF_KEY, PROOF_ORIGIN

CUTOFF = date(2026, 12, 6)


def _row(**changes):
    values = dict(
        business_date_la=CUTOFF,
        sales_amount=Decimal("100"),
        gross_profit_amount=Decimal("20"),
        cost_status="complete",
        missing_cost_codes_json=[],
        sales_currency_code="USD",
        gross_profit_currency_code="USD",
        ad_spend_currency_code="USD",
        ad_spend_amount=Decimal("0"),
        sem_ad_spend_amount=Decimal("0"),
        source_lineage_json={
            PROOF_KEY: {
                "origin": PROOF_ORIGIN,
                "financial_complete": True,
                "advertising_complete": True,
                "zero_sales_coverage_confirmed": True,
                "evidence_sha256": "a" * 64,
            }
        },
    )
    values.update(changes)
    return SimpleNamespace(**values)


def _issues(row, total=Decimal("100")):
    return financial_day_issues(row, all_stores_ad_totals={row.business_date_la: total})


def test_explicit_zero_allowed_with_positive_global_total_and_no_extra_marker():
    assert _issues(_row()) == ()
    assert _issues(_row(source_lineage_json={})) == ()
    assert _issues(_row(), Decimal("0")) == ()
    assert "GRADE_ALL_STORE_AD_TOTAL_INVALID" in _issues(_row(), Decimal("-1"))
    assert "GRADE_ALL_STORE_AD_TOTAL_INCONSISTENT" in _issues(
        _row(ad_spend_amount=Decimal("1")), Decimal("0")
    )
    assert "GRADE_ALL_STORE_AD_TOTAL_UNAVAILABLE" in _issues(_row(), None)


def test_missing_cost_ad_and_currency_not_treated_as_zero():
    reasons = _issues(
        _row(
            sales_amount=None,
            gross_profit_amount=None,
            cost_status="missing",
            ad_spend_amount=None,
            sem_ad_spend_amount=None,
            sales_currency_code=None,
        )
    )
    assert {
        "GRADE_SALES_AMOUNT_MISSING_OR_INVALID",
        "GRADE_GROSS_PROFIT_MISSING_OR_INVALID",
        "GRADE_COST_INCOMPLETE",
        "GRADE_SP_AMOUNT_MISSING_OR_INVALID",
        "GRADE_SEM_AMOUNT_MISSING_OR_INVALID",
        "GRADE_CURRENCY_NOT_CONFIRMED_USD",
    } <= set(reasons)
    assert "GRADE_COST_INCOMPLETE" in _issues(_row(missing_cost_codes_json=None))


def test_negative_and_nonfinite_values_not_usable():
    assert "GRADE_SP_AMOUNT_MISSING_OR_INVALID" in _issues(_row(ad_spend_amount=Decimal("-1")))
    assert "GRADE_SALES_AMOUNT_MISSING_OR_INVALID" in _issues(_row(sales_amount=Decimal("NaN")))


def test_window_does_not_invent_missing_days_or_hide_duplicate_identity():
    row = _row()
    result = financial_window_issues(
        [row, row, _row(business_date_la=CUTOFF + timedelta(days=1))],
        cutoff=CUTOFF,
        medium_days=14,
        all_stores_ad_totals={CUTOFF: Decimal("100")},
    )
    assert result == ("DUPLICATE_FINANCIAL_DATES", "GRADE_FINANCIAL_DATES_MISSING")


def test_shared_publisher_uses_same_read_only_checks():
    rows = [_row(business_date_la=CUTOFF - timedelta(days=i)) for i in range(14)]
    totals = {row.business_date_la: Decimal("100") for row in rows}
    assert _calendar_financial_result(rows, totals).grade == "A"
    for row in rows:
        row.source_lineage_json = {}
    result = _calendar_financial_result(rows, totals)
    assert result.grade == "A" and result.action == "publish"
    assert (result.short_valid, result.medium_valid) == (7, 14)
    assert all(row.source_lineage_json == {} for row in rows)
    assert _calendar_financial_result(rows, {}).action == "pending"
    assert _calendar_financial_result(rows[:-1], totals).action == "pending"
    assert _calendar_financial_result(rows + [rows[0]], totals).action == "pending"


def test_shared_publisher_handles_nan_without_crashing_or_filling_zero():
    rows = [
        _row(business_date_la=CUTOFF - timedelta(days=i), sales_amount=Decimal("NaN"))
        for i in range(14)
    ]
    totals = {row.business_date_la: Decimal("100") for row in rows}
    result = _calendar_financial_result(rows, totals)
    assert result.action == "pending" and result.grade is None and result.medium_valid == 0
    assert all(row.sales_amount.is_nan() for row in rows)


def _calendar_financial_result(rows, totals):
    from app.modules.listing_rule_config.evaluation_rules import (
        FinancialInput,
        Rules,
        evaluate_grade,
    )

    inputs = [
        FinancialInput(
            row.business_date_la,
            row.sales_amount,
            row.gross_profit_amount,
            not financial_day_issues(row, all_stores_ad_totals=totals),
        )
        for row in rows
    ]
    return evaluate_grade("稳定期", inputs, cutoff=CUTOFF, rules=Rules())
