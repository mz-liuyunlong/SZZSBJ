from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from app.modules.new_products.performance_progress_sort import (
    ProgressEvidence,
    elapsed_for_display,
    rank_keys,
)

TODAY = date(2026, 12, 3)
FIRST = date(2026, 11, 20)


def evidence(days, *, version=3, first=FIRST, has_elapsed=True):
    return ProgressEvidence(
        first,
        {"rule_version": version},
        {"source": "new_products_authority_v2", "rule_version": version, "dimensions": {}},
        has_elapsed,
        days,
    )


def value(source=None, local=None, final=None, status=None, first=FIRST):
    return elapsed_for_display(first, source, local, final, status, TODAY, 3)


def test_calendar_days_and_missing():
    assert value() == 14
    assert value(first=None) is None
    assert value(first=date(2026, 12, 4)) is None
    assert value(first=TODAY) == 1


def test_saved_days_override_calendar_even_if_purchased():
    assert value(evidence("7"), status="approved") == 7
    assert value(evidence(None), status="approved") is None
    assert value(evidence(None, has_elapsed=False), status="approved") == 14


def test_separate_local_authority_only_when_workflow_allows():
    assert value(evidence(9), evidence(5)) == 5
    assert value(evidence(9), evidence(5), status="submitted") == 9
    assert value(evidence(9), evidence(5, version=2)) == 9
    assert value(evidence(9), evidence(None)) is None


def test_frozen_exact_snapshot_and_unknown():
    def frozen(days):
        return SimpleNamespace(
            snapshot={"score": {"facts": {"elapsed_days": days}, "evaluation": {}}},
            legacy_facts=None,
            decided_at=None,
        )

    assert value(evidence(99), evidence(5), final=frozen(3)) == 3
    assert value(final=frozen(None)) is None


def test_legacy_frozen_date_is_la_not_today():
    final = SimpleNamespace(
        snapshot=None,
        legacy_facts={"first_wfs_available_date_la": "2026-11-20"},
        decided_at=datetime(2026, 11, 22, 3, tzinfo=UTC),
    )
    assert value(first=None, final=final) == 2
    assert value(evidence(99), final=final) == 2


def test_rank_is_global_stable_and_missing_last_in_both_directions():
    values = {("a", "store", str(i).zfill(3)): Decimal(120 - i) for i in range(120)}
    missing = ("a", "other-store", "000")
    values[missing] = None
    tied = ("a", "another-store", "000")
    values[tied] = Decimal(120)
    asc = rank_keys(values, "asc")
    desc = rank_keys(values, "desc")
    assert asc[0] == ("a", "store", "119")
    assert desc[0] == tied
    assert desc[1] == ("a", "store", "000")
    assert asc[-1] == desc[-1] == missing
    assert len(set(asc[:50]) & set(asc[50:100])) == 0
    assert set(asc) == set(desc) == set(values)
