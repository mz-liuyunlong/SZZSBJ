"""WFS 店铺设置（Rocky 2026-12-08：第一期 = 国内仓 + WFS 待创建货件）。

Frozen explicit DDL on a local MetaData with the project naming convention (same approach as
0108 / 0110); ``tests/modules/pmc_wfs/test_store_settings.py`` compares it with the ORM.

- ``ref_wfs_store_creation_defaults``: one row per (source account, store); ``store_id = '*'`` is
  the 「全部店铺通用」 row. No data is seeded: real return addresses are entered on the page
  after release, and a store without a row falls back to the common row, then to the system
  defaults in code.
- ``evt_wfs_settings_changes``: append-only before / after record of every save.
- Two permissions in ``app_permissions`` only (page + manage); no role or user grant is touched.

Downgrade refuses once any default or change record exists, because dropping them would lose
what was entered.
"""

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261208_0113_wfs_store_settings"
down_revision = "20261207_0112_settlement_order_lines_purchase_order_no"
branch_labels = None
depends_on = None

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
DEFAULTS = "ref_wfs_store_creation_defaults"
CHANGES = "evt_wfs_settings_changes"
PAGE = "pmc_wfs_store_settings"
J = sa.JSON().with_variant(JSONB(), "postgresql")
# (permission key, type, action key, name, description, sort order)
PERMISSIONS = (
    (
        "page:pmc:wfs-store-settings:view",
        "page",
        None,
        "WFS 店铺设置",
        "允许进入并查看「WFS 店铺设置」页面",
        100050,
    ),
    (
        "action:pmc:wfs-store-settings:manage",
        "action",
        "manage",
        "维护 WFS 店铺设置",
        "WFS 店铺设置：修改「全部店铺通用」和各店铺的建货件默认值（不含待创建货件页）",
        10,
    ),
)


def tables(metadata: sa.MetaData) -> list[sa.Table]:
    defaults = sa.Table(
        DEFAULTS,
        metadata,
        sa.Column("source_account_ref", sa.String(128), primary_key=True),
        sa.Column("store_id", sa.String(64), primary_key=True),
        sa.Column("transport", sa.String(16), nullable=False),
        sa.Column("ship_date_offset", sa.Integer(), nullable=False),
        sa.Column("pallet_boxes", sa.Integer(), nullable=False),
        sa.Column("mixed_boxes", sa.Integer(), nullable=False),
        sa.Column("carrier_opt", sa.String(8), nullable=False),
        sa.Column("its", sa.Boolean(), nullable=False),
        sa.Column("return_address", J, nullable=True),
        sa.Column("updated_by", sa.String(128), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "transport IN ('LTL','SMALL_PARCEL','FTL')", name="wfs_store_default_transport"
        ),
        sa.CheckConstraint("carrier_opt IN ('own','wm')", name="wfs_store_default_carrier"),
        sa.CheckConstraint(
            "ship_date_offset >= 0 AND pallet_boxes >= 1 AND mixed_boxes >= 0",
            name="wfs_store_default_numbers",
        ),
    )
    changes = sa.Table(
        CHANGES,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("entity", sa.String(32), nullable=False),
        sa.Column("entity_key", sa.String(128), nullable=False),
        sa.Column("before_json", J, nullable=True),
        sa.Column("after_json", J, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("entity IN ('creation_defaults')", name="wfs_settings_change_entity"),
        sa.Index("ix_wfs_settings_change_time", "created_at"),
    )
    return [defaults, changes]


def upgrade() -> None:
    bind = op.get_bind()
    for table in tables(sa.MetaData(naming_convention=NAMING_CONVENTION)):
        table.create(bind=bind, checkfirst=False)
    for key, kind, action, name, description, sort_order in PERMISSIONS:
        bind.execute(
            text(
                """
                insert into app_permissions (
                    permission_key, name, group_key, description, permission_type,
                    module_key, page_key, action_key, field_key, risk_level,
                    sort_order, is_active, created_at, updated_at
                )
                values (
                    :key, :name, 'pmc', :description, :kind,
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
                "kind": kind,
                "page_key": PAGE,
                "action_key": action,
                "sort_order": sort_order,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table in (DEFAULTS, CHANGES):
        if bind.execute(text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError(f"{table} has rows written after 0112; refusing to drop them")
    for key, *_ in PERMISSIONS:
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
            {"key": key},
        )
    op.drop_table(CHANGES)
    op.drop_table(DEFAULTS)
