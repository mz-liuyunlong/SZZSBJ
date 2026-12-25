# ruff: noqa: E501
"""Migration-free rule editor API.

Only existing biz_notification_templates and biz_connectors tables are read/written.
The reserved nr2_/nc2_ key namespaces do not overlap six legacy events.
No event dispatch is offered until a durable, separately approved execution store exists.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_any_permission
from app.db.session import get_session_factory
from app.modules.business_connectors.encryption_key import (
    EncryptionKeyUnavailable,
    get_business_fernet,
)
from app.modules.notification_rules.capabilities import (
    Dispatcher,
    HistoryReader,
    InstanceReader,
    LegacyEditor,
    TargetReader,
)

from . import quarantine as quarantine_ops
from .engine import FIELDS, RuleSpec, simulate
from .live_targets import FeishuTargetsError, fetch_live_targets
from .metric_registry import (
    MetricDefinition,
    MetricRuleError,
    approved_metrics,
    get_metric,
    is_metric_rule,
    metrics_for_page,
    validate_metric_rule,
)
from .runtime_service import configured_pilot

router = APIRouter(prefix="/api/business-rules/notification-rules", tags=["Notification rules"])
read_perm = Annotated[
    Principal, Depends(require_any_permission("page:settings:business-config:view"))
]

catalog_read_perm = Annotated[
    Principal, Depends(require_any_permission("page:settings:business-config:view"))
]
RULE_PREFIX = "nr2_"
PERSON_PREFIX = "nc2_"
FORMAT = "SZZSBJ_NO_DDL_NOTIFICATION_RULE_V2"
MAX_DOC_BYTES = 256_000
MAX_HISTORY = 25


def fail(code: str, status: int = 409) -> ApiError:
    return ApiError(code=code, status_code=status)


class MetricConditionFieldOut(BaseModel):
    key: str
    label: str
    kind: str
    operators: list[str]
    unit: str | None = None
    enum_values: list[str] | None = None
    default_op: str | None = None
    default_value: Any | None = None


class NotificationMetricOut(BaseModel):
    page_key: str
    page_label: str
    page_permission_key: str
    metric_key: str
    event_key: str
    label: str
    description: str
    unit: str
    aggregation: str
    business_timezone: str
    business_date_field: str | None
    freshness_field: str
    freshness_max_minutes: int | None
    trigger_cadence: str
    state_key_fields: list[str]
    object_key_fields: list[str]
    dedup_key: str
    permission_key: str
    scope_fields: dict[str, str]
    condition_fields: list[MetricConditionFieldOut]
    status: str
    decision_ref: str
    authority_table: str
    authority_fields: list[str]


class NotificationPageOut(BaseModel):
    page_key: str
    label: str
    permission_key: str
    metrics_count: int


def _metric_rule_or_error(rule: RuleSpec) -> MetricDefinition | None:
    """Map metric rule semantic errors to the frozen unified error.code (422)."""

    if not is_metric_rule(rule):
        return None
    try:
        return validate_metric_rule(rule)
    except MetricRuleError as exc:
        raise fail(exc.code, 422) from None


def _require_metric_source(principal: Principal, metric: MetricDefinition) -> None:
    if not has_permission(principal, metric.permission_key):
        raise ApiError(code="FORBIDDEN", status_code=403)


def _check_metric_write_gate(session: Any) -> None:
    quarantine_ops.acquire_write_lock(session)
    try:
        quarantine_ops.assert_writes_allowed(session)
    except quarantine_ops.QuarantineError as exc:
        raise fail(exc.code, 409) from None


def encode_document(document: dict[str, Any]) -> str:
    blob = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    if len(blob.encode("utf-8")) > MAX_DOC_BYTES:
        raise fail("RULE_DOCUMENT_TOO_LARGE", 422)
    return blob


def decode_rule(row: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    mapping = dict(row)
    try:
        data = json.loads(mapping["body_template"])
        if data["format"] != FORMAT or not isinstance(data["history"], list):
            raise ValueError("Bad rule envelope")
        spec = RuleSpec.model_validate(data["spec"]).model_dump(mode="json")
        UUID(mapping["event_key"][len(RULE_PREFIX) :])
        return data, spec
    except (ValueError, TypeError, KeyError, AttributeError):
        raise fail("RULE_STORAGE_CORRUPT", 500) from None


def public_rule(row: Any) -> dict[str, Any]:
    _, spec = decode_rule(row)
    return {
        "id": str(UUID(row["event_key"][len(RULE_PREFIX) :])),
        "name": spec["name"],
        "event_key": spec["event_key"],
        "enabled": spec["enabled"],
        "spec": spec,
        "version": int(row["version"]),
        "updated_at": str(row["updated_at"]),
    }


def read_rule(session: Any, ident: UUID, lock: bool = False) -> Any:
    suffix = " FOR UPDATE" if lock else ""
    return (
        session.execute(
            text(
                "SELECT event_key,body_template,version,updated_at FROM biz_notification_templates "
                "WHERE event_key=:key" + suffix
            ),
            {"key": RULE_PREFIX + ident.hex},
        )
        .mappings()
        .first()
    )


def new_history_entry(version: int, actor: str, spec: RuleSpec) -> dict[str, Any]:
    return {
        "version": version,
        "actor": actor,
        "created_at": datetime.now(UTC).isoformat(),
        "spec": spec.model_dump(mode="json"),
    }


def save_rule(
    rule: RuleSpec,
    ident: UUID | None,
    actor: str,
    principal: Principal | None = None,
) -> dict[str, Any]:
    metric = _metric_rule_or_error(rule)
    if metric is not None and principal is not None:
        _require_metric_source(principal, metric)
    if rule.enabled:
        if metric is not None:
            raise fail("NOTIFICATION_METRICS_DISABLED", 409)
        raise fail("RULE_ACTIVATION_BLOCKED_NO_DDL_RUNTIME")
    # The public rule id is the UUID suffix of event_key (see public_rule / read_rule).
    # A new draft uses this same UUID for the DB row id and the event_key suffix and
    # must never generate a second, unrelated row id (F-09).
    new_id = ident or uuid4()
    key = RULE_PREFIX + new_id.hex
    with get_session_factory()() as session:
        existing = None
        existing_doc: dict[str, Any] | None = None
        existing_is_metric = False
        if ident is not None:
            # Take the shared cross-process advisory lock before locking the existing
            # row.  The stored row also decides whether a metric rule is involved: a
            # legacy-shaped payload must not bypass the gate for an existing metric
            # draft (t7 F-01), and a rule must never be rewritten across metric/legacy.
            quarantine_ops.acquire_write_lock(session)
            existing = read_rule(session, ident, lock=True)
            if existing is None:
                raise fail("RULE_NOT_FOUND", 404)
            existing_doc, existing_spec = decode_rule(existing)
            existing_is_metric = is_metric_rule(existing_spec)
            if existing_is_metric or metric is not None:
                _check_metric_write_gate(session)
            if existing_is_metric != (metric is not None):
                raise fail("NOTIFICATION_METRIC_EVENT_MISMATCH", 422)
        elif metric is not None:
            _check_metric_write_gate(session)
        if ident is None:
            doc = {
                "format": FORMAT,
                "spec": rule.model_dump(mode="json"),
                "history": [new_history_entry(1, actor, rule)],
            }
            result = session.execute(
                text("""
                INSERT INTO biz_notification_templates
                    (id,event_key,title,body_template,enabled,updated_by)
                VALUES (:id,:key,:title,:document,:enabled,:actor)
                RETURNING event_key,body_template,version,updated_at
            """),
                {
                    "id": new_id,
                    "key": key,
                    "title": rule.name,
                    "document": encode_document(doc),
                    "enabled": rule.enabled,
                    "actor": actor,
                },
            )
        else:
            assert existing is not None and existing_doc is not None
            doc = existing_doc
            version = int(existing["version"]) + 1
            doc["spec"] = rule.model_dump(mode="json")
            doc["history"] = (doc["history"] + [new_history_entry(version, actor, rule)])[
                -MAX_HISTORY:
            ]
            result = session.execute(
                text("""
                UPDATE biz_notification_templates
                SET title=:title,body_template=:document,enabled=:enabled,
                    updated_by=:actor,updated_at=now(),version=version+1
                WHERE event_key=:key
                RETURNING event_key,body_template,version,updated_at
            """),
                {
                    "key": key,
                    "title": rule.name,
                    "document": encode_document(doc),
                    "enabled": rule.enabled,
                    "actor": actor,
                },
            )
        saved = result.mappings().one()
        session.commit()
    return public_rule(saved)


class PersonWrite(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    employee_key: str = Field(min_length=1, max_length=100)
    feishu_open_id: str = Field(min_length=4, max_length=128, repr=False)
    enabled: bool = True


class SimulateBody(BaseModel):
    rule: RuleSpec
    samples: list[dict[str, Any]] = Field(default_factory=list, max_length=300)


@router.get("/mode")
def mode(request: Request, _: read_perm) -> SuccessEnvelope[dict[str, Any], None]:
    return success_response(
        request,
        data={
            "storage": "existing_biz_notification_templates",
            "schema_migration": False,
            "rule_editing": True,
            "simulation": True,
            "automatic_evaluation": False,
            "outbound": False,
        },
    )


@router.get("/fields")
def fields(request: Request, _: read_perm) -> SuccessEnvelope[dict[str, Any], None]:
    return success_response(request, data=FIELDS)


@router.get("/pages")
def metric_pages(
    request: Request, principal: catalog_read_perm
) -> SuccessEnvelope[list[NotificationPageOut], None]:
    counts: dict[str, tuple[MetricDefinition, int]] = {}
    for metric in approved_metrics():
        if not has_permission(principal, metric.permission_key):
            continue
        previous = counts.get(metric.page_key)
        counts[metric.page_key] = (
            (previous[0], previous[1] + 1) if previous is not None else (metric, 1)
        )
    data = [
        NotificationPageOut(
            page_key=metric.page_key,
            label=metric.page_label,
            permission_key=metric.permission_key,
            metrics_count=count,
        )
        for metric, count in counts.values()
    ]
    return success_response(request, data=data)


@router.get("/metrics")
def metric_catalog(
    request: Request,
    principal: catalog_read_perm,
    page_key: Annotated[str, Query(min_length=1, max_length=120)],
) -> SuccessEnvelope[list[NotificationMetricOut], None]:
    data = [
        NotificationMetricOut.model_validate(metric.as_dict())
        for metric in metrics_for_page(page_key)
        if has_permission(principal, metric.permission_key)
    ]
    return success_response(request, data=data)


# FEISHU_LIVE_TARGETS_V1: Existing Feishu app, no DB migrations or outbound messages.
@router.get("/targets")
def targets(request: Request, _: TargetReader) -> SuccessEnvelope[dict[str, Any], None]:
    config = configured_pilot()
    source = "feishu_app_live"
    try:
        live = fetch_live_targets()
    except FeishuTargetsError as exc:
        if config is None:
            raise fail(str(exc), 503) from None
        # The deployment allowlist also works with IAM Feishu notifications disabled.
        live = {"groups": [], "people": []}
        source = "configured_notification_pilot"

    # Legacy connector options remain valid for existing saved drafts.
    with get_session_factory()() as session:
        existing_groups = (
            session.execute(
                text("""
            SELECT id::text AS id,name,enabled FROM biz_connectors
            WHERE kind='feishu_webhook' ORDER BY name
        """)
            )
            .mappings()
            .all()
        )
        existing_people = (
            session.execute(
                text("""
            SELECT event_key,title,body_template,enabled
            FROM biz_notification_templates WHERE left(event_key,4)='nc2_'
            ORDER BY title LIMIT 1000
        """)
            )
            .mappings()
            .all()
        )

    groups = list(live["groups"])
    known_groups = {g["id"] for g in groups}
    if config and config.chat_id not in known_groups:
        groups.append({"id": config.chat_id, "name": "采购计划试点群", "enabled": True})
        known_groups.add(config.chat_id)
    for row in existing_groups:
        if row["id"] not in known_groups:
            groups.append(
                {"id": row["id"], "name": row["name"] + "（旧 Webhook）", "enabled": row["enabled"]}
            )
    people = list(live["people"])
    known_people = {p["id"] for p in people}
    for row in existing_people:
        try:
            doc = json.loads(row["body_template"])
            if doc.get("format") != "SZZSBJ_NO_DDL_PERSON_V2":
                continue
            ident = str(UUID(row["event_key"][4:]))
            if ident not in known_people:
                people.append(
                    {
                        "id": ident,
                        "name": row["title"] + "（旧映射）",
                        "employee_key": doc["employee_key"],
                        "enabled": row["enabled"],
                        "mapped": bool(doc.get("ciphertext")),
                    }
                )
        except (ValueError, TypeError, KeyError, AttributeError):
            raise fail("PERSON_MAPPING_STORAGE_CORRUPT", 500) from None
    return success_response(
        request,
        data={
            "groups": groups,
            "people": people,
            "source": source,
            "runtime_dispatch": False,
        },
    )


@router.post("/people")
def save_person(
    request: Request, body: PersonWrite, principal: LegacyEditor
) -> SuccessEnvelope[dict[str, Any], None]:
    try:
        encrypted = get_business_fernet().encrypt(body.feishu_open_id.encode()).decode("ascii")
    except EncryptionKeyUnavailable:
        raise fail("BUSINESS_ENCRYPTION_KEY_NOT_AVAILABLE", 503) from None
    with get_session_factory()() as session:
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "nc2_" + body.employee_key}
        )
        contacts = (
            session.execute(
                text("""
            SELECT event_key,body_template FROM biz_notification_templates
            WHERE left(event_key,4)='nc2_' FOR UPDATE
        """)
            )
            .mappings()
            .all()
        )
        old_key = None
        for row in contacts:
            try:
                doc = json.loads(row["body_template"])
                if doc.get("employee_key") == body.employee_key:
                    old_key = row["event_key"]
                    break
            except (ValueError, TypeError, AttributeError):
                raise fail("PERSON_MAPPING_STORAGE_CORRUPT", 500) from None
        key = old_key or PERSON_PREFIX + uuid4().hex
        payload = encode_document(
            {
                "format": "SZZSBJ_NO_DDL_PERSON_V2",
                "employee_key": body.employee_key,
                "ciphertext": encrypted,
            }
        )
        if old_key:
            session.execute(
                text("""
                UPDATE biz_notification_templates SET title=:name,body_template=:body,
                enabled=:enabled,updated_by=:actor,version=version+1,updated_at=now()
                WHERE event_key=:key
            """),
                {
                    "name": body.name,
                    "body": payload,
                    "enabled": body.enabled,
                    "actor": str(principal.user_id),
                    "key": key,
                },
            )
        else:
            session.execute(
                text("""
                INSERT INTO biz_notification_templates
                (id,event_key,title,body_template,enabled,updated_by)
                VALUES (:id,:key,:name,:body,:enabled,:actor)
            """),
                {
                    "id": uuid4(),
                    "key": key,
                    "name": body.name,
                    "body": payload,
                    "enabled": body.enabled,
                    "actor": str(principal.user_id),
                },
            )
        session.commit()
    return success_response(
        request,
        data={
            "id": str(UUID(key[4:])),
            "name": body.name,
            "employee_key": body.employee_key,
            "enabled": body.enabled,
        },
    )


@router.get("")
def list_rules(
    request: Request, principal: read_perm
) -> SuccessEnvelope[list[dict[str, Any]], None]:
    with get_session_factory()() as session:
        rows = (
            session.execute(
                text("""
            SELECT event_key,body_template,version,updated_at
            FROM biz_notification_templates
            WHERE left(event_key,4)='nr2_' ORDER BY updated_at DESC LIMIT 2000
        """)
            )
            .mappings()
            .all()
        )
    data = []
    for row in rows:
        _, spec = decode_rule(row)
        metric_key = spec.get("metric_key")
        if metric_key:
            metric = get_metric(str(metric_key))
            if metric is None or not has_permission(principal, metric.permission_key):
                continue
        data.append(public_rule(row))
    return success_response(request, data=data)


@router.post("")
def create_rule(
    request: Request, body: RuleSpec, principal: LegacyEditor
) -> SuccessEnvelope[dict[str, Any], None]:
    return success_response(request, data=save_rule(body, None, str(principal.user_id), principal))


@router.put("/{rule_id}")
def update_rule(
    rule_id: UUID, request: Request, body: RuleSpec, principal: LegacyEditor
) -> SuccessEnvelope[dict[str, Any], None]:
    return success_response(
        request, data=save_rule(body, rule_id, str(principal.user_id), principal)
    )


@router.get("/{rule_id}/versions")
def revisions(
    rule_id: UUID, request: Request, principal: read_perm
) -> SuccessEnvelope[list[dict[str, Any]], None]:
    with get_session_factory()() as session:
        row = read_rule(session, rule_id)
        if row is None:
            raise fail("RULE_NOT_FOUND", 404)
        doc, spec = decode_rule(row)
    metric_key = spec.get("metric_key")
    if metric_key:
        metric = get_metric(str(metric_key))
        if metric is None:
            raise fail("NOTIFICATION_METRIC_NOT_APPROVED", 422)
        _require_metric_source(principal, metric)
    return success_response(
        request,
        data=[
            {k: item[k] for k in ("version", "actor", "created_at")}
            for item in reversed(doc["history"])
        ],
    )


@router.post("/{rule_id}/restore/{version}")
def restore(
    rule_id: UUID, version: int, request: Request, principal: LegacyEditor
) -> SuccessEnvelope[dict[str, Any], None]:
    with get_session_factory()() as session:
        row = read_rule(session, rule_id)
        if row is None:
            raise fail("RULE_NOT_FOUND", 404)
        doc, _ = decode_rule(row)
        item = next((v for v in doc["history"] if v["version"] == version), None)
        if item is None:
            raise fail("RULE_VERSION_NOT_FOUND", 404)
        rule = RuleSpec.model_validate(item["spec"])
    rule.enabled = False
    return success_response(
        request, data=save_rule(rule, rule_id, str(principal.user_id), principal)
    )


@router.post("/simulate")
def simulate_endpoint(
    request: Request, body: SimulateBody, principal: read_perm
) -> SuccessEnvelope[dict[str, Any], None]:
    metric = _metric_rule_or_error(body.rule)
    if metric is not None:
        _require_metric_source(principal, metric)
    return success_response(request, data=simulate(body.rule, body.samples))


@router.get("/instances")
def instances(
    request: Request, _: InstanceReader, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> SuccessEnvelope[list[dict[str, Any]], None]:
    raise fail("NOTIFICATION_RUNTIME_STORAGE_NOT_AVAILABLE")


@router.get("/deliveries")
def deliveries(
    request: Request, _: HistoryReader, limit: Annotated[int, Query(ge=1, le=200)] = 100
) -> SuccessEnvelope[list[dict[str, Any]], None]:
    raise fail("NOTIFICATION_RUNTIME_STORAGE_NOT_AVAILABLE")


@router.post("/evaluate")
def evaluate_endpoint(request: Request, _: Dispatcher) -> SuccessEnvelope[dict[str, Any], None]:
    raise fail("NOTIFICATION_RUNTIME_DISABLED_NO_DDL")


@router.post("/dispatch")
def dispatch_endpoint(request: Request, _: Dispatcher) -> SuccessEnvelope[dict[str, Any], None]:
    raise fail("NOTIFICATION_RUNTIME_DISABLED_NO_DDL")


@router.post("/{rule_id}/instances/{object_key}/ack")
def ack_endpoint(
    rule_id: UUID, object_key: str, request: Request, _: LegacyEditor
) -> SuccessEnvelope[dict[str, Any], None]:
    raise fail("NOTIFICATION_RUNTIME_STORAGE_NOT_AVAILABLE")
