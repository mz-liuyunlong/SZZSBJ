"""Merge the pilot and quarantine revisions; keep both historical upgrade paths."""

from sqlalchemy import text

from alembic import op

revision = "20261218_0125_notice_studio"
down_revision = ("20261217_0123_notification_pilot", "20261218_0124_notification_quarantine")
branch_labels = None
depends_on = None


def upgrade() -> None:
    for ddl in (
        """CREATE TABLE ops_notice_versions (
        rule_id uuid NOT NULL, version int NOT NULL CHECK(version>0),
        spec jsonb NOT NULL, status text NOT NULL CHECK(status in ('草稿','运行中','已暂停')),
        actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(rule_id,version))""",
        """CREATE TABLE ops_notice_heads (
        rule_id uuid PRIMARY KEY, version int NOT NULL, checked_at timestamptz, error_code text,
        FOREIGN KEY(rule_id,version) REFERENCES ops_notice_versions(rule_id,version))""",
        """CREATE TABLE ops_notice_states (
        rule_id uuid NOT NULL, version int NOT NULL, object_key text NOT NULL,
        matched boolean NOT NULL, notified_at timestamptz, observed_at timestamptz NOT NULL,
        PRIMARY KEY(rule_id,version,object_key),
        FOREIGN KEY(rule_id,version) REFERENCES ops_notice_versions(rule_id,version))""",
        """CREATE TABLE ops_notice_outbox (
        id uuid PRIMARY KEY, rule_id uuid, version int, actor text NOT NULL,
        title text NOT NULL, target text NOT NULL, body text NOT NULL,
        status text NOT NULL CHECK(
         status IN ('queued','retry','sent','failed','blocked','unknown')),
        attempts int NOT NULL DEFAULT 0, reason text, receipt text,
        created_at timestamptz NOT NULL DEFAULT now(), due_at timestamptz NOT NULL,
        first_attempt_at timestamptz, sent_at timestamptz,
        FOREIGN KEY(rule_id,version) REFERENCES ops_notice_versions(rule_id,version))""",
        "CREATE INDEX ix_notice_pending ON ops_notice_outbox(due_at) "
        "WHERE status IN ('queued','retry')",
        "CREATE INDEX ix_notice_rate ON ops_notice_outbox(rule_id,created_at)",
    ):
        op.execute(ddl)


def downgrade() -> None:
    if op.get_bind().scalar(
        text("""SELECT EXISTS(SELECT FROM ops_notice_versions)
        OR EXISTS(SELECT FROM ops_notice_outbox)""")
    ):
        raise RuntimeError("NOTIFICATION_STUDIO_DATA_PRESENT")
    for name in (
        "ops_notice_states",
        "ops_notice_outbox",
        "ops_notice_heads",
        "ops_notice_versions",
    ):
        op.drop_table(name)
