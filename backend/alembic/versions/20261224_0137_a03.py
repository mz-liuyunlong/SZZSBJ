"""Register actions only. Never create or reactivate role grants."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0137_a03"
down_revision = "20261224_0136_a02"
branch_labels = depends_on = None
ACTIONS = [
    ("action:products:clearance-center:cancel", "撤销本人清货申请", "cancel", "high", 70),
    ("action:products:clearance-center:recalculate", "重算清货数据", "recalculate", "high", 71),
    ("action:products:clearance-center:reconcile", "核对清货销量及状态", "reconcile", "high", 72),
]


def upgrade() -> None:
    bind = op.get_bind()
    for key, name, action, risk, order in ACTIONS:
        bind.execute(
            sa.text("""
            INSERT INTO app_permissions
              (permission_key, name, group_key, description, permission_type, module_key,
               page_key, action_key, risk_level, sort_order, is_active, created_at, updated_at)
            VALUES (:key, :name, 'products', :description, 'action', 'products',
                    'products_clearance_center', :action, :risk, :sort_order, true, now(), now())
            ON CONFLICT (permission_key) DO NOTHING
        """),
            dict(
                key=key,
                name=name,
                description=name + "（一期授权）",
                action=action,
                risk=risk,
                sort_order=order,
            ),
        )


def downgrade() -> None:
    # A fresh install may already have these keys via 0038. Never delete an
    # existing grant or silently leave a role with an unrecognized write.
    bind = op.get_bind()
    for key, name, *_ in ACTIONS:
        if bind.scalar(
            sa.text("SELECT 1 FROM app_role_permissions WHERE permission_key=:key LIMIT 1"),
            {"key": key},
        ):
            raise RuntimeError("Resolve assigned permissions before downgrade")
        bind.execute(
            sa.text(
                "DELETE FROM app_permissions WHERE permission_key=:key AND description=:description"
            ),
            {"key": key, "description": name + "（一期授权）"},
        )
