"""Register actions only. Never create or reactivate role grants."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0140_a02"
down_revision = "20261224_0139_ads_evidence"
branch_labels = depends_on = None
ACTIONS = [
    (
        "action:products:listing-management:manage-followups",
        "处理C/D等级跟进",
        "manage_followups",
        "high",
        70,
    )
]


def upgrade() -> None:
    # Older cross-version rollbacks could commit DROP INDEX but keep revision 0139.
    # Fail before registering permissions instead of silently accepting that state.
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_index
                WHERE indexrelid = to_regclass('ix_ad_source_obs_blob_scope')
                  AND indrelid = to_regclass('dwd_walmart_ad_source_observations')
                  AND indisvalid AND indisready
            ) THEN
                RAISE EXCEPTION '0139 ADS evidence index missing or invalid';
            END IF;
        END $$;
    """)
    bind = op.get_bind()
    for key, name, action, risk, order in ACTIONS:
        bind.execute(
            sa.text("""
            INSERT INTO app_permissions
              (permission_key, name, group_key, description, permission_type, module_key,
               page_key, action_key, risk_level, sort_order, is_active, created_at, updated_at)
            VALUES (:key, :name, 'products', :description, 'action', 'products',
                    'products_listing_management', :action, :risk, :sort_order, true, now(), now())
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
