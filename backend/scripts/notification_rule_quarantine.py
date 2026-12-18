"""Manual quarantine/restore commands for P1 metric notification-rule drafts.

Only run against the dedicated isolated synthetic PostgreSQL database:
APP_ENV=test, NOTIFICATION_RULE_QUARANTINE_ISOLATED=true and --confirm-isolated are
all required, and the resolved database target must be the isolated
notification_p1_test cluster with an nrq_ search_path schema.  Every command shares
the same transaction advisory lock as the rule write path and leaves the persistent
maintenance gate in the database until released.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.modules.notification_rules import quarantine as quarantine_ops  # noqa: E402

CONFIRM_ENV = "NOTIFICATION_RULE_QUARANTINE_ISOLATED"
ALLOWED_TARGET_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "172.21.192.1"})
ISOLATED_DATABASE = "notification_p1_test"
ISOLATED_USERNAME = "notification_p1_test"
ISOLATED_PORT = 55432
ISOLATED_SCHEMA_PATTERN = re.compile(r"^nrq_[a-z0-9_]+$")
TARGET_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_INVALID"
TARGET_DRIVER_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_DRIVER_INVALID"
TARGET_USERNAME_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_USERNAME_INVALID"
TARGET_DATABASE_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_DATABASE_INVALID"
TARGET_HOST_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_HOST_INVALID"
TARGET_PORT_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_PORT_INVALID"
TARGET_SCHEMA_INVALID = "NOTIFICATION_RULE_QUARANTINE_TARGET_SCHEMA_INVALID"


def _target_error(url) -> str | None:
    """Return a fixed error-code text when the resolved URL is not the isolated target."""

    if url.drivername != "postgresql+psycopg":
        return TARGET_DRIVER_INVALID
    if url.username != ISOLATED_USERNAME:
        return TARGET_USERNAME_INVALID
    if url.database != ISOLATED_DATABASE:
        return TARGET_DATABASE_INVALID
    if url.host not in ALLOWED_TARGET_HOSTS:
        return TARGET_HOST_INVALID
    if url.port != ISOLATED_PORT:
        return TARGET_PORT_INVALID
    query = url.query or {}
    if set(query) != {"options"}:
        return TARGET_SCHEMA_INVALID
    options = query.get("options", "")
    prefix = "-csearch_path="
    if not isinstance(options, str) or not options.startswith(prefix):
        return TARGET_SCHEMA_INVALID
    if not ISOLATED_SCHEMA_PATTERN.fullmatch(options[len(prefix) :]):
        return TARGET_SCHEMA_INVALID
    return None


def _guard(confirm_isolated: bool) -> bool:
    if os.getenv("APP_ENV") != "test":
        print("NOTIFICATION_RULE_QUARANTINE_REQUIRES_APP_ENV_TEST")
        return False
    if os.getenv(CONFIRM_ENV, "").casefold() != "true":
        print(f"NOTIFICATION_RULE_QUARANTINE_REQUIRES_{CONFIRM_ENV}=true")
        return False
    if not confirm_isolated:
        print("NOTIFICATION_RULE_QUARANTINE_REQUIRES_CONFIRM_ISOLATED")
        return False
    try:
        settings = get_settings()
        url = settings.sqlalchemy_url()
    except Exception:
        print(TARGET_INVALID)
        return False
    error = _target_error(url)
    if error is not None:
        print(error)
        return False
    return True


def _emit(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _commit(
    command: str,
    actor: str,
    reason: str,
    *,
    resolution: str | None = None,
    record_id: str | None = None,
    confirm_restore_original: bool = False,
) -> int:
    try:
        with get_session_factory()() as session:
            quarantine_ops.acquire_write_lock(session)
            if not quarantine_ops.storage_ready(session):
                raise quarantine_ops.QuarantineError("NOTIFICATION_STORAGE_UNAVAILABLE")
            if command == "begin-maintenance":
                quarantine_ops.set_maintenance(session, True, actor, reason)
            elif command == "end-maintenance":
                unresolved = quarantine_ops.unresolved_count(session)
                if unresolved:
                    _emit(
                        {
                            "error": "NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS",
                            "unresolved": unresolved,
                        }
                    )
                    return 1
                quarantine_ops.set_maintenance(session, False, actor, reason)
            elif command == "quarantine":
                result = quarantine_ops.quarantine_metric_rules(session, actor=actor, reason=reason)
                session.commit()
                _emit(result)
                return 0
            elif command == "restore":
                result = quarantine_ops.restore_quarantined_rules(
                    session, actor=actor, reason=reason
                )
                session.commit()
                _emit(result)
                return 0
            elif command == "resolve-conflict":
                result = quarantine_ops.resolve_quarantine_conflicts(
                    session,
                    actor=actor,
                    reason=reason,
                    resolution=resolution or "",
                    record_id=record_id,
                    confirm_restore_original=confirm_restore_original,
                )
                session.commit()
                _emit(result)
                return 0
            else:  # pragma: no cover - argparse restricts commands
                return 2
            session.commit()
            _emit(quarantine_ops.quarantine_status(session))
            return 0
    except quarantine_ops.QuarantineError as exc:
        _emit({"error": exc.code, "detail": exc.detail})
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in (
        "status",
        "begin-maintenance",
        "end-maintenance",
        "quarantine",
        "restore",
    ):
        command = sub.add_parser(name)
        command.add_argument("--actor", default="")
        command.add_argument("--reason", default="")
        command.add_argument("--confirm-isolated", action="store_true")
    resolve = sub.add_parser(
        "resolve-conflict",
        help=(
            "resolve recorded restore conflicts: --resolution keep-existing keeps the "
            "current row; --resolution restore-original needs --confirm-restore-original "
            "and is only allowed for same-identity/same-metric legal conflicts"
        ),
    )
    resolve.add_argument("--actor", default="")
    resolve.add_argument("--reason", default="")
    resolve.add_argument("--confirm-isolated", action="store_true")
    resolve.add_argument(
        "--resolution",
        choices=quarantine_ops.CONFLICT_RESOLUTIONS,
        required=True,
        help=(
            "keep-existing accepts the current template row; restore-original restores the snapshot"
        ),
    )
    resolve.add_argument(
        "--record-id",
        default=None,
        help="optional quarantine record id; default resolves all conflict records",
    )
    resolve.add_argument(
        "--confirm-restore-original",
        action="store_true",
        help="explicit confirmation required for --resolution restore-original",
    )
    args = parser.parse_args(argv)

    if args.command == "status":
        with get_session_factory()() as session:
            _emit(quarantine_ops.quarantine_status(session))
        return 0

    if not _guard(args.confirm_isolated):
        return 2
    if not args.actor.strip() or not args.reason.strip():
        print("NOTIFICATION_RULE_QUARANTINE_ACTOR_AND_REASON_REQUIRED")
        return 2
    if getattr(args, "resolution", None) == "restore-original" and not getattr(
        args, "confirm_restore_original", False
    ):
        print("NOTIFICATION_RULE_QUARANTINE_CONFIRM_RESTORE_ORIGINAL_REQUIRED")
        return 2
    return _commit(
        args.command,
        args.actor,
        args.reason,
        resolution=getattr(args, "resolution", None),
        record_id=getattr(args, "record_id", None),
        confirm_restore_original=getattr(args, "confirm_restore_original", False),
    )


if __name__ == "__main__":
    raise SystemExit(main())
