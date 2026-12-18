"""P1 notification quarantine records and the persistent maintenance write gate.

Downgrade fails closed while any quarantine record exists or while the maintenance
write gate is still on: these are rollback evidence and must not be dropped silently.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261218_0124_notification_quarantine"
down_revision: str | Sequence[str] | None = "20261215_0122_woo_site_coverage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

QUARANTINE = "ops_notification_rule_quarantine"
MAINTENANCE = "ops_notification_rule_maintenance"
MAINTENANCE_KEY = "notification_rule_write"
# Hard-coded copy of the application advisory-lock key so this migration stays
# independently executable without importing application code.
ADVISORY_LOCK_KEY = "notification_rule_quarantine"

STATUSES = (
    "'quarantined','restored','replaced','already_present','conflict',"
    "'conflict_kept_existing','conflict_restored_original'"
)


def upgrade() -> None:
    op.create_table(
        QUARANTINE,
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("original_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_key", sa.String(80), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("original_row", postgresql.JSONB(), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column(
            "quarantined_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "restore_status",
            sa.String(32),
            nullable=False,
            server_default="quarantined",
        ),
        sa.Column("restored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restored_by", sa.String(128), nullable=True),
        sa.Column("conflict_detail", postgresql.JSONB(), nullable=True),
        sa.CheckConstraint(
            f"restore_status IN ({STATUSES})",
            name="ck_ops_notification_rule_quarantine_status",
        ),
    )
    op.create_index(
        "ix_ops_notification_rule_quarantine_status",
        QUARANTINE,
        ["restore_status"],
    )
    op.create_table(
        MAINTENANCE,
        sa.Column("control_key", sa.String(80), primary_key=True),
        sa.Column(
            "maintenance_on",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("updated_by", sa.String(128), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
    )
    op.execute(
        f"INSERT INTO {MAINTENANCE} (control_key, maintenance_on, updated_by, reason) "
        f"VALUES ('{MAINTENANCE_KEY}', false, 'migration', 'initial')"
    )


def downgrade() -> None:
    connection = op.get_bind()
    # Take the same transaction-level advisory lock as the quarantine CLI and the
    # draft-write path before re-checking, so the check cannot race a concurrent
    # quarantine/maintenance write (review F-08).
    connection.execute(sa.text(f"SELECT pg_advisory_xact_lock(hashtext('{ADVISORY_LOCK_KEY}'))"))
    if connection.execute(sa.text(f"SELECT 1 FROM {QUARANTINE} LIMIT 1")).first():
        raise RuntimeError("NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT")
    state = connection.execute(
        sa.text(f"SELECT maintenance_on FROM {MAINTENANCE} WHERE control_key=:key"),
        {"key": MAINTENANCE_KEY},
    ).first()
    if state is None:
        raise RuntimeError("NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID")
    if state[0]:
        raise RuntimeError("NOTIFICATION_RULE_MAINTENANCE_ACTIVE")
    op.drop_table(MAINTENANCE)
    op.drop_table(QUARANTINE)
