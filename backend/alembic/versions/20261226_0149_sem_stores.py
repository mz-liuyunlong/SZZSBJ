"""Index sem_stores for the filter dropdown without blocking normal writes."""

import sqlalchemy as sa

from alembic import op

revision = "20261226_0149_sem_stores"
down_revision = "20261225_0148_permissions_only"
branch_labels = depends_on = None

_TABLE = "ods_lingxing_walmart_bill_lines"
_INDEX = "ix_ods_lingxing_walmart_bill_lines_sem_stores"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            _TABLE,
            ["source_account_ref", "store_id"],
            postgresql_where=sa.text(
                "transaction_type = 'Campaigns' "
                "AND transaction_description = 'SEM Marketing' "
                "AND amount_type = 'SEM Marketing Fee' "
                "AND delete_flag = 0 "
                "AND missing_since IS NULL"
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
