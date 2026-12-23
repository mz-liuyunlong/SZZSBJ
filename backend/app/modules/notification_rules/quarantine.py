"""Controlled quarantine and maintenance gate for P1 metric notification drafts.

The quarantine table and the persistent maintenance flag are introduced by migration
20261218_0124_notification_quarantine.  All writers and both maintenance commands take
the same transaction-level PostgreSQL advisory lock so the stop-write gate spans the
whole rollback window, not just one process.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from .engine import RuleSpec
from .metric_registry import MetricRuleError, validate_metric_rule

QUARANTINE_TABLE = "ops_notification_rule_quarantine"
MAINTENANCE_TABLE = "ops_notification_rule_maintenance"
MAINTENANCE_CONTROL_KEY = "notification_rule_write"
MAINTENANCE_LOCK_KEY = "notification_rule_quarantine"
RULE_DOCUMENT_FORMAT = "SZZSBJ_NO_DDL_NOTIFICATION_RULE_V2"
METRIC_EVENT_KEY = "metric_alert"

CONFLICT_KEPT_EXISTING = "conflict_kept_existing"
CONFLICT_RESTORED_ORIGINAL = "conflict_restored_original"
RESOLVED_STATUSES = (
    "restored",
    "replaced",
    "already_present",
    CONFLICT_KEPT_EXISTING,
    CONFLICT_RESTORED_ORIGINAL,
)
UNRESOLVED_STATUSES = ("quarantined", "conflict")
CONFLICT_RESOLUTIONS = ("keep-existing", "restore-original")
_RESTORABLE_CONFLICT_REASONS = frozenset(
    {"EXISTING_HIGHER_VERSION_KEPT", "SAME_VERSION_DIFFERENT_CONTENT"}
)
_SNAPSHOT_FIELDS = (
    "id",
    "event_key",
    "title",
    "body_template",
    "enabled",
    "updated_by",
    "updated_at",
    "version",
)


class QuarantineError(RuntimeError):
    """A controlled quarantine/gate violation with a stable error code."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(code if not detail else f"{code}: {detail}")


def _require_actor_reason(actor: str, reason: str) -> None:
    if not actor or not actor.strip():
        raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_ACTOR_REQUIRED")
    if not reason or not reason.strip():
        raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_REASON_REQUIRED")


def acquire_write_lock(session: Session) -> None:
    """Take the cross-process transaction advisory lock shared with draft writers."""

    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": MAINTENANCE_LOCK_KEY},
    )


def storage_ready(session: Session) -> bool:
    return bool(
        session.execute(
            text(
                "SELECT to_regclass(:quarantine) IS NOT NULL "
                "AND to_regclass(:maintenance) IS NOT NULL"
            ),
            {"quarantine": QUARANTINE_TABLE, "maintenance": MAINTENANCE_TABLE},
        ).scalar()
    )


def _maintenance_state(session: Session) -> bool:
    """Read the single trusted maintenance control record; fail closed when absent.

    A missing or malformed control record must never be treated as maintenance off.
    """

    row = (
        session.execute(
            text(
                "SELECT maintenance_on FROM ops_notification_rule_maintenance "
                "WHERE control_key=:key"
            ),
            {"key": MAINTENANCE_CONTROL_KEY},
        )
        .mappings()
        .first()
    )
    if row is None or not isinstance(row["maintenance_on"], bool):
        raise QuarantineError("NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID")
    return row["maintenance_on"]


def maintenance_on(session: Session) -> bool:
    return _maintenance_state(session)


def set_maintenance(session: Session, enabled: bool, actor: str, reason: str) -> None:
    """Update the persistent maintenance flag without recreating a missing record.

    The caller holds the shared advisory lock.  The trusted control record is re-read
    after that lock (missing or malformed state stays fail-closed) and the gate must
    not be turned off while unresolved quarantine records remain.
    """

    _require_actor_reason(actor, reason)
    _maintenance_state(session)
    if not enabled and unresolved_count(session) > 0:
        raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS")
    result = session.execute(
        text(
            "UPDATE ops_notification_rule_maintenance SET maintenance_on=:on, "
            "updated_at=now(), updated_by=:actor, reason=:reason "
            "WHERE control_key=:key"
        ),
        {
            "key": MAINTENANCE_CONTROL_KEY,
            "on": enabled,
            "actor": actor,
            "reason": reason,
        },
    )
    if result.rowcount != 1:
        raise QuarantineError("NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID")


def assert_writes_allowed(session: Session) -> None:
    """Caller already holds the advisory lock in this transaction."""

    if not storage_ready(session):
        raise QuarantineError("NOTIFICATION_STORAGE_UNAVAILABLE")
    if _maintenance_state(session):
        raise QuarantineError("NOTIFICATION_RULE_MAINTENANCE")


def _require_maintenance_active(session: Session) -> None:
    """Maintenance-type writers re-read the control record after taking the lock.

    A valid control record that says maintenance is off must reject restore and
    conflict resolution; missing or malformed state stays
    ``NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID`` (raised by ``_maintenance_state``).
    """

    if not _maintenance_state(session):
        raise QuarantineError("NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE")


def unresolved_count(session: Session) -> int:
    return int(
        session.execute(
            text(
                "SELECT count(*) FROM ops_notification_rule_quarantine "
                "WHERE restore_status = ANY(:statuses)"
            ),
            {"statuses": list(UNRESOLVED_STATUSES)},
        ).scalar()
        or 0
    )


def _row_to_jsonable(row: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in dict(row).items():
        if isinstance(value, datetime):
            result[key] = value.isoformat()
        elif isinstance(value, UUID):
            result[key] = str(value)
        else:
            result[key] = value
    return result


def _is_metric_row(row: Mapping[str, Any]) -> bool:
    try:
        document = json.loads(row["body_template"])
    except (TypeError, ValueError):
        return False
    if not isinstance(document, dict):
        return False
    spec = document.get("spec")
    return (
        isinstance(spec, dict)
        and bool(spec.get("metric_key"))
        and spec.get("event_key") == "metric_alert"
    )


def quarantine_metric_rules(session: Session, *, actor: str, reason: str) -> dict[str, int]:
    """Back up metric_alert nr2_ drafts and remove them in the same transaction.

    Idempotent: a second call finds no candidate row and changes nothing.
    """

    _require_actor_reason(actor, reason)
    acquire_write_lock(session)
    if not storage_ready(session):
        raise QuarantineError("NOTIFICATION_STORAGE_UNAVAILABLE")
    set_maintenance(session, True, actor, reason)
    rows = (
        session.execute(
            text(
                "SELECT id, event_key, title, body_template, enabled, updated_by, updated_at, "
                "version FROM biz_notification_templates "
                "WHERE left(event_key,4)='nr2_' ORDER BY event_key FOR UPDATE"
            )
        )
        .mappings()
        .all()
    )
    quarantined = 0
    for row in rows:
        if not _is_metric_row(row):
            continue
        original_row = _row_to_jsonable(row)
        session.execute(
            text(
                "INSERT INTO ops_notification_rule_quarantine "
                "(original_id, event_key, rule_version, original_row, actor, reason, "
                "restore_status) VALUES (:original_id, :event_key, :rule_version, "
                "CAST(:original_row AS jsonb), :actor, :reason, 'quarantined')"
            ),
            {
                "original_id": str(row["id"]),
                "event_key": row["event_key"],
                "rule_version": int(row["version"]),
                "original_row": json.dumps(original_row, ensure_ascii=False),
                "actor": actor,
                "reason": reason,
            },
        )
        session.execute(
            text("DELETE FROM biz_notification_templates WHERE event_key=:event_key"),
            {"event_key": row["event_key"]},
        )
        quarantined += 1
    return {"quarantined": quarantined}


def _restore_row(session: Session, original: Mapping[str, Any]) -> None:
    session.execute(
        text(
            "INSERT INTO biz_notification_templates "
            "(id, event_key, title, body_template, enabled, updated_by, updated_at, version) "
            "VALUES (CAST(:id AS uuid), :event_key, :title, :body_template, :enabled, "
            ":updated_by, CAST(:updated_at AS timestamptz), :version)"
        ),
        {
            "id": original["id"],
            "event_key": original["event_key"],
            "title": original["title"],
            "body_template": original["body_template"],
            "enabled": original["enabled"],
            "updated_by": original["updated_by"],
            "updated_at": original["updated_at"],
            "version": original["version"],
        },
    )


def _replace_row(session: Session, original: Mapping[str, Any]) -> None:
    session.execute(
        text(
            "UPDATE biz_notification_templates SET title=:title, body_template=:body_template, "
            "enabled=:enabled, updated_by=:updated_by, "
            "updated_at=CAST(:updated_at AS timestamptz), "
            "version=:version WHERE event_key=:event_key"
        ),
        {
            "event_key": original["event_key"],
            "title": original["title"],
            "body_template": original["body_template"],
            "enabled": original["enabled"],
            "updated_by": original["updated_by"],
            "updated_at": original["updated_at"],
            "version": original["version"],
        },
    )


def _same_row(existing: Mapping[str, Any], original: Mapping[str, Any]) -> bool:
    keys = ("title", "body_template", "enabled", "updated_by", "version")
    return all(str(existing.get(key)) == str(original.get(key)) for key in keys)


def _load_rule_document(value: Any) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    return value if isinstance(value, Mapping) else None


def _document_metric_key(document: Mapping[str, Any]) -> tuple[str | None, str]:
    """Return (metric_key, issue). ``issue`` is empty only for a valid metric document."""

    if document.get("format") != RULE_DOCUMENT_FORMAT:
        return None, "DOCUMENT_FORMAT_MISMATCH"
    if not isinstance(document.get("history"), list):
        return None, "DOCUMENT_HISTORY_INVALID"
    spec_data = document.get("spec")
    if not isinstance(spec_data, Mapping):
        return None, "DOCUMENT_SPEC_INVALID"
    try:
        rule = RuleSpec.model_validate(spec_data)
    except Exception:
        return None, "DOCUMENT_SPEC_INVALID"
    if rule.event_key != METRIC_EVENT_KEY:
        return None, "RULE_TYPE_NOT_METRIC"
    if not rule.metric_key:
        return None, "METRIC_KEY_MISSING"
    if not rule.page_key:
        return None, "PAGE_KEY_MISSING"
    try:
        validate_metric_rule(rule)
    except MetricRuleError as exc:
        return str(rule.metric_key), f"METRIC_RULE_INVALID:{exc.code}"
    return str(rule.metric_key), ""


def _snapshot_identity_conflict(
    record: Mapping[str, Any], original: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Compare the two snapshot identity fields independently.

    ``record.original_id`` is the biz_notification_templates.id at quarantine time and
    ``record.event_key`` is its event_key; each is compared with its own value in
    ``original_row``.  The public rule id is the event_key UUID suffix, while the
    database row id is a separate identity: historical rows may legally carry a
    database id that differs from that suffix (created before the F-09 identity fix).
    Never derive event_key from original_id.
    """

    missing = [field for field in _SNAPSHOT_FIELDS if field not in original]
    if missing:
        return {"reason": "QUARANTINE_SNAPSHOT_INVALID", "evidence": {"missing_fields": missing}}
    mismatches: dict[str, Any] = {}
    if str(original["id"]) != str(record["original_id"]):
        mismatches["original_id"] = {
            "record": str(record["original_id"]),
            "original_row": str(original["id"]),
        }
    if str(original["event_key"]) != str(record["event_key"]):
        mismatches["event_key"] = {
            "record": str(record["event_key"]),
            "original_row": str(original["event_key"]),
        }
    try:
        version_matches = int(original["version"]) == int(record["rule_version"])
    except (TypeError, ValueError):
        version_matches = False
    if not version_matches:
        mismatches["rule_version"] = {
            "record": record["rule_version"],
            "original_row": original.get("version"),
        }
    if mismatches:
        return {"reason": "QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH", "evidence": mismatches}
    return None


def _conflict_evidence(
    record: Mapping[str, Any],
    existing: Mapping[str, Any],
    *,
    existing_metric_key: str | None,
    original_metric_key: str | None,
) -> dict[str, Any]:
    return {
        "original_id": str(record["original_id"]),
        "event_key": str(record["event_key"]),
        "existing_id": str(existing.get("id")),
        "existing_event_key": str(existing.get("event_key")),
        "existing_version": int(existing["version"]),
        "quarantine_version": int(record["rule_version"]),
        "existing_metric_key": existing_metric_key,
        "quarantine_metric_key": original_metric_key,
    }


def _evaluate_restore(
    record: Mapping[str, Any],
    original: Mapping[str, Any] | None,
    existing: Mapping[str, Any] | None,
) -> tuple[str, dict[str, Any] | None]:
    """Classify one quarantined record against the current template row.

    Any snapshot identity, document, rule-type or metric mismatch becomes a conflict;
    only same identity + same metric + a valid lower existing version is ``replaced``.
    """

    if original is None:
        return "conflict", {
            "reason": "QUARANTINE_SNAPSHOT_INVALID",
            "evidence": {"issue": "original_row_unreadable"},
        }
    identity_conflict = _snapshot_identity_conflict(record, original)
    if identity_conflict is not None:
        return "conflict", identity_conflict

    original_document = _load_rule_document(original.get("body_template"))
    if original_document is None:
        return "conflict", {
            "reason": "QUARANTINE_ORIGINAL_DOCUMENT_CORRUPT",
            "evidence": {"issue": "DOCUMENT_NOT_JSON"},
        }
    original_metric_key, original_issue = _document_metric_key(original_document)
    if original_issue:
        return "conflict", {
            "reason": (
                "QUARANTINE_ORIGINAL_RULE_TYPE_MISMATCH"
                if original_issue == "RULE_TYPE_NOT_METRIC"
                else "QUARANTINE_ORIGINAL_DOCUMENT_CORRUPT"
            ),
            "evidence": {"issue": original_issue},
        }

    if existing is None:
        return "restored", None

    existing_document = _load_rule_document(existing.get("body_template"))
    if existing_document is None:
        return "conflict", {
            "reason": "EXISTING_DOCUMENT_CORRUPT",
            "evidence": {"issue": "DOCUMENT_NOT_JSON"},
        }
    existing_metric_key, existing_issue = _document_metric_key(existing_document)
    if (
        existing_metric_key is not None
        and original_metric_key is not None
        and existing_metric_key != original_metric_key
    ):
        return "conflict", {
            "reason": "EXISTING_METRIC_KEY_MISMATCH",
            "evidence": {
                "existing_metric_key": existing_metric_key,
                "quarantine_metric_key": original_metric_key,
            },
        }
    if existing_issue:
        return "conflict", {
            "reason": (
                "EXISTING_RULE_TYPE_MISMATCH"
                if existing_issue == "RULE_TYPE_NOT_METRIC"
                else "EXISTING_DOCUMENT_CORRUPT"
            ),
            "evidence": {"issue": existing_issue},
        }
    if str(existing.get("id")) != str(original.get("id")):
        return "conflict", {
            "reason": "EXISTING_ORIGINAL_ID_MISMATCH",
            "evidence": {
                "existing_id": str(existing.get("id")),
                "original_id": str(original.get("id")),
            },
        }

    existing_version = int(existing["version"])
    quarantine_version = int(record["rule_version"])
    evidence = _conflict_evidence(
        record,
        existing,
        existing_metric_key=existing_metric_key,
        original_metric_key=original_metric_key,
    )
    if existing_version < quarantine_version:
        return "replaced", {
            "reason": "EXISTING_LOWER_VERSION_REPLACED",
            "existing_version": existing_version,
            "quarantine_version": quarantine_version,
            "evidence": evidence,
        }
    if existing_version > quarantine_version:
        return "conflict", {
            "reason": "EXISTING_HIGHER_VERSION_KEPT",
            "existing_version": existing_version,
            "quarantine_version": quarantine_version,
            "evidence": evidence,
        }
    if _same_row(existing, original):
        return "already_present", None
    return "conflict", {
        "reason": "SAME_VERSION_DIFFERENT_CONTENT",
        "existing_version": existing_version,
        "quarantine_version": quarantine_version,
        "existing_body_template": existing["body_template"],
        "quarantine_body_template": original["body_template"],
        "evidence": evidence,
    }


def restore_quarantined_rules(session: Session, *, actor: str, reason: str) -> dict[str, int]:
    """Restore unresolved quarantine records in the same transaction, resolving conflicts."""

    _require_actor_reason(actor, reason)
    acquire_write_lock(session)
    if not storage_ready(session):
        raise QuarantineError("NOTIFICATION_STORAGE_UNAVAILABLE")
    _require_maintenance_active(session)
    records = (
        session.execute(
            text(
                "SELECT id, original_id, event_key, rule_version, original_row FROM "
                "ops_notification_rule_quarantine WHERE restore_status='quarantined' "
                "ORDER BY id FOR UPDATE"
            )
        )
        .mappings()
        .all()
    )
    restored = replaced = already_present = conflicts = 0
    for record in records:
        original = record["original_row"]
        if isinstance(original, str):
            try:
                original = json.loads(original)
            except (TypeError, ValueError):
                original = None
        if not isinstance(original, Mapping):
            original = None
        existing = (
            session.execute(
                text(
                    "SELECT id, event_key, title, body_template, enabled, updated_by, "
                    "updated_at, version FROM biz_notification_templates "
                    "WHERE event_key=:event_key FOR UPDATE"
                ),
                {"event_key": record["event_key"]},
            )
            .mappings()
            .first()
        )
        status, conflict_detail = _evaluate_restore(record, original, existing)
        if status == "restored":
            _restore_row(session, original)
            restored += 1
        elif status == "replaced":
            _replace_row(session, original)
            replaced += 1
        elif status == "already_present":
            already_present += 1
        else:
            conflicts += 1
        session.execute(
            text(
                "UPDATE ops_notification_rule_quarantine SET restore_status=:status, "
                "restored_at=now(), restored_by=:actor, conflict_detail=CAST(:detail AS jsonb) "
                "WHERE id=:id"
            ),
            {
                "status": status,
                "actor": actor,
                "detail": json.dumps(conflict_detail, ensure_ascii=False)
                if conflict_detail is not None
                else None,
                "id": record["id"],
            },
        )
    return {
        "restored": restored,
        "replaced": replaced,
        "already_present": already_present,
        "conflicts": conflicts,
    }


def _conflict_detail_dict(record: Mapping[str, Any]) -> dict[str, Any]:
    detail = record.get("conflict_detail")
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except (TypeError, ValueError):
            detail = None
    return dict(detail) if isinstance(detail, Mapping) else {}


def _conflict_is_restorable(
    record: Mapping[str, Any],
    original: Mapping[str, Any] | None,
    existing: Mapping[str, Any] | None,
) -> bool:
    """A legal conflict keeps identity/type/metric and a valid document on both sides."""

    status, detail = _evaluate_restore(record, original, existing)
    if status == "conflict":
        return bool(detail and detail.get("reason") in _RESTORABLE_CONFLICT_REASONS)
    return True


def _load_original_row(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    original = record["original_row"]
    if isinstance(original, str):
        try:
            original = json.loads(original)
        except (TypeError, ValueError):
            original = None
    return original if isinstance(original, Mapping) else None


def _lock_existing_template(session: Session, event_key: str) -> Mapping[str, Any] | None:
    """Re-read the current template row inside the advisory-lock transaction."""

    return (
        session.execute(
            text(
                "SELECT id, event_key, title, body_template, enabled, updated_by, "
                "updated_at, version FROM biz_notification_templates "
                "WHERE event_key=:event_key FOR UPDATE"
            ),
            {"event_key": event_key},
        )
        .mappings()
        .first()
    )


def resolve_quarantine_conflicts(
    session: Session,
    *,
    actor: str,
    reason: str,
    resolution: str,
    record_id: str | UUID | None = None,
    confirm_restore_original: bool = False,
) -> dict[str, int]:
    """Resolve recorded restore conflicts in a controlled, auditable way.

    ``keep-existing`` accepts the current template row and keeps its content.
    ``restore-original`` overwrites it with the quarantined snapshot only after
    explicit confirmation and only for a legal same-identity/same-metric conflict.
    A cross-type, identity-mismatched or corrupt-document conflict is never
    force-restorable.  Original conflict evidence in conflict_detail is kept and the
    resolution (actor/reason/time/version/evidence) is appended there.
    """

    _require_actor_reason(actor, reason)
    if resolution not in CONFLICT_RESOLUTIONS:
        raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_RESOLUTION_INVALID")
    if resolution == "restore-original" and not confirm_restore_original:
        raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_CONFIRM_RESTORE_ORIGINAL_REQUIRED")
    acquire_write_lock(session)
    if not storage_ready(session):
        raise QuarantineError("NOTIFICATION_STORAGE_UNAVAILABLE")
    _require_maintenance_active(session)

    columns = (
        "id, original_id, event_key, rule_version, original_row, restore_status, conflict_detail"
    )
    if record_id is not None:
        try:
            normalized = str(UUID(str(record_id)))
        except (TypeError, ValueError):
            raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_RECORD_NOT_FOUND") from None
        records = (
            session.execute(
                text(
                    f"SELECT {columns} FROM ops_notification_rule_quarantine "
                    "WHERE id=CAST(:id AS uuid) FOR UPDATE"
                ),
                {"id": normalized},
            )
            .mappings()
            .all()
        )
        if not records:
            raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_RECORD_NOT_FOUND")
    else:
        records = (
            session.execute(
                text(
                    f"SELECT {columns} FROM ops_notification_rule_quarantine "
                    "WHERE restore_status='conflict' ORDER BY id FOR UPDATE"
                )
            )
            .mappings()
            .all()
        )

    target_status = (
        CONFLICT_KEPT_EXISTING if resolution == "keep-existing" else CONFLICT_RESTORED_ORIGINAL
    )
    resolved = kept_existing = restored_original = already_resolved = 0

    # Validate every selected record before any write so a batch with an
    # unprocessable item is atomic (never a half-resolved batch).  The existing
    # template row is re-read with FOR UPDATE after the shared advisory lock.
    pending: list[dict[str, Any]] = []
    for record in records:
        status = record["restore_status"]
        if status in (CONFLICT_KEPT_EXISTING, CONFLICT_RESTORED_ORIGINAL):
            if status == target_status:
                already_resolved += 1
                continue
            raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_CONFLICT_ALREADY_RESOLVED")
        if status != "conflict":
            if record_id is not None:
                raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_RECORD_NOT_CONFLICT")
            continue

        original = _load_original_row(record)
        existing = _lock_existing_template(session, record["event_key"])
        if resolution == "restore-original":
            if original is None or not _conflict_is_restorable(record, original, existing):
                raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE")
        elif existing is None:
            # keep-existing accepts the current template row, so a missing target
            # cannot be "kept": reject, leave the conflict unresolved, and keep the
            # original quarantine record and conflict evidence intact.
            raise QuarantineError("NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND")
        pending.append({"record": record, "original": original, "existing": existing})

    for item in pending:
        record = item["record"]
        original = item["original"]
        existing = item["existing"]
        if resolution == "restore-original":
            if existing is None:
                _restore_row(session, original)
            else:
                _replace_row(session, original)
            restored_original += 1
        else:
            kept_existing += 1
        resolved += 1

        detail = _conflict_detail_dict(record)
        resolved_at = session.execute(text("SELECT now()")).scalar()
        existing_version = int(existing["version"]) if existing is not None else None
        detail.update(
            {
                "resolution": resolution,
                "resolved_by": actor,
                "resolved_at": resolved_at.isoformat() if resolved_at else None,
                "resolution_reason": reason,
                "resolution_evidence": {
                    "conflict_reason": detail.get("reason"),
                    "original_id": str(record["original_id"]),
                    "event_key": str(record["event_key"]),
                    "existing_version": existing_version,
                    "quarantine_version": int(record["rule_version"]),
                    "resolved_version": (
                        int(original["version"])
                        if resolution == "restore-original" and original is not None
                        else existing_version
                    ),
                },
            }
        )
        session.execute(
            text(
                "UPDATE ops_notification_rule_quarantine SET restore_status=:status, "
                "restored_at=now(), restored_by=:actor, conflict_detail=CAST(:detail AS jsonb) "
                "WHERE id=:id"
            ),
            {
                "status": target_status,
                "actor": actor,
                "detail": json.dumps(detail, ensure_ascii=False),
                "id": record["id"],
            },
        )
    return {
        "resolved": resolved,
        "kept_existing": kept_existing,
        "restored_original": restored_original,
        "already_resolved": already_resolved,
    }


def quarantine_status(session: Session) -> dict[str, Any]:
    if not storage_ready(session):
        return {"storage_ready": False, "maintenance_on": False, "quarantine_records": 0}
    try:
        state = _maintenance_state(session)
        state_valid = True
    except QuarantineError:
        state = None
        state_valid = False
    counts = {
        str(row[0]): int(row[1])
        for row in session.execute(
            text(
                "SELECT restore_status, count(*) FROM ops_notification_rule_quarantine "
                "GROUP BY restore_status"
            )
        ).all()
    }
    return {
        "storage_ready": True,
        "maintenance_on": state,
        "maintenance_state_valid": state_valid,
        "quarantine_records": sum(counts.values()),
        "by_status": counts,
        "unresolved": unresolved_count(session),
    }
