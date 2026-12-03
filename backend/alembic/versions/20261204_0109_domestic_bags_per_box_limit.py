"""Raise the 每箱袋数 limit to match 每箱件数 (Rocky 2026-11-04: one unit goes in one bag).

With a bag picked, 每箱袋数 now always equals 每箱件数 (the page fills it in and the API
checks it), and 每箱件数 may be up to 100000, so the CHECK ``warehouse_bags_per_box`` from
0081 (0–100) is widened to 0–100000. Only that one CHECK changes; no data is rewritten and
lines saved earlier keep their stored count.

Downgrade restores 0–100 and refuses while any line stores more than 100 bags per box.
"""

from sqlalchemy import text

from alembic import op

revision = "20261204_0109_domestic_bags_per_box_limit"
down_revision = "20261204_0108_domestic_packing_materials"
branch_labels = None
depends_on = None

LINES = "ops_domestic_packing_box_lines"
NAME = "warehouse_bags_per_box"
WIDE = "bags_per_box IS NULL OR bags_per_box BETWEEN 0 AND 100000"
NARROW = "bags_per_box IS NULL OR bags_per_box BETWEEN 0 AND 100"


def upgrade() -> None:
    op.drop_constraint(NAME, LINES, type_="check")
    op.create_check_constraint(NAME, LINES, WIDE)


def downgrade() -> None:
    count = (
        op.get_bind()
        .execute(text(f"select count(*) from {LINES} where bags_per_box > 100"))
        .scalar_one()
    )
    if count:
        raise RuntimeError(f"{count} box line(s) store more than 100 bags per box; not narrowing")
    op.drop_constraint(NAME, LINES, type_="check")
    op.create_check_constraint(NAME, LINES, NARROW)
