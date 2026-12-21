"""Register existing new-product actions in catalogs upgraded from older revisions."""

from collections.abc import Sequence

from sqlalchemy import text

from alembic import op

revision: str = "20261221_0129_new_product_action_catalog"
down_revision: str | Sequence[str] | None = "20261219_0128_user_scope_denials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.get_bind().execute(
        text("""
            INSERT INTO app_permissions (
                permission_key, name, group_key, description, permission_type,
                module_key, page_key, action_key, risk_level, sort_order,
                is_active, created_at, updated_at
            ) VALUES (
                'action:products:new-product-analysis:configure',
                '保存并应用新品评分和打品规则', 'products',
                '新品表现：保存并应用新品评分和打品规则',
                'action', 'products', 'products_new_product_analysis', 'configure', 'high',
                10, true, now(), now()
            ), (
                'action:products:new-product-analysis:review',
                '审核新品采购申请', 'products', '新品表现：审核新品采购申请',
                'action', 'products', 'products_new_product_analysis', 'review', 'high',
                40, true, now(), now()
            ) ON CONFLICT (permission_key) DO NOTHING
        """)
    )


def downgrade() -> None:
    """Keep pre-existing catalog entries and explicit role grants on rollback."""
