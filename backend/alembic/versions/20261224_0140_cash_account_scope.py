"""Recognize explicit denials for the independent journal account scope."""

import sqlalchemy as sa

from alembic import op

revision = "20261224_0140_cash_scope"
down_revision = "20261224_0139_a05"
branch_labels = depends_on = None
TABLE = "app_user_data_scope_denials"
NAME = "ck_app_user_data_scope_denials_scope_type"


def _replace(include_cash: bool) -> None:
    allowed = "'source_account', 'store', 'owner', 'sku', 'product'"
    if include_cash:
        allowed += ", 'cash_account'"
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, f"scope_type IN ({allowed})")


def upgrade() -> None:
    _replace(True)


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "LOCK TABLE app_role_data_scopes, app_user_data_scopes, "
            "app_user_data_scope_denials IN ACCESS EXCLUSIVE MODE"
        )
    )
    if bind.scalar(
        sa.text("""
        SELECT EXISTS(
          SELECT 1 FROM app_role_data_scopes WHERE scope_type='cash_account'
          UNION ALL SELECT 1 FROM app_user_data_scopes WHERE scope_type='cash_account'
          UNION ALL SELECT 1 FROM app_user_data_scope_denials WHERE scope_type='cash_account'
        )
    """)
    ):
        raise RuntimeError("Resolve cash account assignments and denials before downgrade")
    _replace(False)
