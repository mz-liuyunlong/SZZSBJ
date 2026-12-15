"""Preserve global publishing history while introducing per-site claims.

Unscoped legacy REVIEW rows remain audit evidence; all new claims are scoped.
This migration must run with the publishing task disabled and idle.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261215_0122_woo_site_coverage"
down_revision: str | Sequence[str] | None = "20261214_0121_settlement_profit_store_month"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "biz_woo_auto_publish_items"
PK = "pk_biz_woo_auto_publish_items"
PAIR = "uq_woo_auto_publish_item_site"
LEGACY = "uq_woo_auto_publish_legacy_review"
STATE = "ck_woo_auto_publish_state"
OLD_STATES = (
    "state IN ('REVIEW','REJECTED','SUBMITTING','UNKNOWN',"
    "'REMOTE_VERIFIED','SYNC_PENDING','SUCCEEDED')"
)
NEW_STATES = OLD_STATES.replace("'SUBMITTING'", "'PREPARED','SUBMITTING'")


def _require_idle() -> None:
    conn = op.get_bind()
    if conn.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM gov_integration_sync_runs "
            "WHERE provider='woocommerce' AND interface_key='woocommerceAutoPublish' "
            "AND status IN ('queued','running'))"
        )
    ):
        raise RuntimeError("WOO_PUBLISH_MIGRATION_ACTIVE_RUN")
    if conn.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM gov_integration_sync_configs c "
            "JOIN gov_integration_interfaces i ON i.id=c.interface_id "
            "WHERE i.provider='woocommerce' AND i.interface_key='woocommerceAutoPublish' "
            "AND (c.is_enabled OR c.schedule_enabled))"
        )
    ):
        raise RuntimeError("WOO_PUBLISH_MIGRATION_DISABLE_TASK_FIRST")


def upgrade() -> None:
    _require_idle()
    op.add_column(
        TABLE,
        sa.Column(
            "claim_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
    )
    op.drop_constraint(op.f(PK), TABLE, type_="primary")
    op.create_primary_key(op.f(PK), TABLE, ["claim_id"])
    op.create_unique_constraint(PAIR, TABLE, ["item_id", "target_store_id"])
    op.create_index(
        LEGACY, TABLE, ["item_id"], unique=True, postgresql_where=sa.text("target_store_id IS NULL")
    )
    op.drop_constraint(STATE, TABLE, type_="check")
    op.create_check_constraint(STATE, TABLE, NEW_STATES)


def downgrade() -> None:
    _require_idle()
    conn = op.get_bind()
    if conn.scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {TABLE} WHERE state='PREPARED')")):
        raise RuntimeError("WOO_SITE_COVERAGE_PREPARED_CLAIMS_PRESENT")
    if conn.scalar(
        sa.text(f"SELECT EXISTS (SELECT item_id FROM {TABLE} GROUP BY item_id HAVING count(*)>1)")
    ):
        raise RuntimeError("WOO_SITE_COVERAGE_HISTORY_PRESENT")
    op.drop_constraint(STATE, TABLE, type_="check")
    op.create_check_constraint(STATE, TABLE, OLD_STATES)
    op.drop_index(LEGACY, table_name=TABLE)
    op.drop_constraint(PAIR, TABLE, type_="unique")
    op.drop_constraint(op.f(PK), TABLE, type_="primary")
    op.create_primary_key(op.f(PK), TABLE, ["item_id"])
    op.drop_column(TABLE, "claim_id")
