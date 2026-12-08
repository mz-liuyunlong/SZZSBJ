"""WFS 待创建货件（Rocky 2026-12-08：第一期 = 国内仓 + WFS 待创建货件）。

Frozen explicit DDL on a local MetaData with the project naming convention (same approach as
0113); ``tests/modules/pmc_wfs/test_pending_creation.py`` compares it with the ORM.

- ``ops_wfs_creation_operations``: one 「确认创建」 (who clicked and when, frozen snapshot).
  No approval columns: ops with the create permission create directly (Rocky 2026-12-08).
- ``ops_wfs_creation_tickets``: one planned shipment of an operation; ``inbound_order_id`` is
  our order number sent to Walmart, unique.
- ``ops_wfs_box_holds``: every box a ticket occupies; a box can be held once (unique).
- ``evt_wfs_creation_events``: append-only record.
- Two permissions in ``app_permissions`` only (page view + create, the create one high risk
  because it calls Walmart); no role or user grant is touched.

Nothing writes these tables yet: this release only reads them (the list page). Downgrade
refuses once any row exists.
"""

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261208_0114_wfs_pending_creation"
down_revision = "20261208_0113_wfs_store_settings"
branch_labels = None
depends_on = None

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
OPERATIONS = "ops_wfs_creation_operations"
TICKETS = "ops_wfs_creation_tickets"
HOLDS = "ops_wfs_box_holds"
EVENTS = "evt_wfs_creation_events"
ORDERS = "ops_domestic_packing_orders"
BOX_LINES = "ops_domestic_packing_box_lines"
PAGE = "pmc_wfs_pending_packing"
J = sa.JSON().with_variant(JSONB(), "postgresql")
# (permission key, type, action key, name, description, risk, sort order)
PERMISSIONS = (
    (
        "page:pmc:wfs-pending-packing:view",
        "page",
        None,
        "待创建货件",
        "允许进入并查看「待创建货件」页面",
        "normal",
        100040,
    ),
    (
        "action:pmc:wfs-pending-packing:create",
        "action",
        "create",
        "创建 WFS 货件",
        "待创建货件：确认后直接在 Walmart 创建 WFS 入库货件（会调 Walmart 接口）",
        "high",
        10,
    ),
)


def tables(metadata: sa.MetaData) -> list[sa.Table]:
    operations = sa.Table(
        OPERATIONS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "order_id",
            sa.Uuid(),
            sa.ForeignKey(f"{ORDERS}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("source_account_ref", sa.String(128), nullable=False, index=True),
        sa.Column("store_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("snapshot", J, nullable=False),
        sa.Column("actor_uid", sa.String(128), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_account_ref", "idempotency_key"),
        sa.CheckConstraint(
            "state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','UNKNOWN','PARTIAL')",
            name="wfs_creation_state",
        ),
    )
    tickets = sa.Table(
        TICKETS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "operation_id",
            sa.Uuid(),
            sa.ForeignKey(f"{OPERATIONS}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("allocation", J, nullable=False),
        sa.Column("result", J, nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("inbound_order_id", sa.String(40), nullable=True, unique=True),
        sa.UniqueConstraint("operation_id", "number"),
        sa.CheckConstraint("number > 0", name="wfs_ticket_number"),
        sa.CheckConstraint(
            "state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','UNKNOWN')", name="wfs_ticket_state"
        ),
    )
    holds = sa.Table(
        HOLDS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "ticket_id",
            sa.Uuid(),
            sa.ForeignKey(f"{TICKETS}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "order_id",
            sa.Uuid(),
            sa.ForeignKey(f"{ORDERS}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "box_line_id",
            sa.Uuid(),
            sa.ForeignKey(f"{BOX_LINES}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("box_version", sa.Integer(), nullable=False),
        sa.Column("box_ordinal", sa.Integer(), nullable=False),
        sa.UniqueConstraint("box_line_id", "box_version", "box_ordinal"),
        sa.CheckConstraint("box_version > 0 AND box_ordinal > 0", name="wfs_hold_positive"),
    )
    events = sa.Table(
        EVENTS,
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "operation_id",
            sa.Uuid(),
            sa.ForeignKey(f"{OPERATIONS}.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column("actor_uid", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("evidence", J, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    return [operations, tickets, holds, events]


def upgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)
    # Referenced domestic tables, reflected so the foreign keys resolve on this MetaData.
    sa.Table(ORDERS, metadata, sa.Column("id", sa.Uuid(), primary_key=True))
    sa.Table(BOX_LINES, metadata, sa.Column("id", sa.Uuid(), primary_key=True))
    for table in tables(metadata):
        table.create(bind=bind, checkfirst=False)
    for key, kind, action, name, description, risk, sort_order in PERMISSIONS:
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
                    'pmc', :page_key, :action_key, null, :risk,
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
                "risk": risk,
                "sort_order": sort_order,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table in (OPERATIONS, TICKETS, HOLDS, EVENTS):
        if bind.execute(text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError(f"{table} has rows written after 0113; refusing to drop them")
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
    for table in (HOLDS, EVENTS, TICKETS, OPERATIONS):
        op.drop_table(table)
