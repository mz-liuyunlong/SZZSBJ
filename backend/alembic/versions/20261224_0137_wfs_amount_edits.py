"""WFS amount edits. No historic amounts are updated and no grants are created."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0137_wfs_amount_edits"
down_revision = "20261224_0136_wfs_period_amount"
branch_labels = depends_on = None
LINES = "fact_walmart_wfs_fee_lines"
EVENTS = "manual_wfs_amount_versions"


def upgrade() -> None:
    op.add_column(LINES, sa.Column("override_usd", sa.Numeric(18, 4)))
    op.add_column(
        LINES, sa.Column("edit_version", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        LINES, sa.Column("edit_conflict", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.create_table(
        EVENTS,
        sa.Column("line_id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("signature", sa.String(64), nullable=False),
        sa.Column("payload", sa.dialects.postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("actor", "request_key", name="uq_wfs_amount_actor_request"),
    )
    op.execute("""
        INSERT INTO app_permissions
        (permission_key,name,group_key,description,permission_type,module_key,page_key,
         action_key,risk_level,sort_order,is_active,created_at,updated_at)
        VALUES ('action:finance:wfs-fees:amount-edit','编辑 WFS 金额','finance',
        '预览、编辑及撤销 WFS 平账金额','action','finance','finance_wfs_fees',
        'amount-edit','high',100048,true,now(),now())
    """)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT 1 FROM manual_wfs_amount_versions UNION ALL SELECT 1 FROM app_role_permissions "
            "WHERE permission_key='action:finance:wfs-fees:amount-edit' LIMIT 1"
        )
    ):
        raise RuntimeError("WFS edit history or grants exist, retain the audit schema")
    op.execute(
        "DELETE FROM app_permissions WHERE permission_key='action:finance:wfs-fees:amount-edit'"
    )
    op.drop_table(EVENTS)
    for name in ("edit_conflict", "edit_version", "override_usd"):
        op.drop_column(LINES, name)
