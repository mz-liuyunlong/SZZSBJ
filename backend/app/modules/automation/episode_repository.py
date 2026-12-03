"""Atomically persist one observed episode transition; never send a notification."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.episode import EpisodeState, EpisodeStatus, advance_episode
from app.modules.automation.run_repository import RunLease
from app.modules.automation.tri_state import Truth

SAFE_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


@dataclass(frozen=True, slots=True)
class PersistedTransition:
    instance_id: UUID
    state: EpisodeState
    transition_kind: str | None


@dataclass(frozen=True, slots=True)
class EpisodeHistoryEntry:
    history_id: UUID
    episode_no: int
    transition_kind: str
    old_state: str | None
    new_state: str
    occurrence_at: datetime


@dataclass(frozen=True, slots=True)
class EpisodeHistoryPage:
    items: tuple[EpisodeHistoryEntry, ...]
    next_cursor: tuple[datetime, UUID] | None


def list_episode_history(
    session: Session,
    *,
    instance_id: UUID,
    allowed_scope_keys: frozenset[str],
    limit: int = 50,
    before: tuple[datetime, UUID] | None = None,
) -> EpisodeHistoryPage:
    """Return bounded, scope-filtered transition summaries without evidence or keys.

    The service must derive allowed scopes from current IAM; HTTP callers must
    never supply this set themselves. This storage primitive grants no access.
    """
    if (
        not isinstance(instance_id, UUID)
        or not isinstance(allowed_scope_keys, frozenset)
        or not 1 <= len(allowed_scope_keys) <= 100
        or any(
            not isinstance(key, str) or not SAFE_KEY.fullmatch(key) for key in allowed_scope_keys
        )
        or type(limit) is not int
        or not 1 <= limit <= 100
        or (
            before is not None
            and (
                not isinstance(before, tuple)
                or len(before) != 2
                or not isinstance(before[0], datetime)
                or before[0].tzinfo is None
                or not isinstance(before[1], UUID)
            )
        )
    ):
        raise ContractError("INVALID_EPISODE_HISTORY_PAGE")
    cursor_predicate = (
        "AND (history.occurrence_at, history.id) < (:before_at, :before_id)" if before else ""
    )
    rows = session.execute(
        text(f"""
            SELECT history.id, history.episode_no, history.transition_kind,
                   history.old_state, history.new_state, history.occurrence_at
            FROM automation_instance_history AS history
            JOIN automation_instances AS instance ON instance.id = history.instance_id
            WHERE history.instance_id = :instance_id
              AND instance.scope_key = ANY(:scope_keys)
              {cursor_predicate}
            ORDER BY history.occurrence_at DESC, history.id DESC
            LIMIT :limit
        """),
        {
            "instance_id": instance_id,
            "scope_keys": list(allowed_scope_keys),
            "limit": limit + 1,
            **({"before_at": before[0], "before_id": before[1]} if before else {}),
        },
    ).all()
    page = rows[:limit]
    allowed_states = frozenset(state.value for state in EpisodeStatus)
    allowed_kinds = {"BASELINE", "ENTER", "RECOVER", "UNKNOWN", "OBSERVED", "ACK"}
    items = []
    for row in page:
        if (
            row.transition_kind not in allowed_kinds
            or row.new_state not in allowed_states
            or (row.old_state is not None and row.old_state not in allowed_states)
        ):
            raise ContractError("INVALID_PERSISTED_EPISODE_HISTORY")
        items.append(
            EpisodeHistoryEntry(
                row.id,
                row.episode_no,
                row.transition_kind,
                row.old_state,
                row.new_state,
                row.occurrence_at,
            )
        )
    next_cursor = (items[-1].occurrence_at, items[-1].history_id) if len(rows) > limit else None
    return EpisodeHistoryPage(tuple(items), next_cursor)


def record_episode_observation(
    session: Session,
    *,
    lease: RunLease,
    source_key: str,
    scope_key: str,
    object_key: str,
    truth: Truth,
    observation_key: str,
    observed_at: datetime,
    debounce_samples: int = 1,
) -> PersistedTransition:
    """Record state and redacted history inside the caller's run transaction.

    The exact active rule version, epoch and live run fence are checked under
    a row lock. A stale worker cannot change an instance. A caller must roll
    back the transaction if any later run validation fails.
    """
    if (
        not isinstance(lease, RunLease)
        or any(
            not isinstance(value, str) or not SAFE_KEY.fullmatch(value)
            for value in (source_key, scope_key, object_key, observation_key)
        )
        or not isinstance(truth, Truth)
        or not isinstance(observed_at, datetime)
        or observed_at.tzinfo is None
        or type(debounce_samples) is not int
        or not 1 <= debounce_samples <= 1000
    ):
        raise ContractError("INVALID_EPISODE_OBSERVATION")
    enabled = session.execute(
        text("""
            SELECT runtime_enabled FROM automation_settings
            WHERE singleton_key = 'global' FOR SHARE
        """)
    ).scalar_one_or_none()
    if enabled is not True:
        raise ContractError("AUTOMATION_RUNTIME_DISABLED")
    run = session.execute(
        text("""
            SELECT run.rule_version_id, run.epoch, version.rule_id,
                   version.definition->'root_source'->>'key' AS root_source_key
            FROM automation_runs AS run
            JOIN automation_rule_versions AS version ON version.id = run.rule_version_id
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            WHERE run.id = :run_id AND run.lease_token = :token
              AND run.fence = :fence AND run.lease_until > now()
              AND run.status IN ('LEASED', 'RUNNING') AND run.run_kind = 'evaluation'
              AND rule.status = 'active'
              AND rule.published_version_id = run.rule_version_id
              AND rule.activation_epoch = run.epoch
            FOR UPDATE OF run, rule
        """),
        {"run_id": lease.run_id, "token": lease.token, "fence": lease.fence},
    ).one_or_none()
    if run is None:
        raise ContractError("RUN_LEASE_LOST")
    if run.root_source_key != source_key:
        raise ContractError("EPISODE_SOURCE_MISMATCH")

    identity = {
        "rule_id": run.rule_id,
        "source_key": source_key,
        "scope_key": scope_key,
        "object_key": object_key,
    }
    instance = session.execute(
        text("""
            SELECT id, state, episode_no, last_truth, last_definite_state,
                   last_definite_truth, last_evaluation_key, last_evaluated_at,
                   consecutive_count, evaluated_version_id, activation_epoch
            FROM automation_instances
            WHERE rule_id = :rule_id AND source_key = :source_key
              AND scope_key = :scope_key AND object_key = :object_key
            FOR UPDATE
        """),
        identity,
    ).one_or_none()
    if instance is not None and (
        instance.evaluated_version_id != run.rule_version_id
        or instance.activation_epoch != run.epoch
    ):
        raise ContractError("EPISODE_VERSION_OR_EPOCH_CHANGED")
    prior = None
    if instance is not None:
        if instance.last_evaluation_key is None or instance.last_evaluated_at is None:
            raise ContractError("INVALID_PERSISTED_EPISODE")
        if instance.last_evaluation_key == observation_key and (
            instance.last_truth != truth.value or instance.last_evaluated_at != observed_at
        ):
            raise ContractError("EPISODE_OBSERVATION_CONFLICT")
        prior = EpisodeState(
            status=EpisodeStatus(instance.state),
            episode_no=instance.episode_no,
            last_definite_active=instance.last_definite_state == "ACTIVE",
            has_definite_baseline=instance.last_definite_truth is not None,
            last_observation_key=instance.last_evaluation_key,
            last_observed_at=instance.last_evaluated_at,
            consecutive_true=instance.consecutive_count,
        )
    transition = advance_episode(
        prior,
        truth=truth,
        observation_key=observation_key,
        observed_at=observed_at,
        debounce_samples=debounce_samples,
    )
    if instance is not None and prior == transition.state:
        return PersistedTransition(instance.id, transition.state, None)

    state = transition.state
    if transition.baseline:
        kind = "BASELINE"
    elif transition.enter:
        kind = "ENTER"
    elif transition.recover:
        kind = "RECOVER"
    elif truth is Truth.UNKNOWN:
        kind = "UNKNOWN"
    else:
        kind = "OBSERVED"
    definite_truth = (
        truth.value
        if truth is not Truth.UNKNOWN
        else (instance.last_definite_truth if instance else None)
    )
    definite_state = (
        ("ACTIVE" if state.last_definite_active else "NORMAL")
        if state.has_definite_baseline
        else None
    )
    instance_id = instance.id if instance else uuid4()
    values = {
        **identity,
        "id": instance_id,
        "version_id": run.rule_version_id,
        "epoch": run.epoch,
        "state": state.status.value,
        "episode_no": state.episode_no,
        "observed_at": observed_at,
        "observation_key": observation_key,
        "truth": truth.value,
        "definite_truth": definite_truth,
        "definite_state": definite_state,
        "consecutive": state.consecutive_true,
        "matched_at": observed_at if truth is Truth.TRUE else None,
        "recovered_at": observed_at if transition.recover else None,
        "enter": transition.enter,
    }
    if instance is None:
        inserted = session.execute(
            text("""
                INSERT INTO automation_instances (
                    id, rule_id, source_key, scope_key, object_key, state, episode_no,
                    evaluated_version_id, activation_epoch, last_evaluated_at,
                    observation_revision, last_truth, last_definite_truth,
                    last_definite_state, last_evaluation_key, consecutive_count,
                    first_match_at, last_match_at, recovered_at
                ) VALUES (
                    :id, :rule_id, :source_key, :scope_key, :object_key, :state, :episode_no,
                    :version_id, :epoch, :observed_at, :observation_key, :truth,
                    :definite_truth, :definite_state, :observation_key, :consecutive,
                    :matched_at, :matched_at, :recovered_at
                ) ON CONFLICT (rule_id, source_key, scope_key, object_key) DO NOTHING
                RETURNING id
            """),
            values,
        ).scalar_one_or_none()
        if inserted is None:
            raise ContractError("EPISODE_CONCURRENT_CREATE")
    else:
        session.execute(
            text("""
                UPDATE automation_instances
                SET state = :state, episode_no = :episode_no,
                    evaluated_version_id = :version_id, activation_epoch = :epoch,
                    last_evaluated_at = :observed_at,
                    observation_revision = :observation_key, last_truth = :truth,
                    last_definite_truth = :definite_truth,
                    last_definite_state = :definite_state,
                    last_evaluation_key = :observation_key,
                    first_match_at = COALESCE(first_match_at, :matched_at),
                    last_match_at = COALESCE(:matched_at, last_match_at),
                    recovered_at = COALESCE(:recovered_at, recovered_at),
                    ack_at = CASE WHEN :enter THEN NULL ELSE ack_at END,
                    ack_actor = CASE WHEN :enter THEN NULL ELSE ack_actor END,
                    last_reminder_slot = CASE WHEN :enter THEN NULL ELSE last_reminder_slot END,
                    consecutive_count = :consecutive, revision = revision + 1
                WHERE id = :id
            """),
            values,
        )
    session.execute(
        text("""
            INSERT INTO automation_instance_history (
                id, instance_id, episode_no, transition_key, transition_kind,
                rule_version_id, run_id, old_state, new_state, occurrence_at, evidence
            ) VALUES (
                :id, :instance_id, :episode_no, :transition_key, :kind,
                :version_id, :run_id, :old_state, :new_state, :observed_at, '{}'::jsonb
            )
        """),
        {
            "id": uuid4(),
            "instance_id": instance_id,
            "episode_no": state.episode_no,
            "transition_key": observation_key,
            "kind": kind,
            "version_id": run.rule_version_id,
            "run_id": lease.run_id,
            "old_state": instance.state if instance else None,
            "new_state": state.status.value,
            "observed_at": observed_at,
        },
    )
    return PersistedTransition(instance_id, state, kind)
