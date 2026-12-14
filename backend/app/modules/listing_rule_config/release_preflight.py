"""Run Listing publication input diagnostics without any database write."""

from __future__ import annotations

import json
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.listing_rule_config.calculation_cycle import (
    ListingCalculationCycle,
    resolve_listing_cycle,
)


def _count_candidate(group: dict, result: dict) -> None:
    """Count read-only proposals, never claim a workflow or grade was published."""
    group["total_listings"] += 1
    group["default_startup_fallback_count"] += int(bool(result.get("default_startup_fallback")))
    group["sku_operating_startup_count"] += int(bool(result.get("sku_operating_startup_inherited")))
    current = result["current_stage"] or "UNCLASSIFIED"
    proposed = result["proposed_stage"] or "UNCLASSIFIED"
    group["current_stages"][current] += 1
    action = result["grade_action"]
    if action == "workflow_pending":
        # A workflow may be executable, but its post-transition grade cannot
        # be established by this read-only inspection of pre-transition facts.
        group["workflow_review"] += 1
        group["workflow_actions"][result["workflow_action"] or "none"] += 1
    else:
        group["proposed_stages"][proposed] += 1
        group["unclassified_proposals"] += int(result["proposed_stage"] is None)
        if action == "publish":
            group["grade_publish_candidates"] += 1
        elif action == "clear":
            group["grade_clear_candidates"] += 1
        else:
            group["grade_keep_candidates"] += 1
    for reason in {value.split(":", 1)[0] for value in result["blockers"]}:
        # Dated anomalies remain auditable in the item diagnostic, but aggregate
        # by their reason code rather than generating one store key per date.
        group["blocker_reasons"][reason] += 1


def read_coverage(
    session: Session, cycle: ListingCalculationCycle, *, bulk: bool = False
) -> list[dict]:
    """Use the formal calculator with the exact selected rule and LA cutoff.

    This read-only report includes every current Listing, not merely previously
    rated stages. Workflow transitions are identified but not simulated as writes.
    One cache is shared across the scan, scoped to this read-only transaction.
    """
    from app.modules.data_pages.models import ListingManagementCurrentMart
    from app.modules.listing_rule_config.evaluation_cycle import inspect_listing
    from app.modules.listing_rule_config.evaluation_engine import WindowTotalsCache

    listing = ListingManagementCurrentMart
    columns = (listing.id, listing.source_account_ref, listing.store_id)
    if bulk:
        columns = (*columns, listing.item_id)
    identities = session.execute(select(*columns).order_by(listing.id)).all()
    if not identities:
        return []
    totals = WindowTotalsCache()
    all_accounts = frozenset(row[1] for row in identities)
    if bulk:
        from app.modules.listing_rule_config.batch_read_evidence import configure_batch_reads
        from app.modules.listing_rule_config.sku_read_snapshot import read_only_sku_snapshot

        scope = read_only_sku_snapshot(session, all_accounts)
    else:
        scope = nullcontext()
    groups = {}
    with scope:
        if bulk:
            configure_batch_reads(session, identities)
        for row in identities:
            listing_id, account, store = row[:3]
            key = (account, store)
            if key not in groups:
                groups[key] = {
                    "source_account_ref": account,
                    "store_id": store,
                    "total_listings": 0,
                    "default_startup_fallback_count": 0,
                    "sku_operating_startup_count": 0,
                    "current_stages": Counter(),
                    "proposed_stages": Counter(),
                    "workflow_review": 0,
                    "workflow_actions": Counter(),
                    "unclassified_proposals": 0,
                    "grade_publish_candidates": 0,
                    "grade_clear_candidates": 0,
                    "grade_keep_candidates": 0,
                    "blocker_reasons": Counter(),
                }
            result = inspect_listing(
                session,
                listing_id=listing_id,
                account_refs=all_accounts,
                cycle=cycle,
                window_totals=totals,
            )
            _count_candidate(groups[key], result)
    return [groups[key] for key in sorted(groups)]


def inspect_release(session: Session) -> dict:
    """One consistent database snapshot; never register or publish a grade."""
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    session.execute(text("SET LOCAL statement_timeout = '120s'"))
    session.execute(text("SET LOCAL lock_timeout = '5s'"))
    if session.scalar(text("SHOW transaction_read_only")) != "on":
        raise RuntimeError("LISTING_PREFLIGHT_NOT_READ_ONLY")
    now = datetime.now(UTC)
    cycle = resolve_listing_cycle(session, now=now, manual=True)
    coverage = read_coverage(session, cycle, bulk=True)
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
        "coverage_mode": "governed_calendar_read_only",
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
