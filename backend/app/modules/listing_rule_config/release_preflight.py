"""Run Listing publication input diagnostics without any database write."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.listing_rule_config.calculation_cycle import (
    ListingCalculationCycle,
    resolve_listing_cycle,
)

COVERAGE_SQL = Path(__file__).resolve().parents[3] / "scripts" / "listing_release_preflight.sql"


def read_coverage(session: Session, cycle: ListingCalculationCycle) -> list[dict]:
    """Use the exact validated configuration/cutoff selected by the formal task."""
    return [
        dict(row)
        for row in session.execute(
            text(COVERAGE_SQL.read_text(encoding="utf-8")),
            {
                "cycle_config_json": cycle.config.model_dump_json(),
                "cycle_cutoff": cycle.cutoff_date_la,
            },
        ).mappings()
    ]


def inspect_release(session: Session) -> dict:
    """One consistent database snapshot; never register or calculate a grade."""
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    session.execute(text("SET LOCAL statement_timeout = '120s'"))
    session.execute(text("SET LOCAL lock_timeout = '5s'"))
    if session.scalar(text("SHOW transaction_read_only")) != "on":
        raise RuntimeError("LISTING_PREFLIGHT_NOT_READ_ONLY")
    now = datetime.now(UTC)
    cycle = resolve_listing_cycle(session, now=now)
    coverage = read_coverage(session, cycle)
    task = session.execute(
        text("""
            SELECT i.interface_key, i.outbound_enabled, c.source_account_ref,
                   c.is_enabled, c.schedule_enabled, c.schedule_cron, c.next_run_at
            FROM gov_integration_interfaces i
            LEFT JOIN gov_integration_sync_configs c ON c.interface_id = i.id
            WHERE i.provider = 'internal' AND i.interface_key = 'listingLifecycleGrade'
        """)
    ).mappings()
    runs = session.execute(
        text("""
            SELECT status, trigger_type, queued_at, started_at, finished_at,
                   records_seen, records_written, error_code
            FROM gov_integration_sync_runs
            WHERE provider = 'internal' AND interface_key = 'listingLifecycleGrade'
            ORDER BY queued_at DESC LIMIT 10
        """)
    ).mappings()
    return {
        "read_only": True,
        "checked_at_utc": now.isoformat(),
        "rule_version": cycle.rule_version,
        "schedule_date_cn": cycle.schedule_date_cn.isoformat(),
        "scheduled_at": cycle.scheduled_at.isoformat(),
        "cutoff_date_la": cycle.cutoff_date_la.isoformat(),
        "config": cycle.config.model_dump(mode="json"),
        "coverage": coverage,
        "task": [dict(row) for row in task],
        "recent_runs": [dict(row) for row in runs],
    }


def main() -> None:
    with get_session_factory()() as session:
        try:
            result = inspect_release(session)
        finally:
            session.rollback()
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    main()
