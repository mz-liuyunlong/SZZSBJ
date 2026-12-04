"""Pure episode transition; persistence and delivery remain separate gates."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from app.modules.automation.contracts import ContractError
from app.modules.automation.tri_state import Truth


class EpisodeStatus(StrEnum):
    NORMAL = "NORMAL"
    ACTIVE = "ACTIVE"
    RECOVERED = "RECOVERED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class EpisodeState:
    status: EpisodeStatus
    episode_no: int
    last_definite_active: bool
    has_definite_baseline: bool
    last_observation_key: str
    last_observed_at: datetime
    consecutive_true: int = 0


@dataclass(frozen=True, slots=True)
class EpisodeTransition:
    state: EpisodeState
    enter: bool = False
    recover: bool = False
    baseline: bool = False


def advance_episode(
    prior: EpisodeState | None,
    *,
    truth: Truth,
    observation_key: str,
    observed_at: datetime,
    debounce_samples: int = 1,
) -> EpisodeTransition:
    """First observation is silent; only fresh definite transitions emit intents.

    The caller must use a trusted revision/slot for `observation_key`, persist
    state and intent atomically, and recheck scope before any outbound action.
    """
    if (
        not isinstance(truth, Truth)
        or not observation_key
        or observation_key != observation_key.strip()
        or observed_at.tzinfo is None
        or debounce_samples < 1
    ):
        raise ContractError("INVALID_EPISODE_OBSERVATION")
    if prior is not None:
        if prior.last_observation_key == observation_key:
            return EpisodeTransition(prior)
        if observed_at <= prior.last_observed_at:
            raise ContractError("STALE_EPISODE_OBSERVATION")

    if prior is None:
        if truth is Truth.TRUE:
            status, episode_no, active, consecutive = EpisodeStatus.ACTIVE, 1, True, 1
        elif truth is Truth.FALSE:
            status, episode_no, active, consecutive = EpisodeStatus.NORMAL, 0, False, 0
        else:
            status, episode_no, active, consecutive = EpisodeStatus.UNKNOWN, 0, False, 0
        return EpisodeTransition(
            EpisodeState(
                status,
                episode_no,
                active,
                truth is not Truth.UNKNOWN,
                observation_key,
                observed_at,
                consecutive,
            ),
            baseline=True,
        )

    common = dict(last_observation_key=observation_key, last_observed_at=observed_at)
    if truth is Truth.UNKNOWN:
        return EpisodeTransition(
            replace(prior, status=EpisodeStatus.UNKNOWN, consecutive_true=0, **common)
        )
    if truth is Truth.FALSE:
        recover = prior.last_definite_active
        return EpisodeTransition(
            replace(
                prior,
                status=EpisodeStatus.RECOVERED if recover else EpisodeStatus.NORMAL,
                last_definite_active=False,
                has_definite_baseline=True,
                consecutive_true=0,
                **common,
            ),
            recover=recover,
        )
    if not prior.has_definite_baseline:
        return EpisodeTransition(
            replace(
                prior,
                status=EpisodeStatus.ACTIVE,
                episode_no=1,
                last_definite_active=True,
                has_definite_baseline=True,
                consecutive_true=1,
                **common,
            ),
            baseline=True,
        )
    if prior.last_definite_active:
        return EpisodeTransition(replace(prior, status=EpisodeStatus.ACTIVE, **common))
    consecutive = prior.consecutive_true + 1
    if consecutive < debounce_samples:
        return EpisodeTransition(replace(prior, consecutive_true=consecutive, **common))
    return EpisodeTransition(
        replace(
            prior,
            status=EpisodeStatus.ACTIVE,
            episode_no=prior.episode_no + 1,
            last_definite_active=True,
            consecutive_true=consecutive,
            **common,
        ),
        enter=True,
    )
