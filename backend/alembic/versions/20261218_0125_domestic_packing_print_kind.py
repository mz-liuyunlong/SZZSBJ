"""打包单（仓库）产品标签：打开次数和打包单打印分开计（Rocky 2026-12-16）。

PRPs/pmc-domestic-packing-product-label.md §1. ``ops_domestic_packing_print_logs`` gains ``kind``
(``packing_slip`` = 打印打包单 / ``product_label`` = 打开产品标签), NOT NULL with server default
``packing_slip`` so every existing row keeps meaning 打印打包单, plus a CHECK on the two values.
Nothing else changes; no data is rewritten.

Downgrade refuses while any ``product_label`` row exists (dropping the column would turn label
opens into packing-slip prints); it never deletes data.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op

revision: str = "20261218_0125_domestic_packing_print_kind"
down_revision: str | Sequence[str] | None = "20261216_0124_pmc_wfs_lingxing_shipments"
branch_labels = None
depends_on = None

PRINTS = "ops_domestic_packing_print_logs"
KIND_CHECK = "kind IN ('packing_slip','product_label')"


def upgrade() -> None:
    op.add_column(
        PRINTS,
        sa.Column("kind", sa.String(16), nullable=False, server_default="packing_slip"),
    )
    op.create_check_constraint("packing_print_kind", PRINTS, KIND_CHECK)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(
        text(f"SELECT EXISTS (SELECT 1 FROM {PRINTS} WHERE kind = 'product_label')")
    ).scalar():
        raise RuntimeError(
            f"{PRINTS} has product_label rows written after 0124; refusing to drop kind"
        )
    op.drop_constraint("packing_print_kind", PRINTS, type_="check")
    op.drop_column(PRINTS, "kind")
