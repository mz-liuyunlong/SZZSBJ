"""订单审核结果行加「采购订单号」（Rocky 2026-12-07：财务有订单维度的页面都要两个单号）。

沃尔玛一个订单两个号：客户订单号（账单上的订单号，结果表的 platform_order_no）和采购订单号
（PO 号）。账单明细 ods_lingxing_walmart_bill_lines 两个号都有，结果行以前只存了客户订单号；
这里加列 purchase_order_no，并用账单明细按 店铺 × 客户订单号 一次性把历史行填上（同一单取最小的
PO 号），不重算、不动版本和审核状态。以后重算时由计算层带上。

Downgrade 只删列。
"""

from sqlalchemy import text

from alembic import op

revision = "20261207_0112_settlement_order_lines_purchase_order_no"
down_revision = "20261207_0111_review_action_comment_only_for_reject"
branch_labels = None
depends_on = None

LINES = "fact_settlement_order_lines"
COLUMN = "purchase_order_no"
BACKFILL = """
UPDATE fact_settlement_order_lines AS l
SET purchase_order_no = b.purchase_order_no
FROM (
    SELECT source_account_ref, store_id, customer_order_no,
           min(purchase_order_no) AS purchase_order_no
    FROM ods_lingxing_walmart_bill_lines
    WHERE delete_flag = 0
      AND nullif(btrim(customer_order_no), '') IS NOT NULL
      AND nullif(btrim(purchase_order_no), '') IS NOT NULL
    GROUP BY source_account_ref, store_id, customer_order_no
) AS b
WHERE l.purchase_order_no IS NULL
  AND l.source_account_ref = b.source_account_ref
  AND l.store_id = b.store_id
  AND l.platform_order_no = b.customer_order_no
"""


def upgrade() -> None:
    op.execute(text(f"ALTER TABLE {LINES} ADD COLUMN {COLUMN} VARCHAR(64)"))
    op.execute(text(BACKFILL))


def downgrade() -> None:
    op.execute(text(f"ALTER TABLE {LINES} DROP COLUMN {COLUMN}"))
