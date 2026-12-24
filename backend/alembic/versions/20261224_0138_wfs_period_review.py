"""Opt-in WFS review. No activation, retroactive reviews or role grants."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261224_0138_wfs_period_review"
down_revision = "20261224_0137_wfs_amount_edits"
branch_labels = depends_on = None


def upgrade() -> None:
    op.create_table(
        "cfg_wfs_period_review",
        sa.Column("rule_version", sa.String(64), primary_key=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date()),
        sa.Column("approved_by", sa.String(255), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("change_reason", sa.Text(), nullable=False),
        sa.Column("profit_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "audit_wfs_period_actions",
        sa.Column("store_id", sa.String(32), primary_key=True),
        sa.Column("report_key", sa.String(64), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("signature", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "actor", "request_key", "store_id", "report_key", name="uq_wfs_review_action"
        ),
    )
    for index, name in [(1, "初审"), (2, "终审")]:
        op.execute(
            sa.text("""
            INSERT INTO app_permissions
            (permission_key,name,group_key,description,permission_type,module_key,page_key,
            action_key,risk_level,sort_order,is_active,created_at,updated_at)
            VALUES (:perm,:name,'finance',:name,'action','finance','finance_wfs_fees',
            :action,'high',:position,true,now(),now())
        """).bindparams(
                perm=f"action:finance:wfs-fees:review{index}",
                name=f"WFS 账期{name}",
                action=f"review{index}",
                position=100048 + index,
            )
        )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("""
        SELECT 1 FROM audit_wfs_period_actions UNION ALL SELECT 1 FROM cfg_wfs_period_review
        UNION ALL SELECT 1 FROM app_role_permissions WHERE permission_key IN
        ('action:finance:wfs-fees:review1','action:finance:wfs-fees:review2') LIMIT 1
    """)
    ):
        raise RuntimeError("Retain WFS approvals, rules and role grants")
    op.execute("""DELETE FROM app_permissions WHERE permission_key IN
        ('action:finance:wfs-fees:review1','action:finance:wfs-fees:review2')""")
    op.drop_table("audit_wfs_period_actions")
    op.drop_table("cfg_wfs_period_review")
