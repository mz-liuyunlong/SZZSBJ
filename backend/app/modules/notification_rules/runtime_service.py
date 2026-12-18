"""A single-account purchase-plan alert with durable, bounded delivery."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.core.api import ApiError
from app.core.config import AppEnvironment, get_settings
from app.db.session import get_session_factory
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService

from .engine import RuleSpec, evaluate
from .runtime_repository import RuntimeRepository
from .runtime_schemas import DeliveryRead, PilotRead

FACTS = {"job_type": "purchasePlanList"}
TEST_MESSAGE = "SZZSBJ 通知链路验收"
FAILURE_MESSAGE = "SZZSBJ 领星采购计划同步失败，请到任务中心查看运行记录。"
ATTEMPT_LIMIT = 3
# Even if an HTTP success is followed by a DB rollback, we only retry with the same
# provider key in a short window from enqueue. Stale jobs require operator review.
DELIVERY_WINDOW = timedelta(minutes=30)


@dataclass(frozen=True)
class PilotConfig:
    config_id: UUID
    chat_id: str


def configured_pilot() -> PilotConfig | None:
    if os.getenv("SZZSBJ_NOTIFICATION_PILOT_ENABLED") != "true":
        return None
    settings = get_settings()
    if (
        settings.app_env not in {AppEnvironment.DEV, AppEnvironment.STAGING, AppEnvironment.TEST}
        or not settings.feishu_app_id
        or not settings.feishu_app_secret
        or settings.feishu_base_url.rstrip("/") != "https://open.feishu.cn"
    ):
        return None
    chat_id = os.getenv("SZZSBJ_NOTIFICATION_PILOT_CHAT_ID", "")
    if not re.fullmatch(r"oc_[0-9a-f]{32}", chat_id):
        return None
    try:
        return PilotConfig(UUID(os.environ["SZZSBJ_NOTIFICATION_PILOT_CONFIG_ID"]), chat_id)
    except (KeyError, ValueError):
        return None


def require_config() -> PilotConfig:
    config = configured_pilot()
    if config is None:
        raise ApiError(code="NOTIFICATION_PILOT_DISABLED", status_code=409)
    return config


def active_for(row: Mapping[str, Any] | None, config: PilotConfig) -> bool:
    return bool(
        row
        and row["paused_at"] is None
        and row["config_id"] == config.config_id
        and row["chat_id"] == config.chat_id
    )


def read_pilot(config: PilotConfig | None, row: Mapping[str, Any] | None) -> PilotRead:
    if row is not None and row["paused_at"] is None:
        return PilotRead(
            configured=config is not None,
            rule_id=row["rule_id"],
            rule_version=row["rule_version"],
            activated_at=row["activated_at"],
        )
    return PilotRead(configured=config is not None)


def validate_rule(rule: RuleSpec, chat_id: str) -> None:
    policy = rule.policy
    recipients = rule.recipients
    conditions = [condition for group in rule.condition.groups for condition in group.conditions]
    if (
        rule.event_key != "sync_failed"
        or any(condition.field not in FACTS for condition in conditions)
        or any(key not in FACTS for key, values in rule.scope.items() if values)
        or recipients.group_ids != [chat_id]
        or recipients.people_ids
        or recipients.dynamic_roles
        or recipients.group_mention
        or rule.branches
        or rule.recovery_condition
        or policy.mode != "immediate"
        or policy.trigger != "on_enter"
        or policy.debounce_samples != 1
        or policy.escalation_minutes
        or policy.quiet_from
        or policy.send_recovery
    ):
        raise ApiError(code="NOTIFICATION_PILOT_RULE_UNSUPPORTED", status_code=422)
    if not matches_rule(rule):
        raise ApiError(code="NOTIFICATION_PILOT_RULE_NO_MATCH", status_code=422)


def matches_rule(rule: RuleSpec) -> bool:
    return all(
        not values or FACTS.get(field) in values for field, values in rule.scope.items()
    ) and (evaluate(rule.condition, FACTS)[0] == "match")


def bind_pilot(
    repo: RuntimeRepository,
    config: PilotConfig,
    *,
    rule_id: UUID,
    version: int,
    rule: RuleSpec,
    actor: str,
) -> PilotRead:
    validate_rule(rule, config.chat_id)
    if not repo.allowed_config(config.config_id):
        raise ApiError(code="NOTIFICATION_PILOT_SOURCE_NOT_APPROVED", status_code=409)
    current = repo.pilot()
    if current and current["paused_at"] is None:
        if (
            active_for(current, config)
            and current["rule_id"] == rule_id
            and current["rule_version"] == version
        ):
            return read_pilot(config, current)
        raise ApiError(code="NOTIFICATION_PILOT_PAUSE_FIRST", status_code=409)
    row = repo.activate(
        rule_id=rule_id,
        version=version,
        snapshot=rule.model_dump(mode="json"),
        config_id=config.config_id,
        chat_id=config.chat_id,
        actor=actor,
    )
    return read_pilot(config, row)


def queue_test(
    repo: RuntimeRepository, config: PilotConfig, request_id: UUID, actor: str, now: datetime
) -> DeliveryRead:
    key = f"test:{request_id}"
    existing = repo.by_key(key)
    if existing is not None:
        if existing["chat_id"] != config.chat_id:
            raise ApiError(code="NOTIFICATION_TEST_TARGET_CHANGED", status_code=409)
        return DeliveryRead.model_validate(existing)
    count, latest = repo.rate_counts(
        chat_id=config.chat_id, kind="test", since=now - timedelta(days=1)
    )
    if count >= 3 or (latest and now - latest < timedelta(minutes=1)):
        raise ApiError(code="NOTIFICATION_TEST_RATE_LIMIT", status_code=429)
    return DeliveryRead.model_validate(
        repo.record(key=key, chat_id=config.chat_id, actor=actor, now=now, status="queued")
    )


def collect(repo: RuntimeRepository, config: PilotConfig, now: datetime) -> None:
    row = repo.pilot()
    if row is None or not active_for(row, config):
        return
    rule = RuleSpec.model_validate(row["rule_snapshot"])
    policy = rule.policy
    local = now.astimezone(ZoneInfo(policy.timezone))
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    since = min(day_start, now - timedelta(minutes=policy.cooldown_minutes))
    count, latest = repo.rate_counts(chat_id=config.chat_id, kind="run", since=day_start)
    if since < day_start:
        _, latest = repo.rate_counts(chat_id=config.chat_id, kind="run", since=since)
    for run_id in repo.failed_runs(
        config_id=config.config_id, activated_at=row["activated_at"], now=now, limit=50
    ):
        reason = None
        if not matches_rule(rule):
            reason = "RULE_NO_MATCH"
        elif count >= policy.daily_limit:
            reason = "DAILY_LIMIT"
        elif latest and now - latest < timedelta(minutes=policy.cooldown_minutes):
            reason = "COOLDOWN"
        repo.record(
            key=f"run:{run_id}",
            run_id=run_id,
            pilot=row,
            chat_id=config.chat_id,
            actor="system:notification_worker",
            now=now,
            status="skipped" if reason else "queued",
            reason=reason,
        )
        if not reason:
            count += 1
            latest = now


def deliver_one(
    repo: RuntimeRepository, config: PilotConfig, sender: FeishuService, now: datetime
) -> bool:
    row = repo.due(now)
    if row is None:
        return False
    ident = row["id"]
    pilot = repo.pilot() if row["activation_id"] else None
    if row["chat_id"] != config.chat_id or (
        row["activation_id"] is not None
        and (
            pilot is None
            or not active_for(pilot, config)
            or pilot["activation_id"] != row["activation_id"]
        )
    ):
        repo.update_delivery(
            ident,
            status="unknown" if row["reason"] == "FEISHU_RESPONSE_UNKNOWN" else "blocked",
            reason="PILOT_PAUSED_OR_CHANGED",
            attempts=row["attempts"],
            attempted_at=row["last_attempt_at"],
        )
        return True

    if now >= row["created_at"] + DELIVERY_WINDOW:
        # A worker may have submitted before its transaction rolled back. At expiry
        # there is no trustworthy result even when the committed attempt count is zero.
        repo.update_delivery(
            ident,
            status="unknown",
            reason="DELIVERY_WINDOW_EXPIRED",
            attempts=row["attempts"],
            attempted_at=row["last_attempt_at"],
        )
        return True

    attempts = row["attempts"] + 1
    try:
        message = FAILURE_MESSAGE if row["source_run_id"] else TEST_MESSAGE
        result = sender.send_group_text(chat_id=config.chat_id, message=message, delivery_id=ident)
    except (FeishuDeliveryError, TimeoutError) as exc:
        http_status = exc.http_status if isinstance(exc, FeishuDeliveryError) else None
        provider_code = exc.provider_code if isinstance(exc, FeishuDeliveryError) else None
        inconclusive = (
            isinstance(exc, TimeoutError)
            or (
                isinstance(exc, FeishuDeliveryError)
                and exc.reason_code in {"network_error", "invalid_json", "missing_message_id"}
            )
            or (http_status is not None and http_status >= 500)
        )
        throttled = http_status == 429 or provider_code in {99991400, 230020}
        uncertain_outcome = inconclusive or row["reason"] == "FEISHU_RESPONSE_UNKNOWN"
        if (inconclusive or throttled) and attempts < ATTEMPT_LIMIT:
            reason = "FEISHU_RESPONSE_UNKNOWN" if uncertain_outcome else "FEISHU_RATE_LIMIT"
            repo.update_delivery(
                ident,
                status="retry",
                reason=reason,
                attempts=attempts,
                attempted_at=now,
                next_at=now + timedelta(minutes=2**attempts),
            )
        else:
            reason = "FEISHU_RESPONSE_UNKNOWN" if uncertain_outcome else "FEISHU_REJECTED"
            repo.update_delivery(
                ident,
                status="unknown" if uncertain_outcome else "failed",
                reason=reason,
                attempts=attempts,
                attempted_at=now,
            )
    else:
        repo.update_delivery(
            ident,
            status="sent",
            reason=None,
            attempts=attempts,
            attempted_at=now,
            message_id=result,
        )
    return True


def pilot_sender() -> FeishuService:
    # The approved group pilot has its own switch, independent of IAM notifications.
    settings = get_settings()
    secret = settings.feishu_app_secret
    return FeishuService(
        enabled=True,
        base_url=settings.feishu_base_url,
        app_id=settings.feishu_app_id,
        app_secret=secret.get_secret_value() if secret else None,
        timeout_seconds=settings.feishu_request_timeout_ms / 1000,
    )


def run_pilot_tick() -> None:
    config = configured_pilot()
    if config is None:
        return
    factory = get_session_factory()
    with factory.begin() as session:
        repo = RuntimeRepository(session)
        repo.lock()
        collect(repo, config, datetime.now(UTC))
    sender = pilot_sender()
    for _ in range(10):
        with factory.begin() as session:
            repo = RuntimeRepository(session)
            repo.lock()
            if not deliver_one(repo, config, sender, datetime.now(UTC)):
                break
