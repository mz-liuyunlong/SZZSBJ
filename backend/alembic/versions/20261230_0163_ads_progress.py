"""Local ad reconciliation receipts. No backfill or schedule changes."""

from alembic import op

revision = "20261230_0163_ads_progress"
down_revision = "20261230_0162_wfs_cancel"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE gov_ads_reconciliation (
        source_account_ref varchar(128) NOT NULL,
        purpose varchar(32) NOT NULL,
        scope_key text NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        retry_at timestamptz,
        details jsonb NOT NULL DEFAULT '{}',
        PRIMARY KEY (source_account_ref,purpose,scope_key)
    )
    """)
    op.execute("""
    CREATE TABLE gov_ads_bid_watermark (
        source_account_ref varchar(128) NOT NULL,
        object_type varchar(64) NOT NULL,
        object_key text NOT NULL,
        last_seen_at timestamptz NOT NULL,
        PRIMARY KEY (source_account_ref,object_type,object_key)
    )
    """)


def downgrade():
    op.execute("""
    LOCK TABLE gov_ads_reconciliation,gov_ads_bid_watermark IN ACCESS EXCLUSIVE MODE NOWAIT;
    DO $$ BEGIN
      IF EXISTS (SELECT FROM gov_ads_reconciliation)
        OR EXISTS (SELECT FROM gov_ads_bid_watermark) THEN
        RAISE EXCEPTION 'retain ad audit and observation state';
      END IF;
    END $$
    """)
    op.drop_table("gov_ads_bid_watermark")
    op.drop_table("gov_ads_reconciliation")
