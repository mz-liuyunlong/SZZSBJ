"""结算利润 SP-3a：层二月表 + 设置键「参与分摊的公司主体」。

PRP SP-3a v0.4 §1.5、§6；导师回复 57 第 8、11 条。
- 新表 fact_settlement_company_cost_month：一个账单月一行
  （总额、分摊参数、各负责人明细 JSON、暂算原因、输入摘要）。
- cfg_finance_settlement_settings 的 setting_key CHECK 加 'company_cost_entities'
  （删旧约束、建新约束；models.SETTING_KEYS 同步）。值只在生产库配置。
- 不登记权限键（改设置的 config 键随 3b）。

降级：月表有数据、或已有 company_cost_entities 设置行 → 拒绝；否则删表、CHECK 恢复原样。

Revision ID: 20261218_0125_settlement_profit_company_cost
Revises: 20261216_0124_pmc_wfs_lingxing_shipments
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261218_0125_settlement_profit_company_cost"
down_revision: str | Sequence[str] | None = "20261216_0124_pmc_wfs_lingxing_shipments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONTH_TABLE = "fact_settlement_company_cost_month"
SETTINGS = "cfg_finance_settlement_settings"
OLD_KEYS = (
    "review_accelerator_price_formula",
    "company_cost_allocation",
    "fixed_cost_fallback",
    "review_accelerator_snapshot_frequency",
    "no_order_months",
    "bill_month_cutoff_day",
    "wfs_carrier_provider_ids",
)
NEW_KEYS = (*OLD_KEYS, "company_cost_entities")


def _keys_check(keys: Sequence[str]) -> str:
    return "setting_key IN (" + ", ".join(f"'{key}'" for key in keys) + ")"


def upgrade() -> None:
    op.create_table(
        MONTH_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("bill_month", sa.Date(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'provisional'"), nullable=False
        ),
        sa.Column("total_cny", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("g_cny", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("f_cny", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("fixed_cny", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column("owner_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("remainder_cny", sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column(
            "groups", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column(
            "provisional_reasons",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "gaps", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("journal_not_final", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("journal_cny_missing", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("calc_version", sa.String(length=32), nullable=False),
        sa.Column("calculated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("EXTRACT(DAY FROM bill_month) = 1", name="bill_month_first_day"),
        sa.CheckConstraint("status IN ('provisional', 'final')", name="status"),
        sa.CheckConstraint("owner_count >= 0", name="owner_count_nonnegative"),
        sa.CheckConstraint("journal_not_final >= 0", name="journal_not_final_nonnegative"),
        sa.CheckConstraint("journal_cny_missing >= 0", name="journal_cny_missing_nonnegative"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{MONTH_TABLE}")),
        sa.UniqueConstraint("bill_month", name="uq_fact_settlement_company_cost_month"),
    )
    op.drop_constraint("setting_key", SETTINGS, type_="check")
    op.create_check_constraint("setting_key", SETTINGS, _keys_check(NEW_KEYS))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(sa.text(f"SELECT count(*) FROM {MONTH_TABLE}")):
        raise RuntimeError("rollback blocked: company cost month results exist")
    if bind.scalar(
        sa.text(f"SELECT count(*) FROM {SETTINGS} WHERE setting_key = 'company_cost_entities'")
    ):
        raise RuntimeError("rollback blocked: company_cost_entities settings exist")
    op.drop_constraint("setting_key", SETTINGS, type_="check")
    op.create_check_constraint("setting_key", SETTINGS, _keys_check(OLD_KEYS))
    op.drop_table(MONTH_TABLE)
