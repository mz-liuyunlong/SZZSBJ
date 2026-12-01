from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.modules.automation.contracts import ContractError
from app.modules.automation.settings_repository import (
    IsolatedQuotaPolicy,
    IsolatedRetentionPolicy,
    RuntimeSwitches,
    initialize_disabled_settings,
    read_runtime_switches,
)


def test_missing_settings_fail_closed() -> None:
    session = MagicMock()
    session.execute.return_value.one_or_none.return_value = None
    assert read_runtime_switches(session) == RuntimeSwitches()


def test_initialization_requires_actor_and_never_enables_switches() -> None:
    session = MagicMock()
    with pytest.raises(ContractError, match="INVALID_SETTINGS_COMMAND"):
        initialize_disabled_settings(session, actor_ref=" ", request_id="synthetic-request")
    with pytest.raises(ContractError, match="INVALID_SETTINGS_COMMAND"):
        initialize_disabled_settings(session, actor_ref="synthetic-actor", request_id=" ")
    inserted = MagicMock()
    inserted.scalar_one_or_none.return_value = "synthetic-settings-id"
    audit = MagicMock()
    read = MagicMock()
    read.one_or_none.return_value = SimpleNamespace(
        runtime_enabled=False, global_outbound_enabled=False, revision=1
    )
    session.execute.side_effect = [inserted, audit, read]
    assert initialize_disabled_settings(
        session, actor_ref="synthetic-actor", request_id="synthetic-request"
    ) == RuntimeSwitches(False, False, 1)
    assert session.execute.call_count == 3
    assert "automation_audit_events" in str(session.execute.call_args_list[1].args[0])


def test_existing_settings_are_not_reaudited() -> None:
    session = MagicMock()
    insert = MagicMock()
    insert.scalar_one_or_none.return_value = None
    read = MagicMock()
    read.one_or_none.return_value = SimpleNamespace(
        runtime_enabled=False, global_outbound_enabled=False, revision=1
    )
    session.execute.side_effect = [insert, read]
    assert initialize_disabled_settings(
        session, actor_ref="synthetic-actor", request_id="synthetic-request"
    ) == RuntimeSwitches(False, False, 1)
    assert session.execute.call_count == 2


def test_isolated_policy_values_are_typed_and_bounded() -> None:
    assert (
        IsolatedQuotaPolicy(
            source_chunk_rows=500,
            source_query_timeout_seconds=30,
            max_objects_per_run=10_000,
        ).source_chunk_rows
        == 500
    )
    assert (
        IsolatedRetentionPolicy(
            preview_detail_days=7,
            run_detail_days=90,
            audit_summary_days=365,
        ).run_detail_days
        == 90
    )
    with pytest.raises(ValidationError):
        IsolatedQuotaPolicy(
            source_chunk_rows="500",  # type: ignore[arg-type]
            source_query_timeout_seconds=30,
            max_objects_per_run=10_000,
        )
    with pytest.raises(ValidationError):
        IsolatedRetentionPolicy(
            preview_detail_days=0,
            run_detail_days=90,
            audit_summary_days=365,
        )
    with pytest.raises(ValidationError, match="CHUNK_EXCEEDS_RUN_LIMIT"):
        IsolatedQuotaPolicy(
            source_chunk_rows=500,
            source_query_timeout_seconds=30,
            max_objects_per_run=100,
        )
    with pytest.raises(ValidationError, match="INVALID_RETENTION_ORDER"):
        IsolatedRetentionPolicy(
            preview_detail_days=90,
            run_detail_days=7,
            audit_summary_days=365,
        )
