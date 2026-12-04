"""SQLAlchemy metadata for the 29 migration-managed automation tables.

The 0107 migration is the schema authority. Keep this metadata in lockstep;
runtime repositories still use bounded transaction-scoped SQL.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base

TYPES = {
    "uuid": UUID(as_uuid=True),
    "text": sa.Text(),
    "int": sa.Integer(),
    "bigint": sa.BigInteger(),
    "bool": sa.Boolean(),
    "time": sa.DateTime(timezone=True),
    "json": JSONB(),
}
STATES = {
    ("automation_sources", "state"): ("candidate", "approved", "deprecated", "blocked"),
    ("automation_metrics", "state"): ("candidate", "approved", "deprecated", "blocked"),
    ("automation_templates", "state"): ("candidate", "approved", "deprecated", "blocked"),
    ("automation_source_versions", "publish_state"): (
        "candidate",
        "approved",
        "rejected",
        "retired",
    ),
    ("automation_metric_versions", "publish_state"): (
        "candidate",
        "approved",
        "rejected",
        "retired",
    ),
    ("automation_template_versions", "publish_state"): (
        "candidate",
        "approved",
        "rejected",
        "retired",
    ),
    ("automation_rules", "status"): ("disabled", "draft", "active", "paused", "archived"),
    ("automation_channels", "readiness"): ("pending", "ready", "blocked"),
    ("automation_recipient_bindings", "binding_state"): ("pending", "verified", "revoked"),
    ("automation_group_grants", "state"): ("pending", "approved", "revoked"),
    ("automation_events", "fanout_state"): ("PENDING", "LEASED", "FANOUT_DONE", "BLOCKED"),
    ("automation_runs", "status"): (
        "PENDING",
        "LEASED",
        "RUNNING",
        "SUCCEEDED",
        "FAILED",
        "BLOCKED",
    ),
    ("automation_instances", "state"): ("BASELINE", "NORMAL", "ACTIVE", "RECOVERED", "UNKNOWN"),
    ("automation_actions", "status"): (
        "PENDING",
        "LEASED",
        "SENDING",
        "SENT",
        "RETRY_WAIT",
        "FAILED",
        "BLOCKED",
        "UNCERTAIN",
        "CANCELLED",
        "EXPIRED",
    ),
    ("automation_rate_reservations", "state"): ("RESERVED", "CONSUMED", "RELEASED", "UNKNOWN"),
    ("automation_aggregation_windows", "status"): ("OPEN", "FROZEN", "MATERIALIZED", "CANCELLED"),
    ("automation_command_receipts", "state"): ("PENDING", "COMPLETED", "FAILED"),
}


def c(
    name: str,
    kind: str = "text",
    *,
    nullable: bool = False,
    default: str | None = None,
    ref: str | None = None,
) -> sa.Column:
    args = [sa.ForeignKey(f"{ref}.id", ondelete="RESTRICT")] if ref else []
    return sa.Column(
        name,
        TYPES[kind],
        *args,
        nullable=nullable,
        server_default=sa.text(default) if default is not None else None,
    )


def _register(
    name: str,
    columns: list[sa.Column],
    *,
    unique: tuple[tuple[str, ...], ...] = (),
    checks: tuple[str, ...] = (),
    indexes: tuple[tuple[str, ...], ...] = (),
    primary: tuple[str, ...] = (),
) -> None:
    suffix = name.removeprefix("automation_")
    table = sa.Table(
        name,
        Base.metadata,
        *(() if primary else (sa.Column("id", UUID(as_uuid=True), primary_key=True),)),
        sa.Column("created_at", TYPES["time"], nullable=False, server_default=sa.text("now()")),
        *columns,
        *((sa.PrimaryKeyConstraint(*primary, name=f"pk_auto_{suffix}"),) if primary else ()),
        *(
            sa.UniqueConstraint(*keys, name=f"uq_auto_{suffix}_{n}")
            for n, keys in enumerate(unique, 1)
        ),
        *(
            sa.CheckConstraint(expr, name=f"ck_auto_{suffix}_{n}")
            for n, expr in enumerate(checks, 1)
        ),
        *(
            sa.CheckConstraint(
                f"{column} IN ({','.join(repr(value) for value in values)})",
                name=f"ck_auto_{suffix}_{column}",
            )
            for (table_name, column), values in STATES.items()
            if table_name == name
        ),
    )
    for n, keys in enumerate(indexes, 1):
        sa.Index(f"ix_auto_{suffix}_{n}", *(table.c[key] for key in keys))


_register(
    "automation_settings",
    [
        c("singleton_key"),
        c("runtime_enabled", "bool", default="false"),
        c("global_outbound_enabled", "bool", default="false"),
        c("quotas", "json", default="'{}'::jsonb"),
        c("retention_policy", "json", default="'{}'::jsonb"),
        c("budget_policy", "json", default="'{}'::jsonb"),
        c("policy_version", "int", default="1"),
        c("revision", "bigint", default="1"),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
    ],
    unique=(("singleton_key",),),
    checks=("policy_version > 0", "revision > 0"),
)

_register(
    "automation_sources",
    [
        c("source_key"),
        c("owner_ref"),
        c("state"),
        c("active_version_id", "uuid", nullable=True),
        c("contract_ref"),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("source_key",),),
    checks=("revision > 0",),
    indexes=(("state",),),
)

_register(
    "automation_source_versions",
    [
        c("source_id", "uuid", ref="automation_sources"),
        c("version", "int"),
        c("manifest", "json"),
        c("authority_ref"),
        c("approval_ref", nullable=True),
        c("publish_state"),
        c("schema_version", "int"),
        c("checksum"),
    ],
    unique=(("source_id", "version"), ("source_id", "id")),
    checks=("version > 0", "schema_version > 0"),
)

_register(
    "automation_metrics",
    [
        c("metric_key"),
        c("owner_ref"),
        c("state"),
        c("active_version_id", "uuid", nullable=True),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("metric_key",),),
    checks=("revision > 0",),
)

_register(
    "automation_metric_versions",
    [
        c("metric_id", "uuid", ref="automation_metrics"),
        c("version", "int"),
        c("expression", "json"),
        c("grain", "json"),
        c("type"),
        c("unit", nullable=True),
        c("dependencies", "json"),
        c("approval_ref", nullable=True),
        c("publish_state"),
        c("schema_version", "int"),
        c("checksum"),
    ],
    unique=(("metric_id", "version"), ("metric_id", "id")),
    checks=("version > 0", "schema_version > 0"),
)

_register(
    "automation_templates",
    [
        c("template_key"),
        c("owner_ref"),
        c("state"),
        c("active_version_id", "uuid", nullable=True),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("template_key",),),
    checks=("revision > 0",),
)

_register(
    "automation_template_versions",
    [
        c("template_id", "uuid", ref="automation_templates"),
        c("version", "int"),
        c("body", "json"),
        c("variables", "json"),
        c("channel_variants", "json"),
        c("publish_state"),
        c("schema_version", "int"),
        c("checksum"),
    ],
    unique=(("template_id", "version"), ("template_id", "id")),
    checks=("version > 0", "schema_version > 0"),
)

_register(
    "automation_rules",
    [
        c("rule_key"),
        c("name"),
        c("owner_ref"),
        c("status"),
        c("draft_version_id", "uuid", nullable=True),
        c("published_version_id", "uuid", nullable=True),
        c("activation_epoch", "bigint", default="0"),
        c("authorization_ref", nullable=True),
        c("next_review_at", "time", nullable=True),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("rule_key",),),
    checks=("activation_epoch >= 0", "revision > 0"),
    indexes=(("status",),),
)

_register(
    "automation_rule_versions",
    [
        c("rule_id", "uuid", ref="automation_rules"),
        c("version", "int"),
        c("definition", "json"),
        c("dependency_lock", "json"),
        c("scope_snapshot", "json"),
        c("config_hash"),
        c("schema_version", "int"),
        c("validation_result", "json"),
    ],
    unique=(("rule_id", "version"), ("rule_id", "id")),
    checks=("version > 0", "schema_version > 0"),
)

_register(
    "automation_channels",
    [
        c("channel_key"),
        c("adapter_key"),
        c("adapter_version", "int"),
        c("app_scope_ref"),
        c("secret_ref", nullable=True),
        c("enabled", "bool", default="false"),
        c("readiness"),
        c("capabilities", "json", default="'{}'::jsonb"),
        c("quotas", "json", default="'{}'::jsonb"),
        c("config", "json", default="'{}'::jsonb"),
        c("last_health_at", "time", nullable=True),
        c("last_health_code", nullable=True),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("channel_key", "app_scope_ref"),),
    checks=("adapter_version > 0", "revision > 0"),
)

_register(
    "automation_recipient_bindings",
    [
        c("employee_ref"),
        c("channel_id", "uuid", ref="automation_channels"),
        c("app_scope_ref"),
        c("external_identity_ref"),
        c("authority_ref"),
        c("binding_state"),
        c("verified_at", "time", nullable=True),
        c("expires_at", "time", nullable=True),
        c("source_revision"),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("employee_ref", "channel_id"), ("channel_id", "external_identity_ref")),
    checks=("revision > 0",),
)

_register(
    "automation_recipient_preferences",
    [
        c("employee_ref"),
        c("ordered_channels", "json", default="'[]'::jsonb"),
        c("quiet_hours", "json", default="'{}'::jsonb"),
        c("timezone"),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
        c("revision", "bigint", default="1"),
    ],
    unique=(("employee_ref",),),
    checks=("revision > 0",),
)

_register(
    "automation_group_grants",
    [
        c("channel_id", "uuid", ref="automation_channels"),
        c("group_ref"),
        c("source_key"),
        c("scope_grant_ref"),
        c("allowed_field_refs", "json", default="'[]'::jsonb"),
        c("membership_policy", "json", default="'{}'::jsonb"),
        c("verified_at", "time", nullable=True),
        c("expires_at", "time"),
        c("state"),
        c("approval_ref"),
        c("revision", "bigint", default="1"),
        c("updated_at", "time", default="now()"),
        c("created_by"),
        c("updated_by"),
    ],
    unique=(("channel_id", "group_ref", "source_key", "scope_grant_ref"),),
    checks=("revision > 0",),
    indexes=(("state", "expires_at"),),
)

_register(
    "automation_events",
    [
        c("producer_key"),
        c("event_key"),
        c("producer_event_id"),
        c("source_version_id", "uuid", ref="automation_source_versions"),
        c("object_key"),
        c("scope_key"),
        c("occurred_at", "time"),
        c("observed_at", "time"),
        c("committed_revision"),
        c("payload", "json"),
        c("payload_hash"),
        c("event_schema_version", "int"),
        c("changed_fields", "json", default="'[]'::jsonb"),
        c("fanout_state"),
        c("lease_until", "time", nullable=True),
        c("lease_token", "uuid", nullable=True),
        c("fence", "bigint", default="0"),
        c("error_code", nullable=True),
    ],
    unique=(("producer_key", "producer_event_id"),),
    checks=("event_schema_version > 0", "fence >= 0"),
    indexes=(("fanout_state", "created_at"),),
)

_register(
    "automation_trigger_state",
    [
        c("rule_version_id", "uuid", ref="automation_rule_versions"),
        c("epoch", "bigint"),
        c("trigger_key"),
        c("shard_key"),
        c("cursor", "json", nullable=True),
        c("next_due_at", "time", nullable=True),
        c("lease_until", "time", nullable=True),
        c("lease_token", "uuid", nullable=True),
        c("fence", "bigint", default="0"),
        c("last_success_at", "time", nullable=True),
        c("last_error_code", nullable=True),
    ],
    unique=(("rule_version_id", "epoch", "trigger_key", "shard_key"),),
    checks=("epoch >= 0", "fence >= 0"),
    indexes=(("next_due_at",),),
)

_register(
    "automation_runs",
    [
        c("rule_version_id", "uuid", ref="automation_rule_versions"),
        c("epoch", "bigint"),
        c("trigger_key"),
        c("run_kind"),
        c("trigger_identity"),
        c("event_id", "uuid", nullable=True, ref="automation_events"),
        c("shard_key"),
        c("status"),
        c("as_of", "time"),
        c("due_at", "time"),
        c("next_retry_at", "time", nullable=True),
        c("retry_count", "int", default="0"),
        c("preview_fingerprint", nullable=True),
        c("auth_snapshot", "json"),
        c("cursor_before", "json", nullable=True),
        c("cursor_after", "json", nullable=True),
        c("counts", "json", default="'{}'::jsonb"),
        c("error_code", nullable=True),
        c("lease_token", "uuid", nullable=True),
        c("lease_until", "time", nullable=True),
        c("fence", "bigint", default="0"),
        c("started_at", "time", nullable=True),
        c("finished_at", "time", nullable=True),
    ],
    unique=(
        ("rule_version_id", "epoch", "trigger_key", "trigger_identity", "shard_key", "run_kind"),
    ),
    checks=("epoch >= 0", "retry_count >= 0", "fence >= 0"),
    indexes=(("status", "due_at"), ("rule_version_id", "created_at")),
)

_register(
    "automation_instances",
    [
        c("rule_id", "uuid", ref="automation_rules"),
        c("source_key"),
        c("scope_key"),
        c("object_key"),
        c("state"),
        c("episode_no", "bigint", default="0"),
        c("evaluated_version_id", "uuid", ref="automation_rule_versions"),
        c("activation_epoch", "bigint"),
        c("first_match_at", "time", nullable=True),
        c("last_match_at", "time", nullable=True),
        c("last_evaluated_at", "time", nullable=True),
        c("recovered_at", "time", nullable=True),
        c("observation_revision", nullable=True),
        c("last_truth"),
        c("last_definite_truth", nullable=True),
        c("last_definite_state", nullable=True),
        c("last_evaluation_key", nullable=True),
        c("last_branch_keys", "json", default="'[]'::jsonb"),
        c("evidence", "json", default="'{}'::jsonb"),
        c("consecutive_count", "int", default="0"),
        c("last_reminder_slot", nullable=True),
        c("ack_at", "time", nullable=True),
        c("ack_actor", nullable=True),
        c("revision", "bigint", default="1"),
    ],
    unique=(("rule_id", "source_key", "scope_key", "object_key"),),
    checks=("episode_no >= 0", "activation_epoch >= 0", "revision > 0", "consecutive_count >= 0"),
    indexes=(("rule_id", "state"), ("scope_key", "state")),
)

_register(
    "automation_actions",
    [
        c("rule_version_id", "uuid", ref="automation_rule_versions"),
        c("epoch", "bigint"),
        c("run_id", "uuid", ref="automation_runs"),
        c("action_key"),
        c("logical_key"),
        c("target_key"),
        c("channel_key"),
        c("channel_id", "uuid", nullable=True, ref="automation_channels"),
        c("scope_key"),
        c("status"),
        c("payload", "json"),
        c("auth_snapshot", "json"),
        c("scheduled_at", "time"),
        c("next_retry_at", "time", nullable=True),
        c("lease_token", "uuid", nullable=True),
        c("lease_until", "time", nullable=True),
        c("fence", "bigint", default="0"),
        c("attempt_count", "int", default="0"),
        c("provider_message_id", nullable=True),
        c("error_code", nullable=True),
        c("idempotency_key"),
        c("expires_at", "time", nullable=True),
        c("provider_state", nullable=True),
        c("accepted_at", "time", nullable=True),
        c("delivered_at", "time", nullable=True),
        c("read_at", "time", nullable=True),
    ],
    unique=(("idempotency_key",),),
    checks=("epoch >= 0", "fence >= 0", "attempt_count >= 0"),
    indexes=(("status", "scheduled_at"), ("target_key", "channel_key", "created_at")),
)

_register(
    "automation_action_items",
    [
        c("action_id", "uuid", ref="automation_actions"),
        c("instance_id", "uuid", nullable=True, ref="automation_instances"),
        c("episode_no", "bigint", nullable=True),
        c("member_key"),
        c("evidence", "json", default="'{}'::jsonb"),
        c("occurrence_key"),
    ],
    unique=(("action_id", "member_key"),),
    indexes=(("instance_id", "episode_no"),),
)

_register(
    "automation_action_attempts",
    [
        c("action_id", "uuid", ref="automation_actions"),
        c("attempt_no", "int"),
        c("fence", "bigint"),
        c("started_at", "time"),
        c("finished_at", "time", nullable=True),
        c("result"),
        c("provider_code", nullable=True),
        c("http_status", "int", nullable=True),
        c("provider_message_id", nullable=True),
        c("error_class", nullable=True),
        c("request_hash"),
    ],
    unique=(("action_id", "attempt_no"),),
    checks=("attempt_no > 0", "fence >= 0"),
    indexes=(("action_id", "started_at"),),
)

_register(
    "automation_rate_buckets",
    [
        c("scope_key"),
        c("bucket_key"),
        c("window_start", "time"),
        c("window_end", "time"),
        c("reserved_count", "bigint", default="0"),
        c("accepted_count", "bigint", default="0"),
        c("revision", "bigint", default="1"),
    ],
    primary=("scope_key", "bucket_key", "window_start"),
    checks=(
        "window_end > window_start",
        "reserved_count >= 0",
        "accepted_count >= 0",
        "revision > 0",
    ),
)

_register(
    "automation_rate_reservations",
    [
        c("action_id", "uuid", ref="automation_actions"),
        c("attempt_no", "int"),
        c("scope_key"),
        c("bucket_key"),
        c("window_start", "time"),
        c("quantity", "int"),
        c("state"),
        c("lease_until", "time", nullable=True),
        c("finalized_at", "time", nullable=True),
    ],
    unique=(("action_id", "attempt_no", "scope_key", "bucket_key", "window_start"),),
    checks=("attempt_no > 0", "quantity > 0"),
)

_register(
    "automation_audit_events",
    [
        c("actor_ref"),
        c("actor_kind"),
        c("operation"),
        c("resource_type"),
        c("resource_id"),
        c("before_version", nullable=True),
        c("after_version", nullable=True),
        c("request_id"),
        c("reason", nullable=True),
        c("outcome"),
        c("redacted_details", "json", default="'{}'::jsonb"),
    ],
    indexes=(
        ("resource_type", "resource_id", "created_at"),
        ("actor_ref", "created_at"),
        ("request_id",),
    ),
)

_register(
    "automation_preview_items",
    [
        c("run_id", "uuid", ref="automation_runs"),
        c("item_key"),
        c("scope_key"),
        c("object_key"),
        c("result"),
        c("reason_codes", "json", default="'[]'::jsonb"),
        c("evidence", "json", default="'{}'::jsonb"),
        c("recipient_summary", "json", default="'{}'::jsonb"),
        c("as_of", "time"),
    ],
    unique=(("run_id", "item_key"),),
    indexes=(("run_id", "result", "item_key"),),
)

_register(
    "automation_instance_history",
    [
        c("instance_id", "uuid", ref="automation_instances"),
        c("episode_no", "bigint"),
        c("transition_key"),
        c("transition_kind"),
        c("rule_version_id", "uuid", ref="automation_rule_versions"),
        c("run_id", "uuid", nullable=True, ref="automation_runs"),
        c("old_state", nullable=True),
        c("new_state"),
        c("actor_ref", nullable=True),
        c("occurrence_at", "time"),
        c("evidence", "json", default="'{}'::jsonb"),
    ],
    unique=(("instance_id", "transition_key"),),
    checks=("episode_no >= 0",),
    indexes=(("instance_id", "episode_no", "occurrence_at"),),
)

_register(
    "automation_aggregation_windows",
    [
        c("rule_version_id", "uuid", ref="automation_rule_versions"),
        c("epoch", "bigint"),
        c("action_key"),
        c("recipient_key"),
        c("channel_id", "uuid", ref="automation_channels"),
        c("scope_key"),
        c("group_key"),
        c("window_start", "time"),
        c("window_end", "time"),
        c("status"),
        c("freeze_revision", "bigint", default="0"),
        c("lease_token", "uuid", nullable=True),
        c("lease_until", "time", nullable=True),
        c("fence", "bigint", default="0"),
        c("manifest_hash", nullable=True),
        c("expected_parts", "int", nullable=True),
    ],
    unique=(
        (
            "rule_version_id",
            "epoch",
            "action_key",
            "recipient_key",
            "channel_id",
            "scope_key",
            "group_key",
            "window_start",
        ),
    ),
    checks=("window_end > window_start", "epoch >= 0", "fence >= 0", "freeze_revision >= 0"),
    indexes=(("status", "window_end"),),
)

_register(
    "automation_aggregation_members",
    [
        c("window_id", "uuid", ref="automation_aggregation_windows"),
        c("occurrence_key"),
        c("instance_id", "uuid", nullable=True, ref="automation_instances"),
        c("episode_no", "bigint", nullable=True),
        c("member_key"),
        c("source_scope_key"),
        c("source_revision"),
        c("evidence", "json", default="'{}'::jsonb"),
        c("auth_snapshot", "json", default="'{}'::jsonb"),
    ],
    unique=(("window_id", "occurrence_key", "member_key"),),
    indexes=(("window_id", "member_key"),),
)

_register(
    "automation_rule_dependencies",
    [
        c("rule_version_id", "uuid", ref="automation_rule_versions"),
        c("dependency_kind"),
        c("dependency_key"),
        c("dependency_version", "int"),
        c("relation_path", "json", default="'[]'::jsonb"),
        c("relation_path_hash"),
        c("reverse_locator_key", nullable=True),
        c("temporal", "bool", default="false"),
        c("scope_contract_ref"),
    ],
    unique=(
        (
            "rule_version_id",
            "dependency_kind",
            "dependency_key",
            "dependency_version",
            "relation_path_hash",
        ),
    ),
    checks=("dependency_version > 0",),
    indexes=(("dependency_key", "dependency_version"),),
)

_register(
    "automation_command_receipts",
    [
        c("actor_ref"),
        c("operation"),
        c("resource_key"),
        c("idempotency_key"),
        c("request_hash"),
        c("response_ref", nullable=True),
        c("state"),
        c("expires_at", "time", nullable=True),
    ],
    unique=(("actor_ref", "operation", "resource_key", "idempotency_key"),),
)

for stable, version, owner, pointers in (
    ("sources", "source_versions", "source_id", ("active_version_id",)),
    ("metrics", "metric_versions", "metric_id", ("active_version_id",)),
    ("templates", "template_versions", "template_id", ("active_version_id",)),
    ("rules", "rule_versions", "rule_id", ("draft_version_id", "published_version_id")),
):
    for pointer in pointers:
        Base.metadata.tables[f"automation_{stable}"].append_constraint(
            sa.ForeignKeyConstraint(
                ["id", pointer],
                [f"automation_{version}.{owner}", f"automation_{version}.id"],
                name=f"fk_auto_{stable}_{pointer}",
                ondelete="RESTRICT",
            )
        )

Base.metadata.tables["automation_rate_reservations"].append_constraint(
    sa.ForeignKeyConstraint(
        ["scope_key", "bucket_key", "window_start"],
        [
            "automation_rate_buckets.scope_key",
            "automation_rate_buckets.bucket_key",
            "automation_rate_buckets.window_start",
        ],
        name="fk_auto_rate_reservations_bucket",
        ondelete="RESTRICT",
    )
)
