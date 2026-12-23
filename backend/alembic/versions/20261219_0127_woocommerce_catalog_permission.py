"""Register the WooCommerce catalog view in the existing role editor."""

from collections.abc import Sequence

from sqlalchemy import text

from alembic import op

revision: str = "20261219_0127_woocommerce_catalog_permission"
down_revision: str | Sequence[str] | None = "20261219_0126_notice_main_merge"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY = "page:products:woocommerce-product-management:view"


def upgrade() -> None:
    op.get_bind().execute(
        text("""
            INSERT INTO app_permissions (
                permission_key, name, group_key, description, permission_type,
                module_key, page_key, risk_level, sort_order, is_active, created_at, updated_at
            ) VALUES (
                :key, '独立站产品', 'products', '允许在授权店铺范围内查看独立站产品',
                'page', 'products', 'products_woocommerce_product_management',
                'normal', 20025, true, now(), now()
            ) ON CONFLICT (permission_key) DO NOTHING
        """),
        {"key": KEY},
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(
        text("SELECT 1 FROM app_role_permissions WHERE permission_key = :key LIMIT 1"),
        {"key": KEY},
    ):
        raise RuntimeError("Remove assigned WooCommerce catalog permissions before rollback")
    bind.execute(text("DELETE FROM app_permissions WHERE permission_key = :key"), {"key": KEY})
