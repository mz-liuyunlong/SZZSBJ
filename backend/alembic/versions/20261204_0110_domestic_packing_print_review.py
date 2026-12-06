"""打印打包单次数、耗材来源、打包费审核（Rocky 2026-11-05）。

Frozen explicit DDL on a local MetaData with the project naming convention (same approach as
0108); ``tests/modules/pmc_domestic/test_packing_print_review.py`` compares it with the ORM.

- ``ops_domestic_packing_print_logs``: one append-only row per printed 打包单. Printing does
  not change the order, its version or its boxes.
- ``ops_domestic_packing_materials`` gains ``source`` (``catalog`` = 正式录入 /
  ``warehouse_custom`` = 仓库现场新增) and ``created_from_order_id``. Existing rows become
  ``catalog``; ``created_by`` already records who added a material.
- ``ops_domestic_packing_fee_reviews`` (current review state per order) and
  ``ops_domestic_packing_fee_review_events`` (append-only trail) for the 打包费 TAB.
- Four permissions in ``app_permissions`` only; no role or user grant is touched.

Downgrade refuses while any print log, review, review event or warehouse-added material exists,
because dropping them would lose records.

``state`` keeps ``returned`` and ``action`` keeps ``return`` in their CHECK constraints only so the
rows written by the 5173 local version (which had a 退回 action, cancelled 2026-11-05) still fit;
the application never writes them again and shows such rows as pending.
"""

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261204_0110_domestic_packing_print_review"
down_revision = "20261204_0109_domestic_bags_per_box_limit"
branch_labels = None
depends_on = None

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
ORDERS = "ops_domestic_packing_orders"
MATERIALS = "ops_domestic_packing_materials"
PRINTS = "ops_domestic_packing_print_logs"
REVIEWS = "ops_domestic_packing_fee_reviews"
EVENTS = "ops_domestic_packing_fee_review_events"
FK_MATERIAL_ORDER = "fk_ops_domestic_packing_materials_created_from_order_id_7425"
SOURCE_CHECK = "source IN ('catalog','warehouse_custom')"
PAGE = "pmc_domestic_warehouse_board"
J = sa.JSON().with_variant(JSONB(), "postgresql")
# (action key, name, description, sort order)
PERMISSIONS = (
    (
        "packing-materials-custom-create",
        "新增自定义耗材规格",
        "国内仓看板：填写装箱时新增纸箱 / 快递袋规格（不带价格，单价由维护耗材清单的人补）",
        100035,
    ),
    (
        "packing-fee-view",
        "查看打包费审核",
        "国内仓看板：查看「打包费」页签（每单包材费、人工费、审核状态和修改记录）",
        100036,
    ),
    (
        "packing-fee-edit",
        "修改打包费",
        "国内仓看板：在「打包费」页签修改单张打包单的审核后包材费 / 人工费和备注，须填原因",
        100037,
    ),
    (
        "packing-fee-review",
        "审核打包费",
        "国内仓看板：在「打包费」页签审核通过打包费（冻结金额）",
        100038,
    ),
)


def permission_key(action: str) -> str:
    return f"action:pmc:domestic-warehouse-board:{action}"


def tables(metadata: sa.MetaData) -> list[sa.Table]:
    def order_fk(**kwargs):
        return sa.Column(
            "order_id", sa.Uuid(), sa.ForeignKey(f"{ORDERS}.id", ondelete="RESTRICT"), **kwargs
        )

    prints = sa.Table(
        PRINTS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        order_fk(nullable=False, index=True),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("printed_by", sa.String(128), nullable=False),
        sa.Column("printed_at", sa.DateTime(timezone=True), nullable=False),
    )
    reviews = sa.Table(
        REVIEWS,
        metadata,
        order_fk(primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("box_set_version", sa.Integer(), nullable=False),
        sa.Column("adjusted_material_fee", sa.Numeric(14, 2), nullable=True),
        sa.Column("adjusted_labor_fee", sa.Numeric(14, 2), nullable=True),
        sa.Column("adjust_reason", sa.String(500), nullable=True),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("snapshot", J, nullable=True),
        sa.Column("reviewed_by", sa.String(128), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.String(128), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('pending','approved','returned')", name="packing_fee_state"),
        sa.CheckConstraint(
            "(adjusted_material_fee IS NULL OR adjusted_material_fee BETWEEN 0 AND 10000000) AND "
            "(adjusted_labor_fee IS NULL OR adjusted_labor_fee BETWEEN 0 AND 10000000)",
            name="packing_fee_adjusted",
        ),
        sa.CheckConstraint(
            "(state='approved') = (snapshot IS NOT NULL AND reviewed_by IS NOT NULL "
            "AND reviewed_at IS NOT NULL)",
            name="packing_fee_approved",
        ),
    )
    events = sa.Table(
        EVENTS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        order_fk(nullable=False, index=True),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("before", J, nullable=True),
        sa.Column("after", J, nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('edit','approve','return')", name="packing_fee_action"),
    )
    return [prints, reviews, events]


def upgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)
    sa.Table(ORDERS, metadata, sa.Column("id", sa.Uuid(), primary_key=True))
    for table in tables(metadata):
        table.create(bind=bind, checkfirst=False)

    op.add_column(
        MATERIALS,
        sa.Column("source", sa.String(32), nullable=False, server_default="catalog"),
    )
    op.alter_column(MATERIALS, "source", server_default=None)
    op.add_column(MATERIALS, sa.Column("created_from_order_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        FK_MATERIAL_ORDER,
        MATERIALS,
        ORDERS,
        ["created_from_order_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint("packing_material_source", MATERIALS, SOURCE_CHECK)

    for action, name, description, sort_order in PERMISSIONS:
        bind.execute(
            text(
                """
                insert into app_permissions (
                    permission_key, name, group_key, description, permission_type,
                    module_key, page_key, action_key, field_key, risk_level,
                    sort_order, is_active, created_at, updated_at
                )
                values (
                    :key, :name, 'pmc', :description, 'action',
                    'pmc', :page_key, :action_key, null, 'normal',
                    :sort_order, true, now(), now()
                )
                on conflict (permission_key) do nothing
                """
            ),
            {
                "key": permission_key(action),
                "name": name,
                "description": description,
                "page_key": PAGE,
                "action_key": action,
                "sort_order": sort_order,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table, condition in (
        (PRINTS, "true"),
        (REVIEWS, "true"),
        (EVENTS, "true"),
        (MATERIALS, "source <> 'catalog' OR created_from_order_id IS NOT NULL"),
    ):
        if bind.execute(text(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {condition})")).scalar():
            raise RuntimeError(f"{table} has rows written after 0109; refusing to drop them")
    for action, *_ in PERMISSIONS:
        bind.execute(
            text(
                """
                delete from app_permissions p
                where p.permission_key = :key
                  and not exists (
                    select 1 from app_role_permissions r where r.permission_key = p.permission_key
                  )
                """
            ),
            {"key": permission_key(action)},
        )
    op.drop_constraint("packing_material_source", MATERIALS, type_="check")
    op.drop_constraint(FK_MATERIAL_ORDER, MATERIALS, type_="foreignkey")
    op.drop_column(MATERIALS, "created_from_order_id")
    op.drop_column(MATERIALS, "source")
    op.drop_table(EVENTS)
    op.drop_table(REVIEWS)
    op.drop_table(PRINTS)
