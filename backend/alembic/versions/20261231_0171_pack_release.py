"""New approvals opt in explicitly. No backfill or data rewrite."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261231_0171_pack_release"
down_revision = "20261231_0170_finance_merge"
branch_labels = None
depends_on = None

ALLOC = "ops_domestic_packing_allocations"
LEDGER = "evt_domestic_packing_releases"


def upgrade() -> None:
    op.add_column(ALLOC, sa.Column("reconciled_qty", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "packing_reconciled_bounds", ALLOC, "reconciled_qty BETWEEN 0 AND qty"
    )
    op.create_table(
        LEDGER,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "allocation_id",
            sa.Uuid(),
            sa.ForeignKey(ALLOC + ".id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("warehouse_id", sa.String(64), nullable=False),
        sa.Column("sku", sa.String(255), nullable=False),
        sa.Column("dispatch", sa.String(64), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("evidence", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("qty > 0", name="packing_release_positive"),
        sa.UniqueConstraint(
            "source_account_ref",
            "warehouse_id",
            "sku",
            "dispatch",
            name="uq_packing_release_dispatch",
        ),
    )
    op.create_index("ix_packing_release_allocation", LEDGER, ["allocation_id"])
    op.execute(
        "CREATE TRIGGER domestic_packing_release_immutable BEFORE UPDATE OR DELETE "
        "ON evt_domestic_packing_releases FOR EACH ROW "
        "EXECUTE FUNCTION prevent_domestic_packing_event_mutation()"
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {LEDGER})")):
        raise RuntimeError("Cannot discard packing release evidence")
    op.drop_table(LEDGER)
    op.drop_constraint("packing_reconciled_bounds", ALLOC, type_="check")
    op.drop_column(ALLOC, "reconciled_qty")
