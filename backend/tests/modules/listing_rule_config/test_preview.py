"""Safety checks for the provisional financial and stockout candidates."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig

CUTOFF = date(2026, 10, 24)


def test_openapi_contains_preview_route():
    from app.main import create_app

    assert "/api/listings/evaluation-preview" in create_app().openapi()["paths"]


def test_batch_input_limits_and_duplicates() -> None:
    from uuid import UUID

    from pydantic import ValidationError

    from app.modules.listing_rule_config.preview_router import ListingEvaluationBatchRequest

    listing_id = UUID("00000000-0000-0000-0000-000000000001")
    assert ListingEvaluationBatchRequest(listing_ids=[listing_id]).listing_ids == [listing_id]
    with pytest.raises(ValidationError):
        ListingEvaluationBatchRequest(listing_ids=[])
    with pytest.raises(ValidationError):
        ListingEvaluationBatchRequest(listing_ids=[listing_id] * 51)


def test_openapi_contains_batch_preview_route() -> None:
    from app.main import create_app

    assert "/api/listings/evaluation-preview/batch" in create_app().openapi()["paths"]


def test_current_listing_explanation_flag_off_and_partial_failure() -> None:
    from unittest.mock import MagicMock, patch
    from uuid import uuid4

    from starlette.requests import Request

    from app.core.api import ApiError
    from app.modules.listing_rule_config.preview import ListingEvaluationPreview
    from app.modules.listing_rule_config.preview_router import (
        ListingEvaluationBatchRequest,
        get_evaluation_preview_batch,
    )

    ids = [uuid4(), uuid4(), uuid4()]
    result = ListingEvaluationPreview(
        listing_id=ids[2], cutoff_la=CUTOFF, current_lifecycle="稳定期", current_grade="A"
    )
    session = MagicMock()
    evaluator = MagicMock()
    evaluator.explain.side_effect = [
        ApiError(code="NOT_FOUND", status_code=404),
        RuntimeError(),
        result,
    ]
    request = Request({"type": "http"})
    with (
        patch(
            "app.modules.listing_rule_config.preview_router.get_settings",
            return_value=SimpleNamespace(listing_evaluation_preview_enabled=False),
        ),
        patch(
            "app.modules.listing_rule_config.preview_router.ListingEvaluationPreviewService",
            return_value=evaluator,
        ),
        patch(
            "app.modules.listing_rule_config.preview_router.resolve_listing_cycle",
            return_value=SimpleNamespace(cutoff_date_la=CUTOFF),
        ),
    ):
        response = get_evaluation_preview_batch(
            request,
            ListingEvaluationBatchRequest(listing_ids=ids, explain_current=True),
            session,
            frozenset({"account-1"}),
        )
        assert response.data.items == [result]
        assert response.data.failures == {
            ids[0]: "NOT_FOUND",
            ids[1]: "LISTING_DIAGNOSTIC_READ_FAILED",
        }
        with pytest.raises(ApiError) as exc:
            get_evaluation_preview_batch(
                request,
                ListingEvaluationBatchRequest(listing_ids=[ids[0]]),
                session,
                frozenset({"account-1"}),
            )
        assert exc.value.code == "LISTING_EVALUATION_PREVIEW_DISABLED"
    session.commit.assert_not_called()
    session.add.assert_not_called()
    assert evaluator.explain.call_count == 3


def _calendar_preview_result(
    *, low_stock=False, archived=False, bad_currency=False, first_sellable=True
):
    from uuid import uuid4

    from app.modules.listing_rule_config.evaluation_engine import HistoryEvidence, evaluate_rows

    key = dict(source_account_ref="account-1", store_id="store-1", item_id="item-1")
    listing = SimpleNamespace(
        **key,
        id=uuid4(),
        msku="A",
        lifecycle_status="稳定期",
        product_grade="B",
        fulfillment_type="0",
    )
    dates = [CUTOFF - timedelta(days=i) for i in range(28)]
    stocks = [
        SimpleNamespace(
            **key, snapshot_date_la=d, wfs_available_quantity=Decimal(0 if low_stock else 100)
        )
        for d in dates
    ]
    sales = (
        [
            SimpleNamespace(
                **key,
                msku="A",
                business_date_la=d,
                sales_qty=Decimal(2),
                sales_amount=Decimal(100),
                gross_profit_amount=Decimal(20),
                ad_spend_amount=Decimal(0),
                sem_ad_spend_amount=Decimal(0),
                cost_status="complete",
                missing_cost_codes_json=[],
                sales_currency_code="USD",
                gross_profit_currency_code="USD",
                ad_spend_currency_code="USD",
            )
            for d in dates
        ]
        if first_sellable
        else []
    )
    if bad_currency:
        for row in sales[:bad_currency]:
            row.sales_currency_code = None
            row.gross_profit_amount = Decimal("99999")
    result = evaluate_rows(
        listing=listing,
        stock_rows=stocks if first_sellable else [],
        sales_rows=sales,
        all_stores_ad_totals=dict.fromkeys(dates, Decimal(0)),
        cutoff=CUTOFF,
        config=ListingGradeRuleConfig(),
        rule_version=0,
        history=HistoryEvidence(
            archived=archived,
            first_positive_date=(CUTOFF - timedelta(days=40) if first_sellable else None),
        ),
    )
    return listing, result


def test_calendar_preview_finance_keeps_real_missing_and_currency_errors():
    from app.modules.listing_rule_config.evaluation_publication import build_plan

    _, complete = _calendar_preview_result()
    assert build_plan(complete).grade == "A"
    _, invalid = _calendar_preview_result(bad_currency=True)
    assert "GRADE_CURRENCY_NOT_CONFIRMED_USD" in invalid.financial_issues
    assert invalid.grade_candidate.grade == "A"
    assert (invalid.grade_candidate.short_valid, invalid.grade_candidate.medium_valid) == (6, 13)
    assert invalid.grade_candidate.short_profit == Decimal("120")
    assert invalid.grade_candidate.medium_profit == Decimal("260")
    _, insufficient = _calendar_preview_result(bad_currency=4)
    assert insufficient.grade_candidate.action == "pending"
    assert insufficient.grade_candidate.reason == "FINANCIAL_COVERAGE_INSUFFICIENT"
    assert insufficient.grade_candidate.short_valid == 3
    _, unknown = _calendar_preview_result(first_sellable=False)
    assert unknown.grade_candidate.action == "pending"


def test_calendar_preview_calls_formal_engine_and_respects_actual_wfs(monkeypatch):
    from unittest.mock import MagicMock

    from app.modules.listing_rule_config import (
        calculation_cycle,
        evaluation_cycle,
        evaluation_engine,
    )
    from app.modules.listing_rule_config.preview import ListingEvaluationPreviewService

    listing, result = _calendar_preview_result(low_stock=True)
    assert result.stage_candidate.stage == "断货期"
    cycle = SimpleNamespace(config=ListingGradeRuleConfig(), rule_version=0, cutoff_date_la=CUTOFF)
    monkeypatch.setattr(calculation_cycle, "resolve_listing_cycle", lambda *a, **kw: cycle)
    engine = MagicMock(return_value=result)
    monkeypatch.setattr(evaluation_engine.ListingEvaluationEngine, "evaluate", engine)
    monkeypatch.setattr(
        evaluation_cycle,
        "read_workflow",
        lambda *a, **kw: SimpleNamespace(blocks_calculation=False),
    )
    session = MagicMock()
    session.scalar.return_value = listing
    preview = ListingEvaluationPreviewService(session).evaluate_calendar(
        listing_id=listing.id, account_refs=frozenset({listing.source_account_ref}), cutoff=CUTOFF
    )
    assert preview.lifecycle_candidate == "断货期"
    assert preview.current_lifecycle == "稳定期"
    assert preview.grade_candidate is None
    assert preview.cutoff_la == CUTOFF and not preview.published
    assert engine.call_args.kwargs["rule_version"] == 0
    assert engine.call_args.kwargs["account_refs"] == frozenset({listing.source_account_ref})
    session.commit.assert_not_called()
    session.add.assert_not_called()


def test_calendar_preview_archive_is_not_rated():
    from app.modules.listing_rule_config.evaluation_publication import build_plan

    _, result = _calendar_preview_result(archived=True)
    plan = build_plan(result)
    assert plan.stage == "已归档" and plan.grade_action == "clear"
