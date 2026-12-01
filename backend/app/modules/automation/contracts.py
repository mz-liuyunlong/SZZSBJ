"""Versioned extension contract and deterministic configuration identity."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

MAX_CONFIG_BYTES = 256 * 1024
MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 20_000

StableKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")]
Version = Annotated[int, Field(gt=0)]
ExtensionKind = Literal[
    "source",
    "field_projection",
    "relation",
    "metric",
    "function",
    "trigger",
    "recipient_resolver",
    "action",
    "channel",
    "template_component",
]


class ContractError(ValueError):
    """Invalid or unsupported configuration, safe to reject before publication."""


def canonical_json(value: JsonValue) -> bytes:
    """Hash only bounded JSON; exact decimals use strings, never binary floats."""
    stack = [(value, 0)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if depth > MAX_JSON_DEPTH or nodes > MAX_JSON_NODES:
            raise ContractError("CONFIG_COMPLEXITY_LIMIT")
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                raise ContractError("INVALID_JSON_KEY")
            if len(item) > MAX_JSON_NODES - nodes:
                raise ContractError("CONFIG_COMPLEXITY_LIMIT")
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            if len(item) > MAX_JSON_NODES - nodes:
                raise ContractError("CONFIG_COMPLEXITY_LIMIT")
            stack.extend((child, depth + 1) for child in item)
        elif item is not None and type(item) not in (bool, int, str):
            raise ContractError("UNSUPPORTED_JSON_VALUE")
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (ValueError, UnicodeError, OverflowError) as exc:
        raise ContractError("INVALID_JSON_VALUE") from exc
    if len(encoded) > MAX_CONFIG_BYTES:
        raise ContractError("CONFIG_SIZE_LIMIT")
    return encoded


def config_hash(value: JsonValue) -> str:
    """Stable SHA-256 identity; preserve semantically ordered arrays."""
    return hashlib.sha256(canonical_json(value)).hexdigest()


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ExtensionRef(ContractModel):
    kind: ExtensionKind
    key: StableKey
    version: Version


class ExtensionDescriptor(ExtensionRef):
    schema_version: Literal[1]
    owner_ref: Annotated[str, Field(min_length=1, max_length=256)]
    approval_ref: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    config_schema: dict[str, JsonValue]
    input_contract: dict[str, JsonValue]
    output_contract: dict[str, JsonValue]
    capabilities: list[StableKey] = Field(default_factory=list, max_length=64)
    permission_refs: list[str] = Field(default_factory=list, max_length=64)
    limits: dict[str, JsonValue] = Field(default_factory=dict)
    compatibility: Literal["compatible", "breaking"]
    implementation_ref: StableKey
    lifecycle: Literal["candidate", "approved", "deprecated", "blocked"] = "candidate"

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_schema_version(cls, value: JsonValue) -> JsonValue:
        if type(value) is not int or value != 1:
            raise ValueError("UNSUPPORTED_SCHEMA_VERSION")
        return value

    @model_validator(mode="after")
    def validate_descriptor(self) -> ExtensionDescriptor:
        if not self.owner_ref.strip():
            raise ValueError("OWNER_REQUIRED")
        if self.lifecycle == "approved" and (
            not self.approval_ref or not self.approval_ref.strip()
        ):
            raise ValueError("APPROVAL_REQUIRED")
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("DUPLICATE_CAPABILITY")
        if len(set(self.permission_refs)) != len(self.permission_refs):
            raise ValueError("DUPLICATE_PERMISSION")
        if any(not key.strip() for key in self.permission_refs):
            raise ValueError("INVALID_PERMISSION")
        canonical_json(self.model_dump(mode="json"))
        return self
