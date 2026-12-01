from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.automation.contracts import ContractError
from app.modules.automation.episode import EpisodeStatus, advance_episode
from app.modules.automation.tri_state import Truth

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def step(prior, truth: Truth, number: int, debounce: int = 1):
    return advance_episode(
        prior,
        truth=truth,
        observation_key=f"synthetic-slot-{number}",
        observed_at=T0 + timedelta(hours=number),
        debounce_samples=debounce,
    )


def test_first_true_is_silent_and_unknown_does_not_recover() -> None:
    first = step(None, Truth.TRUE, 0)
    assert first.baseline and not first.enter
    assert first.state.status is EpisodeStatus.ACTIVE
    missing = step(first.state, Truth.UNKNOWN, 1)
    assert not missing.recover and missing.state.last_definite_active
    resumed = step(missing.state, Truth.TRUE, 2)
    assert resumed.state.episode_no == 1 and not resumed.enter
    recovered = step(resumed.state, Truth.FALSE, 3)
    assert recovered.recover and recovered.state.status is EpisodeStatus.RECOVERED
    reopened = step(recovered.state, Truth.TRUE, 4)
    assert reopened.enter and reopened.state.episode_no == 2


def test_debounce_and_duplicate_observation() -> None:
    first = step(None, Truth.FALSE, 0)
    one = step(first.state, Truth.TRUE, 1, debounce=2)
    assert not one.enter and one.state.consecutive_true == 1
    duplicate = step(one.state, Truth.TRUE, 1, debounce=2)
    assert duplicate.state == one.state and not duplicate.enter
    two = step(one.state, Truth.TRUE, 2, debounce=2)
    assert two.enter and two.state.episode_no == 1


def test_stale_observation_rejected() -> None:
    first = step(None, Truth.FALSE, 1)
    with pytest.raises(ContractError, match="STALE_EPISODE_OBSERVATION"):
        step(first.state, Truth.TRUE, 0)


def test_first_definite_after_unknown_is_still_silent_baseline() -> None:
    unknown = step(None, Truth.UNKNOWN, 0)
    first_definite = step(unknown.state, Truth.TRUE, 1)
    assert first_definite.baseline and not first_definite.enter
    assert first_definite.state.status is EpisodeStatus.ACTIVE
    assert first_definite.state.episode_no == 1
