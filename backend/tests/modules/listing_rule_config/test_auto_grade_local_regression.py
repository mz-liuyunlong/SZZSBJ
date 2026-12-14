"""Regression coverage for the local Listing auto-publication patch."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.modules.listing_rule_config import tasks
from app.modules.listing_rule_config.grade_publication import PROOF_KEY, PROOF_ORIGIN

CUTOFF = date(2026, 12, 6)


def _rows(attested):
    rows = []
    for i in range(14):
        row = SimpleNamespace(
            business_date_la=CUTOFF - timedelta(days=i),
            sales_amount=Decimal("100"),
            gross_profit_amount=Decimal("20"),
            cost_status="complete",
            missing_cost_codes_json=[],
            sales_currency_code="USD",
            gross_profit_currency_code="USD",
            ad_spend_currency_code="USD",
            ad_spend_amount=Decimal("1"),
            sem_ad_spend_amount=Decimal("0"),
            source_lineage_json={},
        )
        if attested:
            row.source_lineage_json[PROOF_KEY] = {
                "origin": PROOF_ORIGIN,
                "financial_complete": True,
                "advertising_complete": True,
                "zero_sales_coverage_confirmed": True,
                "evidence_sha256": "a" * 64,
            }
        rows.append(row)
    return rows


def test_verified_financial_grade_does_not_require_extra_proof():
    from app.modules.listing_rule_config.evaluation_rules import (
        FinancialInput,
        Rules,
        evaluate_grade,
    )
    from app.modules.listing_rule_config.financial_read_check import financial_day_issues

    rows = _rows(True)
    totals = {row.business_date_la: Decimal("100") for row in rows}

    def evaluate(records, ad_totals):
        inputs = [
            FinancialInput(
                row.business_date_la,
                row.sales_amount,
                row.gross_profit_amount,
                not financial_day_issues(row, all_stores_ad_totals=ad_totals),
            )
            for row in records
        ]
        return evaluate_grade("稳定期", inputs, cutoff=CUTOFF, rules=Rules())

    for attested in (True, False):
        result = evaluate(_rows(attested), totals)
        assert result.grade == "A" and (result.short_valid, result.medium_valid) == (7, 14)
    assert evaluate(rows + [rows[0]], totals).action == "pending"
    without_totals = evaluate(rows, {})
    assert without_totals.grade == "A"
    assert (without_totals.short_valid, without_totals.medium_valid) == (7, 14)
    # Missing cross-store totals cannot invalidate valid Item-level facts.
    # An actual invalid Item row still must not count or contribute profit.
    invalid = _rows(False)
    invalid[0].gross_profit_amount = Decimal("99999")
    invalid[0].sales_currency_code = None
    result = evaluate(invalid, {})
    assert result.grade == "A"
    assert (result.short_valid, result.medium_valid) == (6, 13)
    assert result.short_profit == Decimal("120")
    assert result.medium_profit == Decimal("260")
    for row in invalid[1:4]:
        row.sales_currency_code = None
    result = evaluate(invalid, {})
    assert result.action == "pending"
    assert result.reason == "FINANCIAL_COVERAGE_INSUFFICIENT"
    assert (result.short_valid, result.medium_valid) == (3, 10)


def test_lifecycle_gate_requires_same_completed_cutoff_and_rule():
    session = MagicMock()
    result = session.execute.return_value.mappings.return_value.first
    for state, cutoff, version, expected in (
        ("running", CUTOFF, 2, False),
        ("failed", CUTOFF, 2, False),
        ("succeeded", CUTOFF - timedelta(days=1), 2, False),
        ("succeeded", CUTOFF, 1, False),
        ("succeeded", CUTOFF, 2, True),
    ):
        result.return_value = {"status": state, "cutoff_date_la": cutoff, "rule_version": version}
        assert (
            tasks._lifecycle_ready(session, today=date(2026, 12, 8), cutoff=CUTOFF, version=2)
            is expected
        )
    result.return_value = None
    assert not tasks._lifecycle_ready(session, today=date(2026, 12, 8), cutoff=CUTOFF, version=2)
