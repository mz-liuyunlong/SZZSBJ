"""Register the read-only ADS page without granting access."""

import sqlalchemy as sa

from alembic import op

revision = "20261223_0135_ads_permission"
down_revision = "20261223_0134_ads_pmc_merge"
branch_labels = depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO app_permissions
        (permission_key,name,group_key,description,permission_type,module_key,page_key,
         risk_level,sort_order,is_active,created_at,updated_at)
        VALUES ('page:ads:billing:view','ADS账单','ads','查看来源范围内的账单和活动明细',
        'page','ads','ads_billing','normal',100046,true,now(),now())
    """)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT 1 FROM app_role_permissions "
            "WHERE permission_key='page:ads:billing:view' LIMIT 1"
        )
    ):
        raise RuntimeError("Remove ADS billing role grants before downgrade")
    op.execute("DELETE FROM app_permissions WHERE permission_key='page:ads:billing:view'")
