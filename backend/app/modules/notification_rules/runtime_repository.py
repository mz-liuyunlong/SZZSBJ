"""Persistence for scoped notification activation, matching, and delivery."""

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session


class RuntimeRepository:
    def __init__(self, session: Session):
        self.session = session

    def lock(self) -> None:
        # Serialize pilot configuration, cooldown decisions, and send attempts across workers.
        self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('szzsbj.notification.pilot.v1'))")
        )

    def pilot(self) -> Mapping[str, Any] | None:
        return (
            self.session.execute(text("SELECT * FROM ops_notification_pilot WHERE slot"))
            .mappings()
            .first()
        )

    def allowed_config(self, ident: UUID) -> bool:
        return self.session.execute(
            text("""SELECT EXISTS (
                SELECT 1 FROM gov_integration_sync_configs c JOIN gov_integration_interfaces i
                ON i.id = c.interface_id WHERE c.id=:id AND c.source_account_ref='primary'
                AND i.provider='lingxing' AND i.interface_key='purchasePlanList'
            )"""),
            {"id": ident},
        ).scalar_one()

    def activate(
        self,
        *,
        rule_id: UUID,
        version: int,
        snapshot: dict[str, Any],
        config_id: UUID,
        chat_id: str,
        actor: str,
    ) -> Mapping[str, Any]:
        return (
            self.session.execute(
                text("""INSERT INTO ops_notification_pilot
                (slot, activation_id, rule_id, rule_version, rule_snapshot, config_id, chat_id,
                 activated_at, activated_by)
                VALUES (true, :activation, :rule, :version, CAST(:snapshot AS json),
                        :config, :chat, now(), :actor)
                ON CONFLICT (slot) DO UPDATE SET activation_id=EXCLUDED.activation_id,
                    rule_id=EXCLUDED.rule_id, rule_version=EXCLUDED.rule_version,
                    rule_snapshot=EXCLUDED.rule_snapshot, config_id=EXCLUDED.config_id,
                    chat_id=EXCLUDED.chat_id, activated_at=EXCLUDED.activated_at,
                    activated_by=EXCLUDED.activated_by, paused_at=NULL, paused_by=NULL
                RETURNING *"""),
                {
                    "activation": uuid4(),
                    "rule": rule_id,
                    "version": version,
                    "snapshot": json.dumps(snapshot),
                    "config": config_id,
                    "chat": chat_id,
                    "actor": actor,
                },
            )
            .mappings()
            .one()
        )

    def pause(self, actor: str) -> None:
        self.session.execute(
            text(
                "UPDATE ops_notification_pilot SET paused_at=now(), paused_by=:actor "
                "WHERE slot AND paused_at IS NULL"
            ),
            {"actor": actor},
        )

    def failed_runs(
        self, *, config_id: UUID, activated_at: datetime, now: datetime, limit: int
    ) -> list[UUID]:
        # A durable decision per run handles late commits without a cursor skipping earlier rows.
        return list(
            self.session.execute(
                text("""SELECT r.id FROM gov_integration_sync_runs r
                WHERE r.config_id=:config AND r.provider='lingxing'
                  AND r.interface_key='purchasePlanList' AND r.source_account_ref='primary'
                  AND r.status='failed' AND r.finished_at BETWEEN :activated_at AND :now
                  AND NOT EXISTS (
                    SELECT 1 FROM ops_notification_deliveries d
                    WHERE d.source_key = 'run:' || CAST(r.id AS text)
                  )
                ORDER BY r.finished_at, r.id LIMIT :limit"""),
                {"config": config_id, "activated_at": activated_at, "now": now, "limit": limit},
            ).scalars()
        )

    def rate_counts(
        self, *, chat_id: str, kind: str, since: datetime
    ) -> tuple[int, datetime | None]:
        row = self.session.execute(
            text("""SELECT count(*) AS total, max(created_at) AS latest
                FROM ops_notification_deliveries
                WHERE chat_id=:chat AND source_key LIKE :prefix
                    AND created_at>=:since AND status NOT IN ('skipped','blocked')"""),
            {"chat": chat_id, "prefix": f"{kind}:%", "since": since},
        ).one()
        return int(row.total), row.latest

    def by_key(self, key: str) -> Mapping[str, Any] | None:
        return (
            self.session.execute(
                text("SELECT * FROM ops_notification_deliveries WHERE source_key=:key"),
                {"key": key},
            )
            .mappings()
            .first()
        )

    def record(
        self,
        *,
        key: str,
        chat_id: str,
        actor: str,
        now: datetime,
        status: str,
        reason: str | None = None,
        run_id: UUID | None = None,
        pilot: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        return (
            self.session.execute(
                text("""INSERT INTO ops_notification_deliveries
                (id, source_key, source_run_id, activation_id, rule_id, rule_version,
                 template_version,
                 chat_id, status, reason, created_by, created_at, next_attempt_at)
                VALUES (:id, :key, :run, :activation, :rule, :version, 1, :chat, :status,
                        :reason, :actor, :now, :due)
                RETURNING *"""),
                {
                    "id": uuid4(),
                    "key": key,
                    "run": run_id,
                    "activation": pilot["activation_id"] if pilot else None,
                    "rule": pilot["rule_id"] if pilot else None,
                    "version": pilot["rule_version"] if pilot else None,
                    "chat": chat_id,
                    "status": status,
                    "reason": reason,
                    "actor": actor,
                    "now": now,
                    "due": now if status == "queued" else None,
                },
            )
            .mappings()
            .one()
        )

    def due(self, now: datetime) -> Mapping[str, Any] | None:
        return (
            self.session.execute(
                text("""SELECT * FROM ops_notification_deliveries
                WHERE status IN ('queued','retry') AND next_attempt_at <= :now
                ORDER BY next_attempt_at, id LIMIT 1 FOR UPDATE"""),
                {"now": now},
            )
            .mappings()
            .first()
        )

    def update_delivery(
        self,
        ident: UUID,
        *,
        status: str,
        reason: str | None,
        attempts: int,
        attempted_at: datetime | None,
        next_at: datetime | None = None,
        message_id: str | None = None,
    ) -> None:
        self.session.execute(
            text("""UPDATE ops_notification_deliveries
                SET status=:status, reason=:reason, attempts=:attempts, last_attempt_at=:attempted,
                    next_attempt_at=:next, provider_message_id=:message
                WHERE id=:id"""),
            {
                "status": status,
                "reason": reason,
                "attempts": attempts,
                "attempted": attempted_at,
                "next": next_at,
                "message": message_id,
                "id": ident,
            },
        )

    def list_deliveries(self, limit: int) -> list[Mapping[str, Any]]:
        return list(
            self.session.execute(
                text(
                    "SELECT * FROM ops_notification_deliveries "
                    "ORDER BY created_at DESC, id DESC LIMIT :limit"
                ),
                {"limit": limit},
            ).mappings()
        )
