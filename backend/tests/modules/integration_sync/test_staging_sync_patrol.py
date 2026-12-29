from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from app.modules.integration_sync.schemas import SyncFailureData, SyncFailureRead
from scripts.staging_sync_patrol import approved_sources, main, scan

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def test_allowlist_ignores_new_sources_and_rejects_missing_or_restricted_sources():
    current = frozenset({"a", "new", "system:s", "shopify:s"})
    approved = {sha256(b"a").hexdigest()}
    assert approved_sources(current, approved) == {"a"}
    for invalid in ("missing", "system:s", "shopify:s"):
        with pytest.raises(ValueError):
            approved_sources(current, approved | {sha256(invalid.encode()).hexdigest()})
    with pytest.raises(ValueError):
        approved_sources(current, set())


def test_non_staging_denied(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(SystemExit):
        main()


def record(i):
    return SyncFailureData(
        items=[
            SyncFailureRead(
                run_id=UUID(int=i),
                provider="x",
                interface_key="y",
                status="failed",
                category="failed",
                occurred_at=NOW,
                time_source="finished_at",
                work_items_failed=1,
                retry_of_run_id=None,
            )
        ]
    )


def test_pages_and_offline_catchup():
    service = MagicMock()
    service.list_failures.side_effect = [
        (record(1), 2),
        (record(2), 2),
        (SyncFailureData(items=[]), 0),
    ]
    refs = frozenset({"approved"})
    assert len(scan(service, refs, NOW, NOW + timedelta(hours=25), 1)) == 2
    calls = service.list_failures.call_args_list
    assert [call.args[0].page for call in calls] == [1, 2, 1]
    assert calls[1].args[0].to_at == calls[2].args[0].from_at
    assert all(call.args[1] == refs for call in calls)


@pytest.mark.parametrize("second", [(record(1), 2), (record(2), 3), (SyncFailureData(items=[]), 2)])
def test_incomplete_or_duplicate_results_abort(second):
    service = MagicMock()
    service.list_failures.side_effect = [(record(1), 2), second]
    with pytest.raises(ValueError):
        scan(service, frozenset({"approved"}), NOW, NOW + timedelta(hours=1), 1)
