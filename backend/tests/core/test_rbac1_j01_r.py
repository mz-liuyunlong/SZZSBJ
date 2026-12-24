from datetime import UTC, datetime, timedelta

import pytest

from app.core.api import ApiError
from app.modules.finance_cashflow.models import FinanceCashLineEvent
from app.modules.finance_cashflow.review_evidence import validate_review


def history(*steps):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        FinanceCashLineEvent(kind=k, actor=a, created_at=start + timedelta(seconds=n))
        for n, (k, a) in enumerate(steps)
    ]


@pytest.mark.parametrize(
    "actor,kind,steps",
    [
        ("1", "review1_pass", []),
        ("1", "review1_reject", []),
        ("2", "review2_pass", [("review1_pass", "2")]),
        ("2", "review2_reject", [("review1_pass", "2")]),
        ("3", "review2_pass", [("review1_pass", "2"), ("review1_undo", "4")]),
        ("3", "review1_pass", [("set_category", "3"), ("auto_reset", "system")]),
        ("3", "review2_pass", [("review1_pass", "1")]),
        ("3", "review2_pass", []),
    ],
)
def test_duties_cannot_be_combined(actor, kind, steps):
    with pytest.raises(ApiError):
        validate_review(actor, kind, {"1"}, history(*steps))


def test_three_people_and_resubmission():
    validate_review("2", "review1_pass", {"1"}, [])
    validate_review("3", "review2_pass", {"1"}, history(("review1_pass", "2")))
    validate_review(
        "3",
        "review2_pass",
        {"1"},
        history(("review1_pass", "2"), ("review2_reject", "3"), ("review1_pass", "4")),
    )


def test_missing_evidence_and_timestamp_ties():
    for uploaders in [set(), {"legacy"}, {"1", "2"}]:
        with pytest.raises(ApiError):
            validate_review("2", "review1_pass", uploaders, [])
    events = history(("review1_undo", "3"), ("review1_pass", "2"))
    events[1].created_at = events[0].created_at
    with pytest.raises(ApiError):
        validate_review("3", "review2_pass", {"1"}, events)
