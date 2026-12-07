"""审核动作的备注：只有「退回」必须填（Rocky 2026-12-03：通过、撤销可以不填备注）。

0096 建表时的约束 reject_needs_comment 是「不是通过就必须有备注」，第二批放开了撤销不填备注的
页面和接口，却会被这条约束挡在库外（#398 CI 发现）。这里改成「不是退回就可以不填」。

Downgrade 改回旧约束；撤销动作里有不带备注的行时拒绝改回。
"""

from sqlalchemy import text

from alembic import op

revision = "20261207_0111_review_action_comment_only_for_reject"
down_revision = "20261204_0110_domestic_packing_print_review"
branch_labels = None
depends_on = None

TABLE = "manual_settlement_review_actions"
NAME = "reject_needs_comment"
NEW = "decision <> 'reject' OR coalesce(comment, '') <> ''"
OLD = "decision = 'pass' OR coalesce(comment, '') <> ''"


def upgrade() -> None:
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, NEW)


def downgrade() -> None:
    count = (
        op.get_bind()
        .execute(
            text(
                f"select count(*) from {TABLE} "
                "where decision = 'revert' and coalesce(comment, '') = ''"
            )
        )
        .scalar_one()
    )
    if count:
        raise RuntimeError(f"{count} revert action(s) have no comment; not restoring old check")
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, OLD)
