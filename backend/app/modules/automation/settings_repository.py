"""Transaction-scoped automation policy storage; no activation or outbound API."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError


@dataclass(frozen=True, slots=True)
class RuntimeSwitches:
    runtime_enabled: bool = False
    outbound_enabled: bool = False
    revision: int = 0


def read_runtime_switches(session: Session) -> RuntimeSwitches:
    """Missing or incomplete configuration is disabled, never implicitly on."""
    row = session.execute(
        text("""
        SELECT runtime_enabled, global_outbound_enabled, revision
        FROM automation_settings WHERE singleton_key = 'global'
    """)
    ).one_or_none()
    if row is None:
        return RuntimeSwitches()
    if row.runtime_enabled is None or row.global_outbound_enabled is None:
        raise ContractError("AUTOMATION_SETTINGS_INCOMPLETE")
    return RuntimeSwitches(
        bool(row.runtime_enabled), bool(row.global_outbound_enabled), int(row.revision)
    )


def initialize_disabled_settings(session: Session, *, actor_ref: str) -> RuntimeSwitches:
    """Idempotently create the disabled singleton in the caller's transaction."""
    if not actor_ref or actor_ref != actor_ref.strip():
        raise ContractError("ACTOR_REQUIRED")
    session.execute(
        text("""
            INSERT INTO automation_settings (
                id, singleton_key, runtime_enabled, global_outbound_enabled,
                created_by, updated_by
            ) VALUES (:id, 'global', false, false, :actor, :actor)
            ON CONFLICT (singleton_key) DO NOTHING
        """),
        {"id": uuid4(), "actor": actor_ref},
    )
    return read_runtime_switches(session)
