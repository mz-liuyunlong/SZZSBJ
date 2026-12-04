"""Rule configuration syntax, without publication authority or runtime effects."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, JsonValue, field_validator, model_validator

from app.modules.automation.contracts import (
    ContractError,
    ContractModel,
    ExtensionRef,
    StableKey,
    canonical_json,
    config_hash,
)
from app.modules.automation.expressions import (
    Expr,
    LiteralExpr,
    LogicExpr,
    VersionedRef,
    parse_expression,
)

Nonempty = Annotated[str, Field(min_length=1, max_length=256)]
Positive = Annotated[int, Field(gt=0)]
Seconds = Annotated[int, Field(gt=0, le=31_536_000)]
KeyList = Annotated[list[StableKey], Field(min_length=1, max_length=100)]
IDList = Annotated[list[Nonempty], Field(min_length=1, max_length=100)]
LocalTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


def unique(values: list[str]) -> None:
    if len(set(values)) != len(values) or any(not value.strip() for value in values):
        raise ValueError("DUPLICATE_OR_EMPTY_REFERENCE")


def timezone_name(value: str | None) -> str | None:
    if value is not None:
        if len(value) > 128 or value.startswith(("/", ".")) or ".." in value.split("/"):
            raise ValueError("INVALID_TIMEZONE")
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("INVALID_TIMEZONE") from exc
    return value


def checked_condition(value: JsonValue, *, scope: bool = False) -> JsonValue:
    """Preflight size/depth before Pydantic recursively materializes the tree."""
    root = parse_expression(value, scope_filter=scope)
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, LiteralExpr) and node.type != "boolean":
            raise ValueError("BOOLEAN_CONDITION_REQUIRED")
        if isinstance(node, LogicExpr):
            pending.extend(node.args)
    return value


class Scope(ContractModel):
    mode: Literal["dynamic", "fixed"]
    max_grant_ref: Nonempty
    filter: Expr
    fixed_ids: IDList | None = None
    excluded_ids: list[Nonempty] = Field(default_factory=list, max_length=100)

    @field_validator("filter", mode="before")
    @classmethod
    def validate_filter(cls, value: JsonValue) -> JsonValue:
        return checked_condition(value, scope=True)

    @model_validator(mode="after")
    def validate_scope(self) -> Scope:
        if not self.max_grant_ref.strip() or (self.mode == "fixed") != (self.fixed_ids is not None):
            raise ValueError("INVALID_SCOPE")
        unique(self.excluded_ids)
        if self.fixed_ids is not None:
            unique(self.fixed_ids)
        return self


class Trigger(ContractModel):
    key: StableKey
    type: StableKey
    source_ref: VersionedRef | None = None
    event_key: StableKey | None = None
    field_ids: KeyList | None = None
    from_value: JsonValue = None
    to_value: JsonValue = None
    cron: Nonempty | None = None
    interval_seconds: Seconds | None = None
    timezone: Nonempty | None = None
    check_interval_seconds: Seconds | None = None
    time_basis: StableKey | None = None
    field_id: StableKey | None = None
    freshness_ref: StableKey | None = None
    parameters: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_trigger(self) -> Trigger:
        event_types = {
            "data_published",
            "task_completed",
            "record_created",
            "state_changed",
            "field_changed",
            "registered_external_event",
        }
        timezone_name(self.timezone)
        if self.type == "schedule":
            if not self.timezone or (self.cron is None) == (self.interval_seconds is None):
                raise ValueError("SCHEDULE_REQUIRES_TIMEZONE_AND_ONE_PERIOD")
            if self.cron is not None and len(self.cron.split()) != 5:
                raise ValueError("INVALID_CRON_SHAPE")
        elif self.type in event_types:
            if self.event_key is None:
                raise ValueError("EVENT_KEY_REQUIRED")
            if self.type in {"field_changed", "state_changed"} and self.field_ids is None:
                raise ValueError("CHANGED_FIELDS_REQUIRED")
        elif self.type in {"deadline", "sustained", "stale"}:
            if not self.check_interval_seconds or not self.time_basis:
                raise ValueError("TEMPORAL_CHECK_REQUIRED")
            if self.type == "stale" and self.freshness_ref is None:
                raise ValueError("FRESHNESS_REF_REQUIRED")
            if self.type != "stale" and self.field_id is None:
                raise ValueError("TIME_FIELD_REQUIRED")
        # Unknown trigger types are extension candidates, never executable by this contract.
        if self.field_ids is not None:
            unique(self.field_ids)
        return self


class Recipient(ContractModel):
    kind: StableKey
    employee_ids: IDList | None = None
    department_ids: IDList | None = None
    role_ids: IDList | None = None
    group_refs: list[GroupRef] | None = Field(default=None, min_length=1, max_length=100)
    key: StableKey | None = None
    source_ref: VersionedRef | None = None
    base: Recipient | None = None
    items: list[Recipient] | None = Field(default=None, min_length=1, max_length=16)
    missing: Literal["block", "skip"] = "block"
    multiple: Literal["all", "block"] = "all"
    parameters: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_shape(self) -> Recipient:
        required = {
            "employee_ids": "employee_ids",
            "department_ids": "department_ids",
            "role_ids": "role_ids",
            "group_refs": "group_refs",
            "dynamic_role": "key",
            "supervisor_of": "base",
            "union": "items",
        }.get(self.kind)
        fields = (
            "employee_ids",
            "department_ids",
            "role_ids",
            "group_refs",
            "key",
            "base",
            "items",
        )
        supplied = {key for key in fields if getattr(self, key) is not None}
        if required is not None and supplied != {required}:
            raise ValueError("INVALID_RECIPIENT_SHAPE")
        if required is not None and self.source_ref is not None and self.kind != "dynamic_role":
            raise ValueError("UNEXPECTED_SOURCE_REF")
        for values in (self.employee_ids, self.department_ids, self.role_ids):
            if values is not None:
                unique(values)
        return self


class GroupRef(ContractModel):
    channel_key: StableKey
    app_scope_ref: Nonempty
    group_ref: Nonempty


Recipient.model_rebuild()


class QuietHours(ContractModel):
    start: LocalTime
    end: LocalTime
    timezone: Nonempty

    @field_validator("timezone")
    @classmethod
    def validate_zone(cls, value: str) -> str:
        timezone_name(value)
        return value


class Delivery(ContractModel):
    mode: Literal["immediate", "daily", "weekly", "fixed", "aggregate", "delay"]
    timezone: Nonempty | None = None
    local_time: LocalTime | None = None
    weekday: Annotated[int, Field(ge=0, le=6)] | None = None
    at: Nonempty | None = None
    window_minutes: Annotated[int, Field(ge=1, le=1440)] | None = None
    delay_seconds: Seconds | None = None
    quiet_hours: QuietHours | None = None
    cooldown_seconds: Annotated[int, Field(ge=0, le=31_536_000)] = 3600
    daily_limit: Annotated[int, Field(ge=1, le=10_000)] = 100
    max_attempts: Annotated[int, Field(ge=1, le=10)] = 3
    expires_after_seconds: Seconds | None = None
    overflow: Literal["defer", "block"] = "defer"

    @model_validator(mode="after")
    def validate_schedule(self) -> Delivery:
        timezone_name(self.timezone)
        if self.mode in {"daily", "weekly"} and (not self.timezone or not self.local_time):
            raise ValueError("DELIVERY_TIME_REQUIRED")
        if self.mode == "weekly" and self.weekday is None:
            raise ValueError("WEEKDAY_REQUIRED")
        if self.mode == "fixed" and (
            not self.at or datetime.fromisoformat(self.at).utcoffset() is None
        ):
            raise ValueError("OFFSET_TIMESTAMP_REQUIRED")
        if self.mode == "aggregate" and self.window_minutes is None:
            raise ValueError("WINDOW_REQUIRED")
        if self.mode == "delay" and self.delay_seconds is None:
            raise ValueError("DELAY_REQUIRED")
        return self


class Action(ContractModel):
    key: StableKey
    type: StableKey
    recipient: Recipient
    channels: KeyList
    template: VersionedRef
    delivery: Delivery
    channel_policy: Literal["all", "preferred", "fallback"] = "all"
    group_by: list[StableKey] = Field(default_factory=list, max_length=16)
    parameters: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_action(self) -> Action:
        unique(self.channels)
        unique(self.group_by)
        if self.parameters.get("phase", "enter") not in (
            "enter",
            "repeat",
            "escalation",
            "recovery",
        ):
            raise ValueError("INVALID_ACTION_PHASE")
        return self


class Branch(ContractModel):
    key: StableKey
    priority: int
    when: Expr
    actions: list[Action] = Field(min_length=1, max_length=16)

    @field_validator("when", mode="before")
    @classmethod
    def validate_when(cls, value: JsonValue) -> JsonValue:
        return checked_condition(value)


class Debounce(ContractModel):
    samples: Annotated[int, Field(ge=1, le=100)] | None = None
    duration_seconds: Seconds | None = None

    @model_validator(mode="after")
    def validate_debounce(self) -> Debounce:
        if (self.samples is None) == (self.duration_seconds is None):
            raise ValueError("DEBOUNCE_REQUIRES_ONE_MODE")
        return self


class Repeat(ContractModel):
    interval_hours: Annotated[int, Field(ge=1, le=8760)]
    action_keys: KeyList


class Escalation(ContractModel):
    after_hours: Annotated[int, Field(ge=1, le=8760)]
    action_key: StableKey


class Episode(ContractModel):
    mode: Literal["on_enter", "once_per_event"] = "on_enter"
    initial: Literal["baseline_silent", "notify_current"] = "baseline_silent"
    debounce: Debounce = Field(default_factory=lambda: Debounce(samples=1))
    repeat: Repeat | None = None
    escalation: list[Escalation] = Field(default_factory=list, max_length=16)
    recovery: bool = False
    recovery_action_keys: list[StableKey] = Field(default_factory=list, max_length=16)
    ack_stops_repeat: bool = False


class RuleSpec(ContractModel):
    schema_version: Literal[1]
    root_source: VersionedRef
    scope: Scope
    triggers: list[Trigger] = Field(min_length=1, max_length=16)
    detection_grain: KeyList
    condition: Expr
    branches: list[Branch] = Field(min_length=1, max_length=16)
    name: Annotated[str, Field(min_length=2, max_length=120)] | None = None
    branch_mode: Literal["first_match", "all_match"] = "first_match"
    episode: Episode = Field(default_factory=Episode)
    recovery_condition: Expr | None = None
    extension_refs: list[ExtensionRef] = Field(default_factory=list, max_length=100)

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_schema_version(cls, value: JsonValue) -> JsonValue:
        if type(value) is not int or value != 1:
            raise ValueError("UNSUPPORTED_SCHEMA_VERSION")
        return value

    @field_validator("condition", "recovery_condition", mode="before")
    @classmethod
    def validate_condition(cls, value: JsonValue) -> JsonValue:
        return checked_condition(value) if value is not None else value

    @model_validator(mode="after")
    def validate_references(self) -> RuleSpec:
        unique([trigger.key for trigger in self.triggers])
        unique(self.detection_grain)
        unique([branch.key for branch in self.branches])
        actions = [action for branch in self.branches for action in branch.actions]
        unique([action.key for action in actions])
        if len(actions) > 16:
            raise ValueError("ACTION_LIMIT")
        phase = {action.key: action.parameters.get("phase", "enter") for action in actions}
        escalation_keys = [entry.action_key for entry in self.episode.escalation]
        unique(escalation_keys)
        unique(self.episode.recovery_action_keys)
        if self.episode.repeat:
            unique(self.episode.repeat.action_keys)
            if any(
                phase.get(key) not in ("enter", "repeat") for key in self.episode.repeat.action_keys
            ):
                raise ValueError("INVALID_REPEAT_REFERENCE")
        if any(phase.get(key) != "escalation" for key in escalation_keys):
            raise ValueError("INVALID_ESCALATION_REFERENCE")
        if any(phase.get(key) != "recovery" for key in self.episode.recovery_action_keys):
            raise ValueError("INVALID_RECOVERY_REFERENCE")
        if (
            self.episode.recovery_action_keys or self.recovery_condition
        ) and not self.episode.recovery:
            raise ValueError("RECOVERY_NOT_ENABLED")
        referenced = {
            "escalation": set(escalation_keys),
            "recovery": set(self.episode.recovery_action_keys),
            "repeat": set(self.episode.repeat.action_keys) if self.episode.repeat else set(),
        }
        for key, action_phase in phase.items():
            if action_phase != "enter" and key not in referenced[action_phase]:
                raise ValueError("UNREFERENCED_PHASE_ACTION")
        if self.episode.mode == "once_per_event" and (
            self.episode.repeat or self.episode.escalation or self.episode.recovery
        ):
            raise ValueError("EVENT_EPISODE_POLICY_CONFLICT")
        refs = [(ref.kind, ref.key, ref.version) for ref in self.extension_refs]
        if len(set(refs)) != len(refs):
            raise ValueError("DUPLICATE_EXTENSION_REF")
        return self


def parse_rule(value: JsonValue) -> RuleSpec:
    """Structural validation; never authorizes publication or any external action."""
    canonical_json(value)
    if not isinstance(value, dict):
        raise ContractError("RULE_OBJECT_REQUIRED")
    return RuleSpec.model_validate(value)


def rule_hash(value: JsonValue) -> str:
    """Hash normalized structural defaults; compiled dependency lock is separate."""
    return config_hash(parse_rule(value).model_dump(mode="json", exclude_none=True))
