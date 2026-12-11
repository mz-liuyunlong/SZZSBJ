"""Durable global WooCommerce publishing claims; follows #421 (0116).

No external API calls in migration. Bootstrap is a separate deployment step.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261211_0117_woo_auto_publish"
down_revision: str | Sequence[str] | None = "20261210_0116_listing_history_nullable_first_date"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "biz_woo_auto_publish_items"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("item_id", sa.String(128), primary_key=True),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("target_store_id", postgresql.UUID(as_uuid=True)),
        sa.Column("source_account_ref", sa.String(128)),
        sa.Column("source_store_id", sa.String(128)),
        sa.Column("source_price", sa.Numeric(18, 4)),
        sa.Column("retail_price", sa.Numeric(18, 4)),
        sa.Column("brand_id", sa.BigInteger()),
        sa.Column("category_id", sa.BigInteger()),
        sa.Column("woo_product_id", sa.BigInteger()),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("error_code", sa.String(128)),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("payload_hash", sa.String(64)),
        sa.Column("recovery_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["target_store_id"],
            ["sys_woocommerce_stores.id"],
            name="fk_woo_auto_publish_store",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "state IN ('REVIEW','REJECTED','SUBMITTING','UNKNOWN',"
            "'REMOTE_VERIFIED','SYNC_PENDING','SUCCEEDED')",
            name="ck_woo_auto_publish_state",
        ),
        sa.CheckConstraint(
            "state = 'REVIEW' OR (target_store_id IS NOT NULL AND source_account_ref IS NOT NULL "
            "AND source_store_id IS NOT NULL AND source_price > 0 AND retail_price > 0 "
            "AND brand_id > 0 AND category_id > 0)",
            name="ck_woo_auto_publish_claim",
        ),
        sa.CheckConstraint(
            "state NOT IN ('REMOTE_VERIFIED','SYNC_PENDING','SUCCEEDED') OR woo_product_id > 0",
            name="ck_woo_auto_publish_result",
        ),
    )
    op.create_index("ix_woo_auto_publish_state", TABLE, ["state"])
    op.alter_column(
        "biz_woo_publish_settings",
        "auto_publish_enabled",
        existing_type=sa.Boolean(),
        server_default=sa.true(),
    )
    op.alter_column(
        "biz_woo_publish_settings",
        "retry_enabled",
        existing_type=sa.Boolean(),
        server_default=sa.true(),
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {TABLE})")).scalar():
        raise RuntimeError("WOO_AUTO_PUBLISH_HISTORY_PRESENT")
    if connection.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM gov_integration_interfaces "
            "WHERE provider='woocommerce' AND interface_key='woocommerceAutoPublish')"
        )
    ).scalar():
        raise RuntimeError("WOO_AUTO_PUBLISH_TASK_REGISTERED")
    op.alter_column(
        "biz_woo_publish_settings",
        "auto_publish_enabled",
        existing_type=sa.Boolean(),
        server_default=sa.false(),
    )
    op.alter_column(
        "biz_woo_publish_settings",
        "retry_enabled",
        existing_type=sa.Boolean(),
        server_default=sa.false(),
    )
    op.drop_index("ix_woo_auto_publish_state", table_name=TABLE)
    op.drop_table(TABLE)
