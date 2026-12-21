"""Persist explicit user data-scope denial."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261219_0128_user_scope_denials"
down_revision: str | Sequence[str] | None = "20261219_0127_woocommerce_catalog_permission"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_user_data_scope_denials",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="CASCADE")),
        sa.Column("scope_type", sa.String(32)),
        sa.PrimaryKeyConstraint("user_id", "scope_type"),
        sa.CheckConstraint(
            "scope_type IN ('source_account', 'store', 'owner', 'sku', 'product')",
            name="ck_app_user_data_scope_denials_scope_type",
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("LOCK TABLE app_user_data_scope_denials IN ACCESS EXCLUSIVE MODE"))
    if bind.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM app_user_data_scope_denials)")):
        raise RuntimeError("Cannot downgrade while explicit user data-scope denials exist")
    op.drop_table("app_user_data_scope_denials")
