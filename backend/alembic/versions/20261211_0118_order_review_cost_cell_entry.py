"""结算利润 V3：订单审核成本格直接录入、复审指纹（PR-B，PRP §5）。

- manual_settlement_cost_entries 加 replaces_entry_id（可空 UUID）：成本格改了又改时，新录入
  记下替换的旧录入（旧录入置 revoked）；加索引 (store_id, msku, scope_ref, created_at) 查录入
  历史、索引 replaces_entry_id。「同一范围只一条未撤销」的唯一索引不变；order: 范围 0101 已覆盖。
- mart_settlement_order_review 加 review_hash（可空）：只含审核要看的值，已审行只在它变了时
  标「审核后数据有变」。迁移不写数据：由全量重算脚本第一步按当前版本订单行补齐。
- mart_settlement_order_review 加 calculated_at（可空）：这一行最近一次被重算的时间（重算事务开始
  时刻，内容没变、没出新版本也更新）。「录过成本还没重算」拿录入时间和它比（审核AI P1-1：
  拿订单行版本时间比，内容没变的行录入后会永远挡审核）。为空时回落到订单行 created_at。
- 设置项 wfs_carrier_provider_ids 那行不删（只是计算不再读）。

降级：有 replaces_entry_id 非空（已有替换记录）或 review_hash 已写的行就拒绝——删了就查不到
录入替换关系、复审判断回到全标。只删本迁移加的列和索引。

Revision ID: 20261211_0118_order_review_cost_cell_entry
Revises: 20261211_0117_woo_auto_publish
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261211_0118_order_review_cost_cell_entry"
down_revision: str | Sequence[str] | None = "20261211_0117_woo_auto_publish"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENTRIES = "manual_settlement_cost_entries"
REVIEW = "mart_settlement_order_review"
HISTORY_INDEX = "ix_manual_settlement_cost_entry_history"
REPLACES_INDEX = "ix_manual_settlement_cost_entry_replaces"


def upgrade() -> None:
    op.add_column(ENTRIES, sa.Column("replaces_entry_id", sa.Uuid(), nullable=True))
    op.create_index(HISTORY_INDEX, ENTRIES, ["store_id", "msku", "scope_ref", "created_at"])
    op.create_index(REPLACES_INDEX, ENTRIES, ["replaces_entry_id"])
    op.add_column(REVIEW, sa.Column("review_hash", sa.String(64), nullable=True))
    op.add_column(REVIEW, sa.Column("calculated_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    replaced = bind.execute(
        sa.text(f"select count(*) from {ENTRIES} where replaces_entry_id is not null")
    ).scalar_one()
    if replaced:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {ENTRIES} has {replaced} entries that replaced an earlier "
            "entry; dropping replaces_entry_id would lose that history"
        )
    hashed = bind.execute(
        sa.text(f"select count(*) from {REVIEW} where review_hash is not null")
    ).scalar_one()
    if hashed:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {REVIEW} has {hashed} rows with review_hash; the old code "
            "would flag every reviewed row again. Keep 0118 and fix forward"
        )
    op.drop_column(REVIEW, "calculated_at")
    op.drop_column(REVIEW, "review_hash")
    op.drop_index(REPLACES_INDEX, table_name=ENTRIES)
    op.drop_index(HISTORY_INDEX, table_name=ENTRIES)
    op.drop_column(ENTRIES, "replaces_entry_id")
