"""State rows for the first scheduled alert-script batch (staging only until approved).

Revision ID: 20261225_0132_alert_script_state
Revises: 20261227_0153_period_batches
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261225_0132_alert_script_state"
down_revision: str | Sequence[str] | None = "20261227_0153_period_batches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ops_alert_script_runs",
        sa.Column("rule_code", sa.String(32), nullable=False),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "summary",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("rule_code", "run_date"),
    )
    op.create_table(
        "ops_alert_script_marks",
        sa.Column("rule_code", sa.String(32), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("marked_on", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("rule_code", "object_key"),
    )


def downgrade() -> None:
    op.drop_table("ops_alert_script_marks")
    op.drop_table("ops_alert_script_runs")
