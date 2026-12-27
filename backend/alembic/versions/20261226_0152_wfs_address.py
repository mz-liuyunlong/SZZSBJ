"""WFS shipping address book and archive usage."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261226_0152_wfs_address"
down_revision = "20261226_0151_types_small"
branch_labels = depends_on = None


def common(manual):
    return [
        sa.Column("account", sa.String(128), primary_key=True),
        sa.Column("store_id", sa.String(128), primary_key=True),
        sa.Column("address_id", sa.Uuid(), primary_key=manual, nullable=False),
        sa.Column("address", JSONB(), nullable=False),
    ]


def upgrade():
    op.create_table(
        "evt_wfs_address_added",
        *common(True),
        sa.Column("actor_uid", sa.String(128), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "fact_wfs_address_usage",
        *common(False),
        sa.Column("shipment_id", sa.String(128), primary_key=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_id", sa.String(80), nullable=False),
    )


def downgrade():
    for table in ("evt_wfs_address_added", "fact_wfs_address_usage"):
        if op.get_bind().execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first():
            raise RuntimeError("Archive the WFS address history before downgrade")
    op.drop_table("fact_wfs_address_usage")
    op.drop_table("evt_wfs_address_added")
