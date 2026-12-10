from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.integrations.lingxing.security import canonical_json
from app.modules.integration_sync.execution_registry import execution_time_limits
from app.modules.integration_sync.wfs_recovery import WfsResumePage, wfs_retry_chain


def test_only_wfs_gets_longer_execution_budget() -> None:
    assert execution_time_limits("lingxing", "wfsProfitOrder") == (43080, 43200)
    assert execution_time_limits("lingxing", "productList") == (21480, 21600)


def test_resume_anchor_checks_rows_and_total() -> None:
    rows = [{"uniqueId": "a"}]
    page = WfsResumePage(uuid4(), uuid4(), 2, 1, sha256(canonical_json(rows).encode()).hexdigest())
    payload = {"code": 0, "data": {"totalCount": 2, "dataList": rows}}
    assert page.matches(payload)
    assert page.matches({**payload, "requestId": "fresh"})
    assert not page.matches({"code": 0, "data": {"totalCount": 3, "dataList": rows}})
    assert not page.matches(
        {"code": 0, "data": {"totalCount": 2, "dataList": [{"uniqueId": "b"}]}}
    )


def test_retry_chain_rejects_cross_account() -> None:
    session = Mock()
    scope = dict(
        provider="lingxing",
        interface_key="wfsProfitOrder",
        interface_id=uuid4(),
        source_account_ref="account-a",
        window_start=datetime(2026, 10, 1, tzinfo=UTC),
        window_end=datetime(2026, 10, 2, tzinfo=UTC),
    )
    parent = SimpleNamespace(id=uuid4(), status="failed", retry_of_run_id=None, **scope)
    run = SimpleNamespace(id=uuid4(), retry_of_run_id=parent.id, **scope)
    session.get.return_value = parent
    assert wfs_retry_chain(session, run) == [parent]
    parent.source_account_ref = "account-b"
    with pytest.raises(ValueError, match="SYNC_WFS_V2_RETRY_SCOPE_INVALID"):
        wfs_retry_chain(session, run)
