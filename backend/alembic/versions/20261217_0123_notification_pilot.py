"""Add durable rule activation and delivery audit for the notification pilot."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261217_0123_notification_pilot"
down_revision: str | Sequence[str] | None = "20261215_0122_woo_site_coverage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ops_notification_pilot",
        sa.Column("slot", sa.Boolean(), primary_key=True),
        sa.Column("activation_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("rule_snapshot", sa.JSON(), nullable=False),
        sa.Column("config_id", sa.Uuid(), nullable=False),
        sa.Column("chat_id", sa.String(128), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_by", sa.String(128), nullable=False),
        sa.Column("paused_at", sa.DateTime(timezone=True)),
        sa.Column("paused_by", sa.String(128)),
        sa.CheckConstraint("slot", name="ck_notification_pilot_single_slot"),
    )
    op.create_table(
        "ops_notification_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_key", sa.String(64), nullable=False, unique=True),
        sa.Column("source_run_id", sa.Uuid()),
        sa.Column("activation_id", sa.Uuid()),
        sa.Column("rule_id", sa.Uuid()),
        sa.Column("rule_version", sa.Integer()),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("chat_id", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.String(80)),
        sa.Column("provider_message_id", sa.String(128)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('queued','retry','sent','failed','unknown','blocked','skipped')",
            name="ck_notification_delivery_status",
        ),
        sa.CheckConstraint("attempts BETWEEN 0 AND 3", name="ck_notification_delivery_attempts"),
    )
    op.create_index(
        "ix_notification_delivery_due", "ops_notification_deliveries", ["status", "next_attempt_at"]
    )
    op.create_index(
        "ix_notification_delivery_chat_time",
        "ops_notification_deliveries",
        ["chat_id", "created_at"],
    )


def downgrade() -> None:
    connection = op.get_bind()
    for table in ("ops_notification_deliveries", "ops_notification_pilot"):
        if connection.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first():
            raise RuntimeError(
                "Notification pilot audit exists; pause the pilot and preserve its records"
            )
    op.drop_table("ops_notification_deliveries")
    op.drop_table("ops_notification_pilot")
