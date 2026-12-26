"""Index types_small for the filter dropdown without blocking normal writes."""

import sqlalchemy as sa

from alembic import op

revision = "20261226_0151_types_small"
down_revision = "20261226_0150_types_large"
branch_labels = depends_on = None

_TABLE = "fact_settlement_order_lines"
_INDEX = "ix_fact_settlement_order_lines_types_small"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            _TABLE,
            ["source_account_ref", "transaction_types"],
            postgresql_where=sa.text(
                "is_current IS TRUE AND octet_length(transaction_types::text) <= 768"
            ),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    destination = op.get_context().opts.get("destination_rev")
    if destination is not None and destination != down_revision:
        op.drop_index(_INDEX, table_name=_TABLE)
        return
    with op.get_context().autocommit_block():
        op.drop_index(_INDEX, table_name=_TABLE, postgresql_concurrently=True)
