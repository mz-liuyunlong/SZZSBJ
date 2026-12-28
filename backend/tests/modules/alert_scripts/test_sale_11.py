from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import permutations
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.modules.alert_scripts.sale_11 import (
    Fill,
    Listing,
    Log,
    candidate_preview,
    decide_fills,
    fill_window,
)
from app.modules.alert_scripts.sale_11_repository import load_fill_decision, load_preview

KEY = ("a", "store", "123")
DAY = date(2026, 12, 23)
ITEM = Listing(KEY, "abc", "D", Decimal("0.0001"), None, False)
LOG = Log(KEY, "abc", "manual", 1, DAY)


@pytest.mark.parametrize(
    "fields",
    [
        {"grade": "C"},
        {"grade": None},
        {"available": None},
        {"available": Decimal(0)},
        {"available": Decimal("-1")},
        {"available": Decimal("NaN")},
        {"archived": True},
        *({"lifecycle": s} for s in ("测品期", "清货期", "断货期", "已归档")),
    ],
)
def test_exclusions(fields):
    assert not candidate_preview([replace(ITEM, **fields)], [LOG]).matches


def test_archive_veto_and_empty_logs():
    archived = replace(ITEM, archived=True)
    for rows in ([ITEM, archived], [archived, ITEM]):
        assert not candidate_preview(rows, []).matches
    preview = candidate_preview([ITEM], [])
    assert preview.matches == {KEY: ()}
    assert preview.covered == 0


def test_keys_and_scope():
    invalid = [(None, "store", "123"), ("a", " ", "123"), ("a", "store", "")]
    keys = [*invalid, ("b", "store", "123"), ("a", "other", "123"), ("a", "store", "0123")]
    preview = candidate_preview(
        [ITEM, *(replace(ITEM, key=k) for k in invalid)],
        [replace(LOG, key=k, row_id=i) for i, k in enumerate(keys)],
    )
    assert preview.matches == {KEY: ()}
    assert preview.diagnostics["missing_listing_key"] == 3
    assert preview.diagnostics["missing_log_key"] == 3
    assert preview.diagnostics["outside_candidates"] == 3


def test_coverage_distinct_days_and_source_ids():
    other = replace(ITEM, key=("a", "other", "123"))
    event = replace(LOG, source="system")
    later = replace(LOG, day=date(2026, 12, 24), row_id=2)
    preview = candidate_preview([ITEM, ITEM, other], [later, LOG, LOG, event])
    assert preview.matches == {KEY: (LOG, event, later), other.key: ()}
    assert preview.covered == 1
    assert preview.days == {KEY: (DAY, later.day), other.key: ()}
    assert preview.diagnostics["duplicate_log"] == preview.diagnostics["duplicate_listing"] == 1
    assert not preview.ambiguous_mskus


def test_sku_diagnostics_do_not_override_identity():
    other = replace(ITEM, key=("a", "store", "456"), grade="A")
    mismatch = replace(LOG, msku="different")
    preview = candidate_preview([ITEM, other], [mismatch, replace(LOG, key=other.key, row_id=2)])
    assert preview.ambiguous_mskus == {("a", "store", "abc"): ("123", "456")}
    assert preview.msku_mismatches == {("manual", 1)}
    assert preview.matches == {KEY: (mismatch,)}
    assert candidate_preview([replace(ITEM, msku=None)], [LOG]).covered == 1


@pytest.mark.parametrize("include_system", [False, True])
def test_conflict_permutations_and_source_isolation(include_system):
    other = replace(ITEM, key=("a", "store", "456"))
    manual = (LOG, replace(LOG), replace(LOG, key=other.key))
    system = (replace(LOG, source="system"),) if include_system else ()
    for rows in permutations(manual + system):
        preview = candidate_preview([ITEM, other], rows)
        assert preview.diagnostics["duplicate_log"] == 1
        assert preview.diagnostics["conflicting_log_ids"] == 1
        assert preview.matches == {KEY: system, other.key: ()}
        assert preview.covered == len(system)
        assert preview.days == {KEY: (DAY,) if system else (), other.key: ()}


def test_conflicting_identity_quarantined():
    preview = candidate_preview([ITEM], [LOG, replace(LOG, key=("b", "store", "123"))])
    assert preview.covered == 0
    assert preview.diagnostics["conflicting_log_ids"] == 1


def test_query_projection_and_bounds():
    conn = Mock()
    key = dict(source_account_ref="a", store_id="store", item_id="123", msku="abc")
    conn.execute.side_effect = [
        [
            SimpleNamespace(
                **key,
                product_grade="D",
                lifecycle_status=None,
                wfs_available_quantity=Decimal(1),
                archived=False,
            )
        ],
        [SimpleNamespace(**key, source="manual", row_id=1, day=DAY)],
    ]
    assert load_preview(conn, DAY, DAY).matches == {KEY: (LOG,)}
    listing, logs = conn.execute.call_args_list
    for col in ("source_account_ref", "store_id", "item_id"):
        assert f"a.{col} = l.{col}" in str(listing.args[0])
    assert "a.is_archived" in str(listing.args[0])
    assert logs.args[1] == {"start": DAY, "end": DAY}
    sql = str(logs.args[0])
    assert "log_date BETWEEN :start AND :end" in sql
    assert "event_date BETWEEN :start AND :end" in sql
    assert "UNION ALL" in sql and "log_content" not in sql


def test_invalid_bounds_and_unavailable_logs():
    conn = Mock()
    with pytest.raises(ValueError):
        load_preview(conn, date(2026, 12, 24), DAY)
    conn.execute.assert_not_called()
    conn.execute.side_effect = [[], RuntimeError("missing table")]
    with pytest.raises(RuntimeError, match="missing table"):
        load_preview(conn, DAY, DAY)


def test_multiple_skus_one_candidate():
    rows = [ITEM, replace(ITEM, msku="xyz")]
    result = candidate_preview(rows, [LOG])
    assert result.multiple_listing_mskus == {KEY: ("abc", "xyz")}
    assert result.matches == {KEY: (LOG,)}
    assert not result.msku_mismatches


# Notification is Dec 26 00:30 in Beijing but still Dec 25 UTC.
NOTIFY = datetime(2026, 12, 25, 16, 30, tzinfo=UTC)
START = datetime(2026, 12, 21, 16, tzinfo=UTC)
TICK = timedelta(microseconds=1)
FILL = Fill(KEY, "manual", 1, True, START)


@pytest.mark.parametrize("source", ["manual", "legacy"])
@pytest.mark.parametrize(
    "stamp, inside",
    [
        (START - TICK, False),
        (START, True),
        (START + TICK, True),
        (NOTIFY - TICK, True),
        (NOTIFY, True),
        (NOTIFY + TICK, False),
    ],
)
def test_fill_window(source, stamp, inside):
    assert fill_window(NOTIFY) == (START, NOTIFY)
    row = replace(FILL, source=source, first_filled_at=stamp)
    result = decide_fills([ITEM], [row, row], NOTIFY, complete=True)
    assert result.excluded == ({KEY} if inside else set())
    assert result.eligible == (set() if inside else {KEY})
    assert not result.pending


def test_fill_naive_notification_rejected():
    with pytest.raises(ValueError):
        fill_window(NOTIFY.replace(tzinfo=None))


def test_fill_requires_exact_keys_and_preserves_candidate_rules():
    for key in [("b", "store", "123"), ("a", "other", "123"), ("a", "store", "0123")]:
        result = decide_fills([ITEM], [replace(FILL, key=key)], NOTIFY, complete=True)
        assert result.eligible == {KEY}
    assert not decide_fills([replace(ITEM, grade="B")], [], NOTIFY, complete=True).eligible
    assert decide_fills([replace(ITEM, msku="different")], [FILL], NOTIFY).excluded == {KEY}


def test_fill_missing_keys_only_hold_compatible_candidates():
    other = replace(ITEM, key=("a", "other", "123"))
    result = decide_fills(
        [ITEM, other], [replace(FILL, key=(None, "store", "123"))], NOTIFY, complete=True
    )
    assert result.pending == {KEY: {"missing_key"}}
    assert result.eligible == {other.key}


def test_fill_conflicts_and_independent_proof():
    ambiguous = replace(FILL, first_filled_at=None)
    for pair in permutations([FILL, ambiguous]):
        result = decide_fills([ITEM], pair, NOTIFY, complete=True)
        assert result.pending == {KEY: {"conflicting_id"}}
        assert not result.eligible and not result.excluded
        proof = replace(FILL, source="legacy")
        resolved = decide_fills([ITEM], (*pair, proof), NOTIFY)
        assert resolved.excluded == {KEY} and not resolved.pending


def test_fill_automatic_and_empty_ignored():
    blank = replace(
        FILL,
        has_content=False,
        first_filled_at=None,
        revision=1,
        created_at=START,
        updated_at=START,
    )
    rows = [replace(FILL, source="system"), blank]
    assert decide_fills([ITEM], rows, NOTIFY, complete=True).eligible == {KEY}
    assert not decide_fills([ITEM], [], NOTIFY).eligible


def manual_row(**overrides):
    content = overrides.pop("log_content", "今日无运营")
    return SimpleNamespace(
        **(
            dict(
                source_account_ref="a",
                store_id="store",
                item_id="123",
                msku="different",
                source_kind="manual",
                id=1,
                total_rows=1,
                has_content=bool(content.strip()),
                revision=1,
                created_at=START,
                updated_at=START,
                status="draft",
            )
            | overrides
        )
    )


def fill_connection(logs, total=1):
    conn = Mock()
    listing = SimpleNamespace(
        source_account_ref="a",
        store_id="store",
        item_id="123",
        msku="abc",
        product_grade="D",
        wfs_available_quantity=Decimal(1),
        lifecycle_status=None,
        archived=False,
        total_rows=total,
    )
    conn.execute.side_effect = [[listing], logs]
    return conn


def test_fill_first_nonempty_draft_does_not_require_action_or_submission():
    conn = fill_connection([manual_row()])
    result = load_fill_decision(conn, NOTIFY, sources_complete=True)
    assert result.excluded == {KEY}
    sql = str(conn.execute.call_args_list[1].args[0]).lower()
    assert "ops_manual_operation_logs" in sql and "ops_system_operation_events" not in sql
    assert "log_date" not in sql and "where" not in sql and "limit" not in sql
    assert "count(m.id) over" in sql
    assert "btrim(m.log_content, :whitespace) <> '' as has_content" in sql
    trim = conn.execute.call_args_list[1].args[1]["whitespace"]
    assert not " \t\n\u3000\xa0".strip(trim)
    assert "今日无运营".strip(trim)


@pytest.mark.parametrize(
    "fields",
    [
        dict(revision=2, created_at=START - TICK, updated_at=NOTIFY),
        dict(revision=3, updated_at=NOTIFY + TICK),
        dict(revision=1, updated_at=NOTIFY),
        dict(created_at=START.replace(tzinfo=None), updated_at=START.replace(tzinfo=None)),
        dict(source_kind="legacy", revision=0, source_updated_at=START.replace(tzinfo=None)),
    ],
)
def test_fill_unproven_first_save_is_pending(fields):
    conn = fill_connection([manual_row(**fields)])
    result = load_fill_decision(conn, NOTIFY, sources_complete=True)
    assert KEY in result.pending and not result.eligible and not result.excluded


def test_fill_blank_draft_and_after_cutoff():
    for row in [
        manual_row(log_content=" \t　"),
        manual_row(created_at=NOTIFY + TICK, updated_at=NOTIFY + TICK),
    ]:
        result = load_fill_decision(fill_connection([row]), NOTIFY, sources_complete=True)
        assert result.eligible == {KEY}


def test_fill_only_complete_confirmed_zero_can_qualify():
    zero = [SimpleNamespace(id=None, total_rows=0)]
    assert load_fill_decision(fill_connection(zero), NOTIFY, sources_complete=True).eligible == {
        KEY
    }
    assert KEY in load_fill_decision(fill_connection(zero), NOTIFY).pending
    assert (
        KEY in load_fill_decision(fill_connection(zero, 2), NOTIFY, sources_complete=True).pending
    )


def test_fill_failed_or_truncated_reads_never_qualify():
    def interrupted():
        yield manual_row()
        raise RuntimeError("stream lost")

    for logs in [
        RuntimeError("unavailable"),
        interrupted(),
        [],
        [manual_row(total_rows=2, log_content="")],
        [manual_row(log_content=""), manual_row(id=2, total_rows=2, log_content="")],
        [manual_row(id=None, log_content="")],
        [manual_row(has_content=None)],
    ]:
        result = load_fill_decision(fill_connection(logs), NOTIFY, sources_complete=True)
        assert KEY in result.pending and not result.eligible and result.query_issue
    conn = Mock()
    conn.execute.side_effect = RuntimeError("listing unavailable")
    result = load_fill_decision(conn, NOTIFY, sources_complete=True)
    assert not result.eligible and result.query_issue == "query_failed"


def test_fill_proven_save_overrides_uncertain_history():
    rows = [
        manual_row(id=1, total_rows=2, source_kind="legacy", revision=0),
        manual_row(id=2, total_rows=2, created_at=NOTIFY, updated_at=NOTIFY),
    ]
    result = load_fill_decision(fill_connection(rows), NOTIFY, sources_complete=True)
    assert result.excluded == {KEY} and not result.pending and not result.eligible


def test_fill_conflicting_products_hold_both():
    other = replace(ITEM, key=("a", "store", "456"))
    conflict = replace(FILL, key=other.key)
    result = decide_fills([ITEM, other], [FILL, conflict], NOTIFY, complete=True)
    assert set(result.pending) == {KEY, other.key}
    assert not result.eligible and not result.excluded


def test_fill_clear_overwrites_only_copy_of_initial_content():
    row = manual_row()
    before = load_fill_decision(fill_connection([row]), NOTIFY, sources_complete=True)
    assert before.excluded == {KEY}
    # _save_one overwrites the same id and increments the revision.
    row.has_content = bool("  ".strip())
    row.updated_at = NOTIFY - TICK
    row.revision += 1
    after = load_fill_decision(fill_connection([row]), NOTIFY, sources_complete=True)
    assert after.pending == {KEY: {"blank_history_unknown"}}
    assert not after.eligible and not after.excluded
    # A separately proven first save still excludes even if the current body is blank.
    proof = replace(FILL, has_content=False, revision=2)
    assert decide_fills([ITEM], [proof], NOTIFY, complete=True).excluded == {KEY}


@pytest.mark.parametrize(
    "fields",
    [
        dict(revision=2),
        dict(revision=2, created_at=START - TICK, updated_at=NOTIFY),
        dict(revision=3, updated_at=NOTIFY + TICK),
        dict(revision=1, updated_at=NOTIFY),
        dict(revision=0, source_kind="legacy"),
        dict(revision=None),
    ],
)
def test_fill_blank_without_first_version_proof(fields):
    conn = fill_connection([manual_row(log_content=" ", **fields)])
    result = load_fill_decision(conn, NOTIFY, sources_complete=True)
    assert result.pending == {KEY: {"blank_history_unknown"}}
    assert not result.eligible


def test_fill_first_blank_then_cross_window_refill():
    row = manual_row(log_content="", created_at=START - TICK, updated_at=START - TICK)
    assert load_fill_decision(fill_connection([row]), NOTIFY, sources_complete=True).eligible == {
        KEY
    }
    row.has_content = True
    row.revision += 1
    row.updated_at = NOTIFY
    result = load_fill_decision(fill_connection([row]), NOTIFY, sources_complete=True)
    assert result.pending == {KEY: {"manual_time_unknown"}}


def test_fill_version_conflict_same_timestamps():
    blank = manual_row(log_content="", total_rows=2)
    edited = manual_row(log_content="", total_rows=2, revision=2)
    for pair in permutations([blank, edited]):
        result = load_fill_decision(fill_connection(pair), NOTIFY, sources_complete=True)
        assert "conflicting_id" in result.pending[KEY]
        assert not result.eligible and not result.excluded


def test_fill_listing_missing_stream_vs_zero_witness():
    for rows, issue in [
        ([], "incomplete_listings"),
        ([SimpleNamespace(total_rows=0, present=None)], None),
    ]:
        conn = Mock()
        conn.execute.side_effect = [rows, [SimpleNamespace(id=None, total_rows=0)]]
        result = load_fill_decision(conn, NOTIFY, sources_complete=True)
        assert result.query_issue == issue
        assert not result.eligible
        sql = str(conn.execute.call_args_list[0].args[0]).lower()
        assert "count(l.present) over" in sql and "left join" in sql
