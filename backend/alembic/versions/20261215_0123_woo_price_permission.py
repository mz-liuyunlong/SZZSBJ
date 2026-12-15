"""Register the Woo manual price action without granting it to any role.

0123 is reserved for this slice; 0122 is in the pending PMC WFS PR.
The parent is the actual main head at creation and must be realigned before
merge if another migration lands first. No business data or schema changes.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261215_0123_woo_price_permission"
down_revision = "20261214_0121_settlement_profit_store_month"
branch_labels = None
depends_on = None

KEY = "action:products:product-management:edit-woo-price"


def upgrade() -> None:
    op.get_bind().execute(
        sa.text(
            """
            INSERT INTO app_permissions (
                permission_key, name, group_key, description, permission_type,
                module_key, page_key, action_key, field_key, risk_level,
                sort_order, is_active, created_at, updated_at
            ) VALUES (
                :key, '修改独立站商品价格', 'products', '产品管理：修改独立站商品价格',
                'action', 'products', 'products_product_management', 'edit-woo-price',
                NULL, 'high', 60, true, now(), now()
            ) ON CONFLICT (permission_key) DO NOTHING
            """
        ),
        {"key": KEY},
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(
        sa.text("SELECT count(*) FROM app_role_permissions WHERE permission_key = :key"),
        {"key": KEY},
    ):
        raise RuntimeError("rollback blocked: Woo price permission is assigned to roles")
    bind.execute(
        sa.text("DELETE FROM app_permissions WHERE permission_key = :key"), {"key": KEY}
    )
