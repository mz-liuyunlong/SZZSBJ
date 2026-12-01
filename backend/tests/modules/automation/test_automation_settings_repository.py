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
    with pytest.raises(ContractError, match="ACTOR_REQUIRED"):
        initialize_disabled_settings(session, actor_ref=" ")
    session.execute.return_value.one_or_none.return_value = SimpleNamespace(
        runtime_enabled=False, global_outbound_enabled=False, revision=1
    )
    assert initialize_disabled_settings(session, actor_ref="synthetic-actor") == RuntimeSwitches(
        False, False, 1
    )
    assert session.execute.call_count == 2
