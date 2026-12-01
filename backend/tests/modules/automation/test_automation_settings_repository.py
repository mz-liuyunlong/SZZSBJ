from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.automation.contracts import ContractError
from app.modules.automation.settings_repository import (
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
