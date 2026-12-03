"""仓库打包费（方案 2026-11-04）：耗材清单、耗材单价、每月打包单价，箱行加包材字段。

Frozen explicit DDL on a local MetaData with the project naming convention (same approach as
0077 / 0079); ``tests/modules/pmc_domestic/test_packing_fee_migration.py`` compares it with the
ORM. Existing box lines are not touched: their new columns stay NULL and those orders are not
charged (Rocky 2026-11-04 「旧单不处理」). ``box_type`` additionally allows ``carton``.

Seed data (frozen here): only the 15 carton and 18 bag specs (sizes) from 包装单价.xls
(Rocky 2026-11-04); three bag pairs with swapped sides are one bag each (Rocky agreed).
**No prices are seeded** (Rocky 2026-12-03: 带价格的数据不能进 GitHub). Material prices and the
monthly packing price are entered after release on the 耗材清单 page by holders of
``packing-materials-manage``; until then the packing fee shows 「—」 with the missing prices.
- Permission ``packing-materials-manage`` (维护耗材清单) in ``app_permissions`` only; no role
  or user grant is touched.
Downgrade refuses once a box line uses the new columns, or once any price, monthly packing
price or page-maintained material exists (they live only in the database, not in Git).
"""

from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op

revision = "20261204_0108_domestic_packing_materials"
down_revision = "20261203_0107_np_performance_remarks"
branch_labels = None
depends_on = None

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
MATERIALS = "ops_domestic_packing_materials"
PRICES = "ops_domestic_packing_material_prices"
LABOR = "ops_domestic_packing_labor_rates"
LINES = "ops_domestic_packing_box_lines"
ACTOR = "migration:20261204_0108"

# (length, width, height) in 包装单价.xls order; prices are not seeded
CARTONS = (
    ("54", "40", "35"),
    ("60", "45", "40"),
    ("62", "50", "32"),
    ("38", "37", "30"),
    ("61", "46", "45"),
    ("42", "32", "35"),
    ("53", "30", "38"),
    ("42", "42", "28.5"),
    ("47", "47", "51"),
    ("33.5", "27", "21"),
    ("53", "23", "30"),
    ("38", "37", "26"),
    ("48", "38", "31.5"),
    ("57", "57", "44"),
    ("88", "46", "16"),
)
# (short side, long side); 20×30/30×20, 25×35/35×25, 35×42/42×35 merged; prices are not seeded
BAGS = (
    ("25", "35"),
    ("35", "45"),
    ("50", "70"),
    ("28", "40"),
    ("60", "80"),
    ("20", "30"),
    ("50", "65"),
    ("25", "31"),
    ("35", "40"),
    ("42", "54"),
    ("35", "42"),
    ("28", "42"),
    ("42", "55"),
    ("17", "29"),
    ("25", "45"),
    ("28", "35"),
    ("17", "20"),
    ("25", "38"),
)
PERMISSION = (
    "action:pmc:domestic-warehouse-board:packing-materials-manage",
    "维护耗材清单（纸箱 / 快递袋 / 打包单价）",
    "国内仓看板：维护耗材清单（纸箱 / 快递袋 / 打包单价）",
    "pmc_domestic_warehouse_board",
    "packing-materials-manage",
    100032,
)
FK_CARTON = "fk_ops_domestic_packing_box_lines_carton_material_id_op_3351"
FK_BAG = "fk_ops_domestic_packing_box_lines_bag_material_id_ops_d_ad88"
OLD_BOX_TYPE = "box_type IN ('A','B','C','custom')"
NEW_BOX_TYPE = "box_type IN ('A','B','C','carton','custom')"
PACKAGING_MODE = "packaging_mode IS NULL OR packaging_mode IN ('original','replaced')"
PACKAGING_MATERIALS = (
    "packaging_mode IS NULL OR ("
    "(packaging_mode='replaced') = (box_type='carton' AND carton_material_id IS NOT NULL)"
    " AND (packaging_mode='original') = (box_type='custom' AND carton_material_id IS NULL)"
    " AND bags_per_box IS NOT NULL"
    " AND (bag_material_id IS NULL) = (bags_per_box=0))"
)
BAGS_PER_BOX = "bags_per_box IS NULL OR bags_per_box BETWEEN 0 AND 100"


def tables(metadata: sa.MetaData) -> list[sa.Table]:
    def stamp(name):
        return (
            sa.Column(f"{name}_by", sa.String(128), nullable=False),
            sa.Column(f"{name}_at", sa.DateTime(timezone=True), nullable=False),
        )

    materials = sa.Table(
        MATERIALS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("spec", sa.String(64), nullable=False),
        sa.Column("length_cm", sa.Numeric(12, 4), nullable=False),
        sa.Column("width_cm", sa.Numeric(12, 4), nullable=False),
        sa.Column("height_cm", sa.Numeric(12, 4), nullable=True),
        sa.Column("color", sa.String(32), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("sort_no", sa.Integer(), nullable=False),
        *stamp("created"),
        *stamp("updated"),
        sa.UniqueConstraint("kind", "spec"),
        sa.CheckConstraint("kind IN ('carton','bag')", name="packing_material_kind"),
        sa.CheckConstraint(
            "length_cm BETWEEN 1 AND 300 AND width_cm BETWEEN 1 AND 300 AND "
            "((kind='carton' AND height_cm BETWEEN 1 AND 300) OR "
            "(kind='bag' AND height_cm IS NULL AND width_cm <= length_cm))",
            name="packing_material_dimensions",
        ),
    )
    prices = sa.Table(
        PRICES,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "material_id",
            sa.Uuid(),
            sa.ForeignKey(f"{MATERIALS}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("unit_price", sa.Numeric(12, 4), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        *stamp("created"),
        sa.CheckConstraint(
            "unit_price >= 0 AND unit_price <= 10000", name="packing_material_price"
        ),
    )
    labor = sa.Table(
        LABOR,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("month", sa.String(7), nullable=False, index=True),
        sa.Column("unit_price", sa.Numeric(12, 4), nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        *stamp("created"),
        sa.CheckConstraint(
            "length(month)=7 AND substr(month,5,1)='-' AND substr(month,6,2) BETWEEN '01' AND '12'",
            name="packing_labor_month",
        ),
        sa.CheckConstraint("unit_price >= 0 AND unit_price <= 1000", name="packing_labor_price"),
    )
    return [materials, prices, labor]


def _box_type_constraint(bind) -> str:
    names = bind.execute(
        text(
            """
            SELECT conname FROM pg_constraint
            WHERE conrelid = CAST(:table AS regclass) AND contype = 'c'
              AND pg_get_constraintdef(oid) ILIKE '%box_type%'
              AND pg_get_constraintdef(oid) NOT ILIKE '%packaging_mode%'
            """
        ),
        {"table": LINES},
    ).scalars()
    names = list(names)
    if names != ["warehouse_box_type"]:
        raise RuntimeError(f"unexpected box_type checks on {LINES}: {names}")
    return names[0]


def upgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)
    for table in tables(metadata):
        table.create(bind=bind, checkfirst=False)

    op.add_column(LINES, sa.Column("packaging_mode", sa.String(16), nullable=True))
    op.add_column(LINES, sa.Column("carton_material_id", sa.Uuid(), nullable=True))
    op.add_column(LINES, sa.Column("bag_material_id", sa.Uuid(), nullable=True))
    op.add_column(LINES, sa.Column("bags_per_box", sa.Integer(), nullable=True))
    op.create_foreign_key(
        FK_CARTON, LINES, MATERIALS, ["carton_material_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_foreign_key(
        FK_BAG, LINES, MATERIALS, ["bag_material_id"], ["id"], ondelete="RESTRICT"
    )
    op.drop_constraint(_box_type_constraint(bind), LINES, type_="check")
    op.create_check_constraint("warehouse_box_type", LINES, NEW_BOX_TYPE)
    op.create_check_constraint("warehouse_packaging_mode", LINES, PACKAGING_MODE)
    op.create_check_constraint("warehouse_packaging_materials", LINES, PACKAGING_MATERIALS)
    op.create_check_constraint("warehouse_bags_per_box", LINES, BAGS_PER_BOX)

    material = text(
        f"""
        INSERT INTO {MATERIALS} (id, kind, spec, length_cm, width_cm, height_cm, color,
            is_active, sort_no, created_by, created_at, updated_by, updated_at)
        VALUES (:id, :kind, :spec, :l, :w, :h, :color, true, :sort, :actor, now(), :actor, now())
        """
    )
    rows = [("carton", f"{ln}×{wd}×{ht}", ln, wd, ht, None) for ln, wd, ht in CARTONS]
    rows += [("bag", f"{short}×{ln}", ln, short, None, "灰黑色") for short, ln in BAGS]
    for index, (kind, spec, length, width, height, color) in enumerate(rows):
        ident = uuid4()
        bind.execute(
            material,
            {
                "id": ident,
                "kind": kind,
                "spec": spec,
                "l": length,
                "w": width,
                "h": height,
                "color": color,
                "sort": (index + 1) * 10,
                "actor": ACTOR,
            },
        )
    key, name, description, page_key, action_key, sort_order = PERMISSION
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
            "key": key,
            "name": name,
            "description": description,
            "page_key": page_key,
            "action_key": action_key,
            "sort_order": sort_order,
        },
    )


def downgrade() -> None:
    bind = op.get_bind()
    used = bind.execute(
        text(
            f"SELECT EXISTS (SELECT 1 FROM {LINES} WHERE packaging_mode IS NOT NULL"
            " OR box_type = 'carton' OR carton_material_id IS NOT NULL"
            " OR bag_material_id IS NOT NULL)"
        )
    ).scalar()
    if used:
        raise RuntimeError(f"{LINES} has boxes with packing materials; refusing to drop them")
    # Prices, monthly packing prices and page-maintained materials are entered after release
    # (they are not in the repository); dropping the tables would lose them silently.
    entered = bind.execute(
        text(
            f"SELECT EXISTS (SELECT 1 FROM {PRICES})"
            f" OR EXISTS (SELECT 1 FROM {LABOR})"
            f" OR EXISTS (SELECT 1 FROM {MATERIALS}"
            " WHERE created_by <> :actor OR updated_by <> :actor OR NOT is_active)"
        ),
        {"actor": ACTOR},
    ).scalar()
    if entered:
        raise RuntimeError(
            "packing materials have entered prices, monthly packing prices or page-maintained"
            " materials; refusing to drop them"
        )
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
        {"key": PERMISSION[0]},
    )
    for name in ("warehouse_bags_per_box", "warehouse_packaging_materials"):
        op.drop_constraint(name, LINES, type_="check")
    op.drop_constraint("warehouse_packaging_mode", LINES, type_="check")
    op.drop_constraint("warehouse_box_type", LINES, type_="check")
    op.create_check_constraint("warehouse_box_type", LINES, OLD_BOX_TYPE)
    op.drop_constraint(FK_BAG, LINES, type_="foreignkey")
    op.drop_constraint(FK_CARTON, LINES, type_="foreignkey")
    for column in ("bags_per_box", "bag_material_id", "carton_material_id", "packaging_mode"):
        op.drop_column(LINES, column)
    op.drop_table(LABOR)
    op.drop_table(PRICES)
    op.drop_table(MATERIALS)
