"""Transaction-scoped aggregation window identity; no delivery or scheduling."""

from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.settings_repository import read_runtime_switches

_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


def open_aggregation_window(
    session: Session,
    *,
    rule_version_id: UUID,
    epoch: int,
    action_key: str,
    recipient_key: str,
    channel_id: UUID,
    scope_key: str,
    group_key: str,
    window_start: datetime,
    window_end: datetime,
) -> UUID | None:
    """Get one open window for an exact active rule and ready channel.

    A reused identity with a changed end is a conflict. All writes stay in the
    caller's transaction; this does not enqueue an action or send a message.
    """
    if (
        not isinstance(rule_version_id, UUID)
        or not isinstance(channel_id, UUID)
        or type(epoch) is not int
        or epoch < 0
        or any(
            not isinstance(key, str) or not _KEY.fullmatch(key)
            for key in (action_key, recipient_key, scope_key, group_key)
        )
        or not isinstance(window_start, datetime)
        or window_start.tzinfo is None
        or not isinstance(window_end, datetime)
        or window_end.tzinfo is None
        or window_end <= window_start
    ):
        raise ContractError("INVALID_AGGREGATION_WINDOW")
    if not read_runtime_switches(session).runtime_enabled:
        return None
    params = {
        "id": uuid4(),
        "version_id": rule_version_id,
        "epoch": epoch,
        "action_key": action_key,
        "recipient_key": recipient_key,
        "channel_id": channel_id,
        "scope_key": scope_key,
        "group_key": group_key,
        "window_start": window_start,
        "window_end": window_end,
    }
    inserted = session.execute(
        text("""
            INSERT INTO automation_aggregation_windows (
                id, rule_version_id, epoch, action_key, recipient_key,
                channel_id, scope_key, group_key, window_start, window_end,
                status
            )
            SELECT :id, version.id, :epoch, :action_key, :recipient_key,
                   channel.id, :scope_key, :group_key, :window_start,
                   :window_end, 'OPEN'
            FROM automation_rule_versions AS version
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            JOIN automation_channels AS channel ON channel.id = :channel_id
            WHERE version.id = :version_id AND rule.status = 'active'
              AND rule.published_version_id = version.id
              AND rule.activation_epoch = :epoch
              AND channel.enabled = true AND channel.readiness = 'ready'
              AND EXISTS (
                  SELECT 1 FROM automation_settings
                  WHERE singleton_key = 'global' AND runtime_enabled = true
              )
            ON CONFLICT (
                rule_version_id, epoch, action_key, recipient_key,
                channel_id, scope_key, group_key, window_start
            ) DO NOTHING
            RETURNING id
        """),
        params,
    ).scalar_one_or_none()
    if inserted is not None:
        return inserted
    existing = session.execute(
        text("""
            SELECT win.id, win.window_end, win.status
            FROM automation_aggregation_windows AS win
            JOIN automation_rule_versions AS version
              ON version.id = win.rule_version_id
            JOIN automation_rules AS rule ON rule.id = version.rule_id
            JOIN automation_channels AS channel ON channel.id = win.channel_id
            WHERE win.rule_version_id = :version_id
              AND win.epoch = :epoch AND win.action_key = :action_key
              AND win.recipient_key = :recipient_key
              AND win.channel_id = :channel_id
              AND win.scope_key = :scope_key AND win.group_key = :group_key
              AND win.window_start = :window_start
              AND rule.status = 'active'
              AND rule.published_version_id = version.id
              AND rule.activation_epoch = win.epoch
              AND channel.enabled = true AND channel.readiness = 'ready'
        """),
        params,
    ).one_or_none()
    if existing is None:
        return None
    if existing.window_end != window_end:
        raise ContractError("AGGREGATION_WINDOW_IDENTITY_CONFLICT")
    if existing.status != "OPEN":
        raise ContractError("AGGREGATION_WINDOW_NOT_OPEN")
    return existing.id
