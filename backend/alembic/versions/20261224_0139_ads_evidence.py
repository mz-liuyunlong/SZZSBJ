"""Locate published advertising evidence by source page without indexing payloads."""

from alembic import op

revision = "20261224_0139_ads_evidence"
down_revision = "20261224_0138_wfs_period_review"
branch_labels = None
depends_on = None

_TABLE = "dwd_walmart_ad_source_observations"
_INDEX = "ix_ad_source_obs_blob_scope"


def upgrade() -> None:
    # Fail on a same-name remnant rather than accepting a possibly invalid index.
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            _TABLE,
            ["source_blob_id", "source_account_ref", "business_date_la"],
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    # A concurrent DROP commits earlier revisions before a later guard can refuse
    # the rollback. Keep downgrades past 0138 atomic, including relative targets.
    destination = op.get_context().opts.get("destination_rev")
    if destination is not None and destination != down_revision:
        op.drop_index(_INDEX, table_name=_TABLE)
        return
    with op.get_context().autocommit_block():
        op.drop_index(_INDEX, table_name=_TABLE, postgresql_concurrently=True)
