"""Index current settlement batches for period navigation."""

import sqlalchemy as sa

from alembic import op

revision = "20261227_0153_period_batches"
down_revision = "20261227_0152_wfs_po_lookup"
branch_labels = depends_on = None

_TABLE = "fact_settlement_order_lines"
_INDEX = "ix_settlement_order_current_period_batches"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            _TABLE,
            [
                "store_id",
                "period_key",
                "source_account_ref",
                "calc_version",
                "bill_month",
                "created_at",
            ],
            postgresql_where=sa.text("is_current IS TRUE"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    # Keep multi-revision rollbacks atomic, as in 0149.
    destination = op.get_context().opts.get("destination_rev")
    if destination is not None and destination != down_revision:
        op.drop_index(_INDEX, table_name=_TABLE)
        return
    with op.get_context().autocommit_block():
        op.drop_index(_INDEX, table_name=_TABLE, postgresql_concurrently=True)
