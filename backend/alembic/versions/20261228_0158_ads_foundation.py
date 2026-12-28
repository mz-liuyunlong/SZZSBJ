"""Ads storage only. No changes to existing tables, grants or scheduled tasks."""

from alembic import op
from app.modules.ads_foundation.guards_0158 import install, uninstall
from app.modules.ads_foundation.schema_0158 import TABLES

revision = "20261228_0158_ads_foundation"
down_revision = "20261226_0157_base_data_capture"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in TABLES:
        table.create(op.get_bind(), checkfirst=False)
    for ddl in install():
        op.execute(ddl)


def downgrade() -> None:
    # All names come from the immutable revision. Never discard evidence or race writers.
    names = [t.name for t in reversed(TABLES)]
    op.execute("LOCK TABLE " + ", ".join(names) + " IN ACCESS EXCLUSIVE MODE NOWAIT")
    for name in names:
        op.execute(
            f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {name}) THEN "
            f"RAISE EXCEPTION 'ADS_FOUNDATION_NONEMPTY {name}'; END IF; END $$"
        )
    for table in reversed(TABLES):
        table.drop(op.get_bind(), checkfirst=False)
    for ddl in uninstall():
        op.execute(ddl)
