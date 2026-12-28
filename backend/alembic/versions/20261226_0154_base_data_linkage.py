"""Operating data change intents and work queue (no data backfill).

Revision ID: 20261226_0154_base_data_linkage
Revises: 20261225_0132_alert_script_state
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "20261226_0154_base_data_linkage"
down_revision: str | Sequence[str] | None = "20261225_0132_alert_script_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INTENT_TABLE = "gov_base_data_change_intents"
WORK_TABLE = "gov_base_data_recalc_work"


def _state_columns():
    return (
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("claimed_generation", sa.BigInteger(), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('queued','running','done','failed')", name="status"),
        sa.CheckConstraint("generation >= 1 AND attempts >= 0", name="generation_attempts"),
        sa.CheckConstraint(
            "(status = 'running' AND claim_token IS NOT NULL "
            "AND claimed_generation IS NOT NULL AND lease_until IS NOT NULL "
            "AND heartbeat_at IS NOT NULL) OR "
            "(status <> 'running' AND claim_token IS NULL "
            "AND claimed_generation IS NULL AND lease_until IS NULL "
            "AND heartbeat_at IS NULL)",
            name="claim_state",
        ),
    )


def upgrade() -> None:
    op.create_table(
        INTENT_TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("source_event_key", sa.String(255), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("old_scope", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=True),
        sa.Column("new_scope", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=True),
        sa.Column("cursor_date", sa.Date(), nullable=True),
        *_state_columns(),
        sa.UniqueConstraint(
            "source_account_ref",
            "source_kind",
            "source_event_key",
            name="uq_base_data_intent_event",
        ),
        sa.Index("ix_base_data_intent_claim", "source_account_ref", "status", "not_before"),
        sa.Index("ix_base_data_intent_lease", "source_account_ref", "status", "lease_until"),
    )

    op.create_table(
        WORK_TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("target_kind", sa.String(32), nullable=False),
        sa.Column("scope_key", sa.String(128), nullable=False),
        sa.Column("last_intent_id", sa.Uuid(), sa.ForeignKey(f"{INTENT_TABLE}.id"), nullable=False),
        *_state_columns(),
        sa.UniqueConstraint(
            "source_account_ref", "target_kind", "scope_key", name="uq_base_data_work_scope"
        ),
        sa.CheckConstraint(
            "target_kind IN ('operating_day','listing_current','product_current')",
            name="target_kind",
        ),
        sa.Index("ix_base_data_work_claim", "source_account_ref", "status", "not_before"),
        sa.Index("ix_base_data_work_lease", "source_account_ref", "status", "lease_until"),
    )


def downgrade() -> None:
    # A code rollback must not delete persisted work or audit evidence.
    bind = op.get_bind()
    for name in (WORK_TABLE, INTENT_TABLE):
        if bind.execute(sa.text(f"SELECT 1 FROM {name} LIMIT 1")).first() is not None:
            raise RuntimeError("BASE_LINKAGE_DOWNGRADE_NONEMPTY")
    op.drop_table(WORK_TABLE)
    op.drop_table(INTENT_TABLE)
