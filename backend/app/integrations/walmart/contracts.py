"""Strict OpenAPI 3.x contract registry for Walmart Marketplace operations.

Request preparation is offline. A protected executor must independently
authorize the caller, store, endpoint, and any write approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

from app.integrations.walmart import public_wire

_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete"})
_PATH = re.compile(r"^/v[1-9][0-9]{0,2}(?:/[a-zA-Z0-9_{}.-]+)+$")
_VAR = re.compile(r"\{([a-zA-Z][a-zA-Z0-9_]*)\}")
_IDENTIFIER = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{1,127}$")
_RESTRICTED = frozenset({"authorization", "wm_sec.access_token", "host", "cookie"})
_SUPPORTED_BODY_TYPES = frozenset(
    {"application/json", "application/xml", "text/xml", "application/x-www-form-urlencoded"}
)
_PERMISSION = re.compile(r"^action:walmart:[a-z0-9:_-]{1,96}$")
_FAMILY = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_LOCATIONS = frozenset({"path", "query", "header"})
_KINDS = frozenset({"string", "integer", "number", "boolean", "array", "object", "null", "union"})
MAX_CONTRACT_DICT_BYTES = 256 * 1024


class ContractError(ValueError):
    """Stable non-secret failure codes."""


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    location: str
    required: bool = False
    kind: str = "string"
    enum: tuple[str, ...] = ()
    maximum: int | None = None
    schema: Mapping[str, Any] | None = None
    style: str = "form"
    explode: bool = True


@dataclass(frozen=True, slots=True)
class Operation:
    key: str
    method: str
    path: str
    fields: tuple[Field, ...]
    has_body: bool = False
    source: str = "unverified"
    enabled: bool = False
    request_schema: Mapping[str, Any] | None = None
    request_content_type: str = "application/json"
    body_required: bool = False
    media_supported: bool = True
    mutating: bool | None = None
    # "json" (default), "pdf" or "zip": how the provider answers a successful call. "zip" is
    # the on-request report download: Walmart answers JSON with a downloadURL on the same
    # host and the transport brings the ZIP bytes back base64-encoded.
    response_kind: str = "json"
    # Catalog family (wfs, feeds, ...) and the SZZSBJ business permission a caller needs.
    # Both are filled by the unified registry; the cloud verifier treats them as data.
    family: str = ""
    permission: str | None = None
    wire: Mapping[str, Any] | None = None
    # Packaged routes carry their main-project limits in the signed policy.
    # Extended routes already have wire.rate_rules, never both.
    rate_rules: list[dict[str, Any]] | None = None

    @property
    def is_write(self) -> bool:
        return self.method != "GET" if self.mutating is None else self.mutating

    @property
    def risk(self) -> str:
        return "write" if self.is_write else "read"


@dataclass(frozen=True, slots=True)
class PreparedRequest:
    key: str
    method: str
    path: str
    query: Mapping[str, Any]
    body: Any
    is_write: bool
    content_type: str = "application/json"
    response_kind: str = "json"
    # Protocol v3: the signed contract this request was prepared from (see contract_dict)
    # and the caller's original parameter values (path + query), which the cloud side
    # feeds into the same ``prepare`` to recompute and compare the resolved path.
    contract: Mapping[str, Any] | None = None
    params: Mapping[str, Any] | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    wire: Mapping[str, Any] | None = None


def canonical_json(value: Any) -> bytes:
    """Deterministic UTF-8 JSON used for hashing and signing on both sides."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise ContractError("WALMART_CANONICAL_JSON_INVALID") from None


def sha256_hex(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _field_dict(field: Field) -> dict[str, Any]:
    return {
        "name": field.name,
        "location": field.location,
        "required": field.required,
        "kind": field.kind,
        "enum": list(field.enum),
        "maximum": field.maximum,
        "schema": field.schema,
        "style": field.style,
        "explode": field.explode,
    }


def contract_dict(operation: Operation, *, registry_version: str = "") -> dict[str, Any]:
    """Serialize an operation into the data the cloud side re-validates and executes."""
    result = {
        "key": operation.key,
        "method": operation.method,
        "path": operation.path,
        "fields": [_field_dict(field) for field in operation.fields],
        "has_body": operation.has_body,
        "body_required": operation.body_required,
        "request_content_type": operation.request_content_type,
        "request_schema": operation.request_schema,
        "media_supported": operation.media_supported,
        "mutating": operation.is_write,
        "response_kind": operation.response_kind,
        "source": operation.source,
        "family": operation.family,
        "permission": operation.permission,
        "registry_version": registry_version,
    }
    if operation.rate_rules is not None:
        _expect(operation.wire is None)
        result["rate_rules"] = operation.rate_rules
    if operation.wire is not None:
        result["wire"] = operation.wire
    return result


def _expect(condition: bool) -> None:
    if not condition:
        raise ContractError("WALMART_CONTRACT_INVALID")


def operation_from_contract(contract: Any) -> Operation:
    """Rebuild an Operation from a (verified) contract dict; every shape is checked."""
    _expect(isinstance(contract, Mapping))
    _expect(len(canonical_json(contract)) <= MAX_CONTRACT_DICT_BYTES)
    allowed = {
        "key",
        "method",
        "path",
        "fields",
        "has_body",
        "body_required",
        "request_content_type",
        "request_schema",
        "media_supported",
        "mutating",
        "response_kind",
        "source",
        "family",
        "permission",
        "registry_version",
    }
    _expect(set(contract) in (allowed, allowed | {"wire"}, allowed | {"rate_rules"}))
    if "rate_rules" in contract:
        try:
            public_wire.validate_rate_rules(contract["rate_rules"])
        except public_wire.WireRejected as error:
            raise ContractError(str(error)) from None
    wire = contract.get("wire")
    if "wire" in contract:
        try:
            public_wire.validate_profile(wire)
        except public_wire.WireRejected as error:
            raise ContractError(str(error)) from None
    key, method, path = contract["key"], contract["method"], contract["path"]
    _expect(isinstance(key, str) and bool(_IDENTIFIER.fullmatch(key)))
    _expect(method in {"GET", "POST", "PUT", "PATCH", "DELETE"})
    _expect(isinstance(path, str) and _path_valid(path))
    raw_fields = contract["fields"]
    _expect(isinstance(raw_fields, list) and len(raw_fields) <= 80)
    fields: list[Field] = []
    for raw in raw_fields:
        _expect(isinstance(raw, Mapping) and set(raw) == set(_field_dict(Field("x", "query"))))
        _expect(isinstance(raw["name"], str) and 1 <= len(raw["name"]) <= 128)
        _expect(raw["name"].lower() not in _RESTRICTED)
        _expect(raw["location"] in _LOCATIONS and raw["kind"] in _KINDS)
        if raw["location"] == "header":
            _expect(wire is not None and raw["kind"] == "string")
            try:
                public_wire.header_name(raw["name"])
            except public_wire.WireRejected as error:
                raise ContractError(str(error)) from None
        _expect(type(raw["required"]) is bool and type(raw["explode"]) is bool)
        _expect(isinstance(raw["style"], str) and len(raw["style"]) <= 16)
        _expect(isinstance(raw["enum"], list) and all(isinstance(x, str) for x in raw["enum"]))
        _expect(raw["maximum"] is None or type(raw["maximum"]) is int)
        _expect(raw["schema"] is None or isinstance(raw["schema"], Mapping))
        fields.append(
            Field(
                name=raw["name"],
                location=raw["location"],
                required=raw["required"],
                kind=raw["kind"],
                enum=tuple(raw["enum"]),
                maximum=raw["maximum"],
                schema=raw["schema"],
                style=raw["style"],
                explode=raw["explode"],
            )
        )
    for name in ("has_body", "body_required", "media_supported", "mutating"):
        _expect(type(contract[name]) is bool)
    supported = (
        public_wire.REQUEST_MEDIA
        if wire is not None
        else _SUPPORTED_BODY_TYPES | {"multipart/form-data"}
    )
    _expect(contract["request_content_type"] in supported)
    _expect(contract["request_schema"] is None or isinstance(contract["request_schema"], Mapping))
    kinds = public_wire.RESPONSE_KINDS if wire is not None else {"json", "pdf", "zip"}
    _expect(contract["response_kind"] in kinds)
    if wire is None:
        _expect(path.startswith("/v3/"))
    else:
        # New non-GET profiles are always conservative writes. The existing
        # packaged read-semantic POSTs remain compatible in the old profile.
        _expect(not wire.get("read_semantic_post", False))
        _expect(contract["mutating"] == (method != "GET"))
        _expect(method != "GET" or not contract["has_body"])
        _expect(not contract["has_body"] or contract["request_schema"] is not None)
        _expect(
            wire.get("download") is None or method == "GET" and contract["response_kind"] == "file"
        )
    for name in ("source", "family", "registry_version"):
        _expect(isinstance(contract[name], str) and len(contract[name]) <= 128)
    _expect(contract["family"] == "" or bool(_FAMILY.fullmatch(contract["family"])))
    permission = contract["permission"]
    _expect(permission is None or isinstance(permission, str) and _PERMISSION.fullmatch(permission))
    return Operation(
        key=key,
        method=method,
        path=path,
        fields=tuple(fields),
        has_body=contract["has_body"],
        source=contract["source"],
        enabled=True,
        request_schema=contract["request_schema"],
        request_content_type=contract["request_content_type"],
        body_required=contract["body_required"],
        media_supported=contract["media_supported"],
        mutating=contract["mutating"],
        response_kind=contract["response_kind"],
        family=contract["family"],
        permission=permission,
        wire=wire,
        rate_rules=contract.get("rate_rules"),
    )


def with_authorization(operation: Operation, *, family: str, permission: str) -> Operation:
    if not _FAMILY.fullmatch(family) or not _PERMISSION.fullmatch(permission):
        raise ContractError("WALMART_CONTRACT_INVALID")
    return replace(operation, family=family, permission=permission)


def _path_valid(path: str) -> bool:
    return bool(_PATH.fullmatch(path) and ".." not in path and "//" not in path)


def _resolve_local_refs(
    value: Any, document: Mapping[str, Any], stack: tuple[str, ...] = ()
) -> Any:
    """Resolve only local component references; reject external refs and cycles."""
    if isinstance(value, list):
        return [_resolve_local_refs(item, document, stack) for item in value]
    if not isinstance(value, dict):
        return value
    ref = value.get("$ref")
    if ref is not None:
        if not isinstance(ref, str) or not ref.startswith("#/components/") or ref in stack:
            raise ContractError("WALMART_SPEC_REFERENCE_UNSUPPORTED")
        current: Any = document
        try:
            for part in ref[2:].split("/"):
                current = current[part.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError):
            raise ContractError("WALMART_SPEC_REFERENCE_INVALID") from None
        if not isinstance(current, dict):
            raise ContractError("WALMART_SPEC_REFERENCE_INVALID")
        merged = dict(current)
        merged.update({key: child for key, child in value.items() if key != "$ref"})
        return _resolve_local_refs(merged, document, (*stack, ref))
    return {key: _resolve_local_refs(child, document, stack) for key, child in value.items()}


def _validate_schema(
    value: Any,
    schema: Mapping[str, Any],
    depth: int = 0,
    *,
    multiline: bool = False,
    binary_limit: int = public_wire.INLINE_BODY_MAX,
) -> Any:
    if depth > 24:
        raise ContractError("WALMART_SCHEMA_DEPTH_EXCEEDED")
    if schema.get("format") == "binary":
        try:
            public_wire.file_part(value, binary_limit)
        except public_wire.WireRejected as error:
            raise ContractError(str(error)) from None
        return value
    if value is None:
        if schema.get("nullable") is True or schema.get("type") == "null":
            return None
        raise ContractError("WALMART_FIELD_INVALID")
    for part in schema.get("allOf", []):
        if not isinstance(part, dict):
            raise ContractError("WALMART_SCHEMA_INVALID")
        _validate_schema(value, part, depth + 1, multiline=multiline, binary_limit=binary_limit)
    for key in ("oneOf", "anyOf"):
        if key not in schema:
            continue
        choices = schema[key]
        if not isinstance(choices, list):
            raise ContractError("WALMART_SCHEMA_INVALID")
        valid = 0
        for choice in choices:
            try:
                if isinstance(choice, dict):
                    _validate_schema(
                        value, choice, depth + 1, multiline=multiline, binary_limit=binary_limit
                    )
                    valid += 1
            except ContractError:
                pass
        if valid == 0 or key == "oneOf" and valid != 1:
            raise ContractError("WALMART_FIELD_INVALID")
    kind = schema.get("type")
    if isinstance(kind, list):
        for option in kind:
            try:
                _validate_schema(
                    value,
                    {**schema, "type": option},
                    depth + 1,
                    multiline=multiline,
                    binary_limit=binary_limit,
                )
                break
            except ContractError:
                continue
        else:
            raise ContractError("WALMART_FIELD_INVALID")
        return value
    if kind == "string":
        if not isinstance(value, str):
            raise ContractError("WALMART_FIELD_INVALID")
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get(
            "maxLength", 1_000_000
        ):
            raise ContractError("WALMART_FIELD_INVALID")
        if any(ord(char) < 32 and not (multiline and char in "\t\r\n") for char in value):
            raise ContractError("WALMART_FIELD_INVALID")
        pattern = schema.get("pattern")
        if pattern is not None and (
            not isinstance(pattern, str) or len(pattern) > 512 or not re.search(pattern, value)
        ):
            raise ContractError("WALMART_FIELD_INVALID")
        try:
            if schema.get("format") == "date":
                date.fromisoformat(value)
            elif schema.get("format") == "date-time":
                datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ContractError("WALMART_FIELD_INVALID") from None
    elif kind == "integer":
        if type(value) is not int:
            raise ContractError("WALMART_FIELD_INVALID")
    elif kind == "number":
        if type(value) not in {int, float} or (type(value) is float and not math.isfinite(value)):
            raise ContractError("WALMART_FIELD_INVALID")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ContractError("WALMART_FIELD_INVALID")
    elif kind == "array":
        if not isinstance(value, list):
            raise ContractError("WALMART_FIELD_INVALID")
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 10000):
            raise ContractError("WALMART_FIELD_INVALID")
        item_schema = schema.get("items", {})
        if not isinstance(item_schema, dict):
            raise ContractError("WALMART_SCHEMA_INVALID")
        for item in value:
            _validate_schema(
                item, item_schema, depth + 1, multiline=multiline, binary_limit=binary_limit
            )
    elif kind == "object" or kind is None and isinstance(value, dict):
        if not isinstance(value, dict):
            raise ContractError("WALMART_FIELD_INVALID")
        props, required = schema.get("properties", {}), schema.get("required", [])
        if not isinstance(props, dict) or not isinstance(required, list):
            raise ContractError("WALMART_SCHEMA_INVALID")
        if any(name not in value for name in required):
            raise ContractError("WALMART_BODY_REQUIRED_FIELD")
        if len(value) < schema.get("minProperties", 0) or len(value) > schema.get(
            "maxProperties", 10000
        ):
            raise ContractError("WALMART_FIELD_INVALID")
        extra = schema.get("additionalProperties", True)
        for name, child in value.items():
            child_schema = props.get(name)
            if child_schema is None:
                if extra is False:
                    raise ContractError("WALMART_BODY_FIELD_NOT_ALLOWED")
                if isinstance(extra, dict):
                    child_schema = extra
                else:
                    continue
            if not isinstance(child_schema, dict):
                raise ContractError("WALMART_SCHEMA_INVALID")
            _validate_schema(
                child, child_schema, depth + 1, multiline=multiline, binary_limit=binary_limit
            )
    elif kind not in {None, "null"}:
        raise ContractError("WALMART_SCHEMA_UNSUPPORTED")
    if "enum" in schema and value not in schema["enum"]:
        raise ContractError("WALMART_FIELD_INVALID")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ContractError("WALMART_FIELD_INVALID")
        if "maximum" in schema and value > schema["maximum"]:
            raise ContractError("WALMART_FIELD_INVALID")
    return value


def _validate_field(field: Field, value: Any) -> Any:
    if field.schema is not None:
        return _validate_schema(value, field.schema)
    schema: dict[str, Any] = {"type": field.kind}
    if field.enum:
        schema["enum"] = list(field.enum)
    if field.maximum is not None:
        schema["maximum"] = field.maximum
    return _validate_schema(value, schema)


def _validate_write_targets(key: str, params: Mapping[str, Any], body: dict[str, Any]) -> None:
    order_roots = {
        "order_ship": "orderShipment",
        "order_cancel": "orderCancellation",
        "order_refund": "orderRefund",
    }
    # Line schemas have been validated. A duplicated target can otherwise
    # charge the same order twice or send conflicting per-node quantities.
    if key in order_roots:
        order = body[order_roots[key]]
        if "purchaseOrderId" in order and order["purchaseOrderId"] != params["purchaseOrderId"]:
            raise ContractError("WALMART_ORDER_ID_MISMATCH")
        lines, identity = order["orderLines"]["orderLine"], "lineNumber"
    elif key == "return_refund":
        if "returnOrderId" in body and body["returnOrderId"] != params["returnOrderId"]:
            raise ContractError("WALMART_ORDER_ID_MISMATCH")
        lines, identity = body["refundLines"], "returnOrderLineNumber"
    elif key == "inventory_multinode_update":
        lines, identity = body["inventories"]["nodes"], "shipNode"
    else:
        return
    if len({str(line[identity]).strip() for line in lines}) != len(lines):
        raise ContractError("WALMART_DUPLICATE_WRITE_TARGET")


class ContractRegistry:
    def __init__(self, operations: tuple[Operation, ...]) -> None:
        self._operations: dict[str, Operation] = {}
        self._version: str | None = None
        for operation in operations:
            if (
                not _IDENTIFIER.fullmatch(operation.key)
                or operation.method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}
                or not _path_valid(operation.path)
                or operation.key in self._operations
            ):
                raise ContractError("WALMART_CONTRACT_INVALID")
            if operation.wire is not None:
                operation_from_contract(contract_dict(operation))
                if len({field.name.lower() for field in operation.fields}) != len(operation.fields):
                    raise ContractError("WALMART_CONTRACT_INVALID")
            elif not operation.path.startswith("/v3/"):
                raise ContractError("WALMART_CONTRACT_INVALID")
            path_names = set(_VAR.findall(operation.path))
            declared = {field.name for field in operation.fields if field.location == "path"}
            if path_names != declared:
                raise ContractError("WALMART_CONTRACT_INVALID")
            if len(operation.fields) != len(
                {(field.location, field.name) for field in operation.fields}
            ):
                raise ContractError("WALMART_CONTRACT_INVALID")
            self._operations[operation.key] = operation

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._operations))

    def version(self) -> str:
        """16 hex chars over every contract (sorted by key); changes whenever a contract does."""
        if self._version is None:
            digest = hashlib.sha256()
            for key in self.keys():
                digest.update(canonical_json(contract_dict(self._operations[key])))
                digest.update(b"\n")
            self._version = digest.hexdigest()[:16]
        return self._version

    def get(self, key: str) -> Operation:
        try:
            return self._operations[key]
        except KeyError:
            raise ContractError("WALMART_API_NOT_REGISTERED") from None

    def contract_for(self, key: str) -> dict[str, Any]:
        """The exact contract dict ``prepare`` attaches (and a signer may sign) for ``key``."""
        return contract_dict(self.get(key), registry_version=self.version())

    def prepare(
        self,
        key: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        allow_writes: bool = False,
    ) -> PreparedRequest:
        operation = self.get(key)
        if not operation.enabled:
            raise ContractError("WALMART_OPERATION_NOT_APPROVED")
        if not operation.media_supported:
            raise ContractError("WALMART_MEDIA_TYPE_UNSUPPORTED")
        if operation.is_write and not allow_writes:
            raise ContractError("WALMART_WRITE_NOT_AUTHORIZED")
        values = params if params is not None else {}
        if not isinstance(values, Mapping) or len(values) > 80:
            raise ContractError("WALMART_PARAMS_INVALID")
        known = {field.name: field for field in operation.fields}
        if any(not isinstance(name, str) or name not in known for name in values):
            raise ContractError("WALMART_PARAM_NOT_ALLOWED")
        if any(field.required and field.name not in values for field in operation.fields):
            raise ContractError("WALMART_PARAM_REQUIRED")
        if body is not None and not operation.has_body:
            raise ContractError("WALMART_BODY_NOT_ALLOWED")
        if operation.body_required and body is None:
            raise ContractError("WALMART_BODY_REQUIRED")
        if body is not None:
            if operation.wire is not None:
                large = operation.wire.get("large_transfer") is True
                envelope_limit = (
                    public_wire.MAX_STAGE_BYTES if large else public_wire.INLINE_EVENT_MAX
                )
                if operation.request_schema is None or len(canonical_json(body)) > envelope_limit:
                    raise ContractError("WALMART_BODY_INVALID")
                _validate_schema(
                    body,
                    operation.request_schema,
                    multiline=operation.request_content_type
                    in {"application/xml", "text/xml", "text/plain", "text/csv"},
                    binary_limit=(
                        public_wire.MAX_TRANSFER_BYTES if large else public_wire.INLINE_BODY_MAX
                    ),
                )
            elif (
                not isinstance(body, (dict, list, str))
                or len(json.dumps(body, ensure_ascii=False).encode()) > 2_000_000
            ):
                raise ContractError("WALMART_BODY_INVALID")
            if operation.wire is not None:
                pass  # Already validated; media and size checked after query resolution.
            elif operation.request_schema is not None:
                _validate_schema(body, operation.request_schema)
            elif operation.request_content_type in {
                "application/json",
                "application/x-www-form-urlencoded",
            } and not isinstance(body, (dict, list)):
                raise ContractError("WALMART_BODY_INVALID")
            elif operation.request_content_type in {
                "application/xml",
                "text/xml",
            } and not isinstance(body, str):
                raise ContractError("WALMART_BODY_INVALID")
        if (
            operation.wire is None
            and key == "inventory_update_single"
            and (not isinstance(body, dict) or body.get("sku") != values.get("sku"))
        ):
            raise ContractError("WALMART_INVENTORY_SKU_MISMATCH")
        if isinstance(body, dict):
            _validate_write_targets(key, values, body)
            if (
                key == "assortment_reject"
                and "OTHER_REASON" in body.get("rejectionCodes", [])
                and not body.get("customRejectionMessage", "").strip()
            ):
                raise ContractError("WALMART_BODY_REQUIRED_FIELD")
            if key == "label_create" and body.get("hazmat") and not body.get("hazmatConsent"):
                raise ContractError("WALMART_BODY_REQUIRED_FIELD")
            if key == "sem_campaign_recommendations":
                seen: set[str] = set()
                for entry in body.get("filters", []):
                    name = entry["field"]
                    if name in seen or any(
                        (
                            not re.fullmatch("[0-9]+", v)
                            if name == "campaignIds"
                            else v not in {"BUDGET", "BIDDING_STRATEGY"}
                        )
                        for v in entry["values"]
                    ):
                        raise ContractError("WALMART_FIELD_INVALID")
                    seen.add(name)
        if key == "report_item_performance_versions":
            if not isinstance(body, dict):
                raise ContractError("WALMART_BODY_INVALID")
            if values.get("reportVersion") == "v3":
                if "dateGranularity" not in body:
                    raise ContractError("WALMART_REPORT_GRANULARITY_INVALID")
                times: list[datetime] = []
                for field_name in ("dataStartTime", "dataEndTime"):
                    stamp = body.get(field_name)
                    if not isinstance(stamp, str) or not re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,6})?Z",
                        stamp,
                    ):
                        raise ContractError("WALMART_REPORT_DATE_INVALID")
                    try:
                        times.append(datetime.fromisoformat(stamp.replace("Z", "+00:00")))
                    except ValueError:
                        raise ContractError("WALMART_REPORT_DATE_INVALID") from None
                if not timedelta(0) <= times[1] - times[0] <= timedelta(days=730):
                    raise ContractError("WALMART_REPORT_WINDOW_INVALID")
            elif "dateGranularity" in body:
                raise ContractError("WALMART_REPORT_GRANULARITY_INVALID")
        if key == "items_search":
            count = sum(bool(values.get(k)) for k in ("asin", "gtin", "upc", "ean", "isbn"))
            if values.get("responseFormat") == "SPEC":
                if count != 1 or "query" in values:
                    raise ContractError("WALMART_FIELD_INVALID")
            elif "asin" in values or (not count and not values.get("query")):
                raise ContractError("WALMART_FIELD_INVALID")
        if isinstance(body, dict):
            if key == "items_spec" and (
                body.get("feedType") in {"MP_WFS_ITEM", "MP_ITEM", "MP_MAINTENANCE"}
                and not body.get("productTypes")
                or body.get("feedType") == "MP_VIRTUAL_PACK_BUNDLE"
                and "productTypes" in body
            ):
                raise ContractError("WALMART_FIELD_INVALID")
            if key in {"sem_campaign_create", "sem_campaign_update"}:
                meta = body.get("metadata", {})
                if not isinstance(meta, dict) or (not meta and not body.get("itemsOperations")):
                    raise ContractError("WALMART_BODY_REQUIRED_FIELD")
                if (
                    "dailyBudget" in meta
                    and "totalBudget" in meta
                    and meta["totalBudget"] < meta["dailyBudget"]
                ) or (
                    "startDate" in meta
                    and "endDate" in meta
                    and meta["endDate"] < meta["startDate"]
                ):
                    raise ContractError("WALMART_FIELD_INVALID")
        path = operation.path
        query: dict[str, Any] = {}
        headers: dict[str, str] = {}
        for name, raw in values.items():
            field = known[name]
            value = _validate_field(field, raw)
            if field.location == "path":
                if isinstance(value, (dict, list)):
                    raise ContractError("WALMART_PATH_PARAM_INVALID")
                path = path.replace("{" + name + "}", quote(str(value), safe=""))
            elif field.location == "query":
                if isinstance(value, list) and (field.style != "form" or not field.explode):
                    separators = {"form": ",", "spaceDelimited": " ", "pipeDelimited": "|"}
                    if operation.wire is None or field.style not in separators:
                        raise ContractError("WALMART_QUERY_SERIALIZATION_UNSUPPORTED")
                    query[name] = separators[field.style].join(str(item) for item in value)
                elif isinstance(value, dict) and operation.wire is not None:
                    if field.style != "deepObject":
                        raise ContractError("WALMART_QUERY_SERIALIZATION_UNSUPPORTED")
                    for child, item in value.items():
                        if not isinstance(child, str) or type(item) not in (str, int, float, bool):
                            raise ContractError("WALMART_QUERY_SERIALIZATION_UNSUPPORTED")
                        query[f"{name}[{child}]"] = item
                else:
                    query[name] = value
            elif field.location == "header":
                try:
                    header = public_wire.header_name(name)
                    if header in headers:
                        raise public_wire.WireRejected("WALMART_HEADER_INVALID")
                    headers[header] = public_wire.header_value(value)
                except public_wire.WireRejected as error:
                    raise ContractError(str(error)) from None
        if key == "sww_ship_on_date_get":
            try:
                datetime.strptime(query["estimatedShipDate"], "%m/%d/%Y")
            except (ValueError, KeyError, TypeError):
                raise ContractError("WALMART_FIELD_INVALID") from None
        if key in {"inbound_shipments", "inventory_log"}:
            start, end = (
                ("fromCreateDate", "toCreateDate")
                if key == "inbound_shipments"
                else ("startDate", "endDate")
            )
            if start in query and end in query:
                try:
                    if datetime.fromisoformat(
                        query[start].replace("Z", "+00:00")
                    ) > datetime.fromisoformat(query[end].replace("Z", "+00:00")):
                        raise ValueError
                except (ValueError, TypeError):
                    raise ContractError("WALMART_FIELD_INVALID") from None
        if operation.wire is not None:
            try:
                public_wire.validate_public_path(path)
                limit = public_wire.body_limit(operation.wire, query)
                public_wire.encode_body(body, operation.request_content_type, limit)
            except public_wire.WireRejected as error:
                raise ContractError(str(error)) from None
        elif _VAR.search(path) or not path.startswith("/v3/") or ".." in path or "//" in path:
            raise ContractError("WALMART_PATH_INVALID")
        return PreparedRequest(
            key=key,
            method=operation.method,
            path=path,
            query=query,
            body=body,
            is_write=operation.is_write,
            content_type=operation.request_content_type,
            response_kind=operation.response_kind,
            contract=self.contract_for(key),
            params=dict(values),
            headers=headers,
            wire=operation.wire,
        )

    @classmethod
    def from_openapi(
        cls, document: Mapping[str, Any], *, approved_keys: frozenset[str] = frozenset()
    ) -> ContractRegistry:
        """Import a reviewed OpenAPI 3.x snapshot; only approved operationIds execute."""
        if not isinstance(document, Mapping):
            raise ContractError("WALMART_CONTRACT_INVALID")
        version = document.get("openapi", "")
        if not isinstance(version, str) or not version.startswith("3."):
            raise ContractError("WALMART_SPEC_VERSION_UNSUPPORTED")
        paths = document.get("paths")
        if not isinstance(paths, dict) or len(paths) > 3000:
            raise ContractError("WALMART_CONTRACT_INVALID")
        operations: list[Operation] = []
        for path, raw_verbs in paths.items():
            if (
                not isinstance(path, str)
                or not _path_valid(path)
                or not isinstance(raw_verbs, dict)
            ):
                raise ContractError("WALMART_CONTRACT_INVALID")
            verbs = _resolve_local_refs(raw_verbs, document)
            base_params = verbs.get("parameters", [])
            if not isinstance(base_params, list):
                raise ContractError("WALMART_CONTRACT_INVALID")
            for method, endpoint in verbs.items():
                if method not in _HTTP_METHODS:
                    continue
                if not isinstance(endpoint, dict):
                    raise ContractError("WALMART_CONTRACT_INVALID")
                key = endpoint.get("operationId")
                if not isinstance(key, str) or not _IDENTIFIER.fullmatch(key):
                    raise ContractError("WALMART_CONTRACT_INVALID")
                wire = endpoint.get("x-szzsbj-wire")
                if wire is not None:
                    try:
                        public_wire.validate_profile(wire)
                    except public_wire.WireRejected as error:
                        raise ContractError(str(error)) from None
                params = [*base_params, *endpoint.get("parameters", [])]
                fields_by_name: dict[tuple[str, str], Field] = {}
                for raw_param in params:
                    param = _resolve_local_refs(raw_param, document)
                    if not isinstance(param, dict):
                        raise ContractError("WALMART_CONTRACT_INVALID")
                    name, location = param.get("name"), param.get("in")
                    if location == "header" and isinstance(name, str):
                        generated = public_wire.GENERATED_HEADERS | {"accept", "content-type"}
                        if wire is None or name.lower() in generated:
                            continue
                        try:
                            public_wire.header_name(name)
                        except public_wire.WireRejected as error:
                            raise ContractError(str(error)) from None
                    if not isinstance(name, str) or location not in _LOCATIONS:
                        raise ContractError("WALMART_CONTRACT_INVALID")
                    if name.lower() in _RESTRICTED:
                        raise ContractError("WALMART_CONTRACT_INVALID")
                    schema = _resolve_local_refs(param.get("schema", {"type": "string"}), document)
                    if not isinstance(schema, dict):
                        raise ContractError("WALMART_CONTRACT_INVALID")
                    kind = schema.get("type", "string")
                    if isinstance(kind, list):
                        kind = "union"
                    if kind not in {
                        "string",
                        "integer",
                        "number",
                        "boolean",
                        "array",
                        "object",
                        "null",
                        "union",
                    }:
                        raise ContractError("WALMART_SCHEMA_UNSUPPORTED")
                    style = param.get("style", "form")
                    explode = bool(param.get("explode", style == "form"))
                    fields_by_name[(name, location)] = Field(
                        name=name,
                        location=location,
                        required=bool(param.get("required", False) or location == "path"),
                        kind=kind,
                        enum=tuple(str(item) for item in schema.get("enum", [])),
                        maximum=schema.get("maximum"),
                        schema=schema,
                        style=style,
                        explode=explode,
                    )
                fields = tuple(fields_by_name.values())
                body = _resolve_local_refs(endpoint.get("requestBody"), document)
                has_body = body is not None
                body_required = (
                    bool(body.get("required", False)) if isinstance(body, dict) else False
                )
                body_schema: Mapping[str, Any] | None = None
                content_type = "application/json"
                media_supported = True
                if has_body:
                    if not isinstance(body, dict):
                        raise ContractError("WALMART_CONTRACT_INVALID")
                    content = body.get("content", {})
                    if not isinstance(content, dict) or not content:
                        media_supported = False
                    else:
                        candidates = (
                            "application/json",
                            "application/xml",
                            "text/xml",
                            "application/x-www-form-urlencoded",
                            "multipart/form-data",
                            "application/octet-stream",
                            "text/plain",
                            "text/csv",
                            "application/zip",
                        )
                        content_type = next(
                            (item for item in candidates if item in content), next(iter(content))
                        )
                        media_supported = content_type in (
                            public_wire.REQUEST_MEDIA if wire is not None else _SUPPORTED_BODY_TYPES
                        )
                        media = content.get(content_type)
                        if isinstance(media, dict) and media.get("schema") is not None:
                            schema = _resolve_local_refs(media["schema"], document)
                            if not isinstance(schema, dict):
                                raise ContractError("WALMART_CONTRACT_INVALID")
                            body_schema = schema
                operations.append(
                    Operation(
                        key=key,
                        method=method.upper(),
                        path=path,
                        fields=fields,
                        has_body=has_body,
                        source="imported-openapi-3",
                        enabled=key in approved_keys,
                        request_schema=body_schema,
                        request_content_type=content_type,
                        body_required=body_required,
                        media_supported=media_supported,
                        mutating=None,
                        response_kind=endpoint.get("x-szzsbj-response-kind", "json"),
                        wire=wire,
                    )
                )
        if approved_keys.difference({operation.key for operation in operations}):
            raise ContractError("WALMART_APPROVED_OPERATION_UNKNOWN")
        return cls(tuple(operations))
