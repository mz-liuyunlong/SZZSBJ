"""Register the read-only workbench action independently of business upgrades."""

import sqlalchemy as sa

from alembic import op

revision = "20261231_0168_approval_view"
down_revision = "20261225_0147_restore_actions"
branch_labels = depends_on = None

ENTRY = {
    "permission_key": "action:data-center:approval-workspace:view-all",
    "name": "查看全部审批单",
    "description": "审批工作台：查看全部审批单",
    "group_key": "data_center",
    "permission_type": "action",
    "module_key": "data_center",
    "page_key": "data_center_approval_workspace",
    "action_key": "view_all",
    "field_key": None,
    "risk_level": "high",
    "sort_order": 10,
    "is_active": True,
}


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    conn.execute(
        sa.text("""
        INSERT INTO app_permissions (
            permission_key, name, description, group_key, permission_type, module_key,
            page_key, action_key, field_key, risk_level, sort_order, is_active
        ) VALUES (
            :permission_key, :name, :description, :group_key, :permission_type, :module_key,
            :page_key, :action_key, :field_key, :risk_level, :sort_order, :is_active
        ) ON CONFLICT (permission_key) DO NOTHING
    """),
        ENTRY,
    )
    row = (
        conn.execute(
            sa.text(
                "SELECT * FROM app_permissions WHERE permission_key=:permission_key FOR UPDATE"
            ),
            ENTRY,
        )
        .mappings()
        .one()
    )
    if any(row[key] != value for key, value in ENTRY.items()):
        raise RuntimeError("Conflicting approval view-all definition. Review before upgrade.")


def downgrade() -> None:
    # A matching row could have been seeded by the IAM catalog before this revision.
    # Never remove a pre-existing permission or cascade changes to role bindings.
    pass
