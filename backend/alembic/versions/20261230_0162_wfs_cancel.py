"""Independent whole-order cancellation permission. No implicit grants."""

import sqlalchemy as sa

from alembic import op

revision = "20261230_0162_wfs_cancel"
down_revision = "20261229_0161_shopify"
branch_labels = depends_on = None
KEY = "action:pmc:wfs-pending-packing:cancel"


def upgrade():
    op.get_bind().execute(
        sa.text("""
      INSERT INTO app_permissions
      (permission_key,name,group_key,description,permission_type,module_key,page_key,
       action_key,risk_level,sort_order,is_active,created_at,updated_at)
      VALUES (:k,'审批取消整张入仓单','pmc','取消 Walmart 原单及全部子货件','action','pmc',
              'pmc_wfs_created_shipments','cancel','high',102100,true,now(),now())
    """),
        {"k": KEY},
    )


def downgrade():
    db = op.get_bind()
    if db.scalar(
        sa.text("SELECT 1 FROM app_role_permissions WHERE permission_key=:k LIMIT 1"), {"k": KEY}
    ):
        raise RuntimeError("Revoke cancellation permission before downgrade")
    if (
        db.execute(
            sa.text(
                "DELETE FROM app_permissions WHERE permission_key=:k "
                "AND page_key='pmc_wfs_created_shipments' AND action_key='cancel'"
                " AND risk_level='high'"
            ),
            {"k": KEY},
        ).rowcount
        != 1
    ):
        raise RuntimeError("Cancellation permission changed")
