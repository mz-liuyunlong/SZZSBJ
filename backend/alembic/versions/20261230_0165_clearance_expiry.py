"""Allow expired plans to close independently of successful completions."""

from alembic import op

revision = "20261230_0165_clearance_expiry"
down_revision = "20261230_0164_wfs_review"
branch_labels = None
depends_on = None


def _replace_status_check(condition: str) -> None:
    table = "biz_clearance_applications"
    op.drop_constraint("ck_clearance_status", table, type_="check")
    op.create_check_constraint("ck_clearance_status", table, condition)


def upgrade():
    _replace_status_check(
        "status IN ('pending','rejected','cancelled','running','done','stock_closed','expired')"
    )


def downgrade():
    # Fail transactionally if expired records exist. Never rewrite historical outcomes.
    _replace_status_check(
        "status IN ('pending','rejected','cancelled','running','done','stock_closed')"
    )
