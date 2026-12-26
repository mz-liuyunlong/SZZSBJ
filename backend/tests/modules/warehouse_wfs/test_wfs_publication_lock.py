"""The published WFS rates and the daily MART must share one transaction lock."""

from datetime import date
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("account", ["primary", "other-account"])
def test_wfs_and_daily_mart_share_the_account_lock(account):
    from app.modules.integration_sync.data_pages_sem_source import (
        lock_operating_mart,
        lock_sem_mart,
    )

    session = Mock()
    lock_operating_mart(session, account)
    lock_sem_mart(session, account, date(2025, 1, 1))
    lock_sem_mart(session, account, date(2026, 12, 20))
    assert session.execute.call_count == 3
    for call in session.execute.call_args_list:
        statement, params = call.args
        assert " ".join(str(statement).lower().split()) == (
            "select pg_advisory_xact_lock(hashtextextended(:key,0))"
        )
        assert params == {"key": f"data-pages-sem-mart:{account}"}


def test_wfs_conflict_check_is_inside_the_lock(monkeypatch):
    from app.modules.base_data_linkage import release_policy
    from app.modules.integration_sync import data_pages_sem_source
    from app.modules.warehouse_wfs import billing_mode, operating_rates

    session = Mock()
    sequence = []
    monkeypatch.setattr(release_policy, "allow_wfs_period_write", lambda: True)
    monkeypatch.setattr(
        data_pages_sem_source,
        "lock_operating_mart",
        lambda db, account: sequence.append(("lock", db, account)),
    )

    def conflict(db, account, store, rows):
        sequence.append(("check", db, account))
        return []

    monkeypatch.setattr(billing_mode, "protected_days", conflict)
    assert operating_rates.save_batch(session, "sample", "store", [{"item": "test"}]) == 0
    assert sequence == [("lock", session, "sample"), ("check", session, "sample")]
    session.execute.assert_not_called()
