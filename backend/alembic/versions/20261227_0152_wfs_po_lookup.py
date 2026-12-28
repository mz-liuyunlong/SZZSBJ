"""Index bill PO lookups for WFS fee lines without changing attribution."""

import sqlalchemy as sa

from alembic import op

revision = "20261227_0152_wfs_po_lookup"
down_revision = "20261226_0152_wfs_address"
branch_labels = depends_on = None

_TABLE = "ods_lingxing_walmart_bill_lines"
_INDEX = "ix_walmart_bill_lines_customer_by_po"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            _TABLE,
            ["source_account_ref", "store_id", "purchase_order_no"],
            postgresql_include=["customer_order_no", "delete_flag"],
            postgresql_where=sa.text("customer_order_no IS NOT NULL"),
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
