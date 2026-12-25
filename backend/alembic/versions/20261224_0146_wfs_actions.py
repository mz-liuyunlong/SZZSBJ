"""Split WFS actions without copying existing grants."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0146_wfs_actions"
down_revision = "20261224_0145_j01g"
branch_labels = depends_on = None

ACTIONS = {
    "period-confirm": "确认 WFS 账期差异",
    "check-verify": "标记 WFS 核对项已核实",
    "amount-revoke": "撤销 WFS 金额编辑（待独立审批）",
    "review1-revert": "撤回 WFS 初审（待独立审批）",
    "review2-revert": "撤回 WFS 终审（待独立审批）",
}
PREFIX = "action:finance:wfs-fees:"


def upgrade() -> None:
    # A collision must not adopt someone else's key or silently reactivate it.
    for pos, (key, name) in enumerate(ACTIONS.items(), 100051):
        op.execute(
            sa.text("""
            INSERT INTO app_permissions
            (permission_key,name,group_key,description,permission_type,module_key,page_key,
             action_key,risk_level,sort_order,is_active,created_at,updated_at)
            VALUES (:perm,:name,'finance',:name,'action','finance','finance_wfs_fees',
                    :action,'high',:pos,true,now(),now())
        """).bindparams(perm=PREFIX + key, name=name, action=key, pos=pos)
        )


def downgrade() -> None:
    conn = op.get_bind()
    keys = [PREFIX + key for key in ACTIONS]
    if conn.scalar(
        sa.text("SELECT 1 FROM app_role_permissions WHERE permission_key=ANY(:keys) LIMIT 1"),
        {"keys": keys},
    ):
        raise RuntimeError("Revoke assigned WFS actions before downgrade")
    for key, name in ACTIONS.items():
        if (
            conn.execute(
                sa.text("""DELETE FROM app_permissions WHERE permission_key=:perm
            AND action_key=:action AND name=:name AND permission_type='action'
            AND page_key='finance_wfs_fees' AND module_key='finance'"""),
                {"perm": PREFIX + key, "action": key, "name": name},
            ).rowcount
            != 1
        ):
            raise RuntimeError("WFS permission catalog changed")
