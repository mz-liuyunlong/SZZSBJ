"""Register the WFS period amount field. Grants stay with the administrator."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0136_wfs_period_amount"
down_revision = "20261223_0135_ads_permission"
branch_labels = depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO app_permissions
        (permission_key,name,group_key,description,permission_type,module_key,page_key,
         field_key,risk_level,sort_order,is_active,created_at,updated_at)
        VALUES ('field:finance:wfs-fees:amount','WFS 账期金额','finance',
        '查看 WFS 账期账单、报表及分类差额','field','finance','finance_wfs_fees',
        'amount','normal',100047,true,now(),now())
    """)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT 1 FROM app_role_permissions "
            "WHERE permission_key='field:finance:wfs-fees:amount' LIMIT 1"
        )
    ):
        raise RuntimeError("Remove WFS amount grants before downgrade")
    op.execute("DELETE FROM app_permissions WHERE permission_key='field:finance:wfs-fees:amount'")
