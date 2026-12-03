"""Independent new-product manual remarks; no existing tables or records modified."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261203_0107_np_performance_remarks"
down_revision: str | Sequence[str] | None = "20261201_0106_walmart_sem_ads"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
TABLE = "manual_new_product_performance_remarks"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("store_id", sa.String(128), nullable=False),
        sa.Column("item_id", sa.String(128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("remark", sa.Text(), nullable=False),
        sa.Column("before_remark", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("source_account_ref", "store_id", "item_id", "version"),
        sa.CheckConstraint("version > 0", name="ck_np_remark_version"),
        sa.CheckConstraint("length(remark) <= 500", name="ck_np_remark_length"),
    )


def downgrade() -> None:
    # Never discard user-authored remarks or their modification history.
    if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("REFUSE destructive downgrade: new-product remarks exist")
    op.drop_table(TABLE)
