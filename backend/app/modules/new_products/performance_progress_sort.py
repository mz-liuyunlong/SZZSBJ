"""Read-side ordering for the existing measurement-day display, before pagination.

Read only scoped identities and the few saved facts that determine elapsed_days;
never execute the sales/advertising/profit hydration for the unpaged population.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

LA = ZoneInfo("America/Los_Angeles")
Key = tuple[str, str, str]


@dataclass(frozen=True)
class ProgressEvidence:
    first_day: date | None
    authority: object
    automatic: object
    has_elapsed: bool
    elapsed: object


def numeric_days(value: object) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _date(value: object) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _automatic_current(evidence: ProgressEvidence | None, version: int) -> bool:
    return bool(
        evidence
        and isinstance(evidence.authority, dict)
        and evidence.authority.get("rule_version") == version
        and isinstance(evidence.automatic, dict)
        and evidence.automatic.get("source") == "new_products_authority_v2"
        and evidence.automatic.get("rule_version") == version
    )


def elapsed_for_display(
    listing_first: date | None,
    source: ProgressEvidence | None,
    decision: ProgressEvidence | None,
    final,
    purchase_status: str | None,
    today: date,
    version: int,
) -> Decimal | None:
    """Mirror the existing persisted/frozen elapsed_days precedence, not the score formula.

    Source evidence: snapshot_row and merge_persisted_page_row. Frozen evidence:
    lock_closed_row. Separate decision DB: _hydrate_workflow_rows and
    _verified_final_from_saved. Do not replace an explicit unknown with zero.
    """
    first = source.first_day if source and source.first_day else listing_first
    if final is not None:
        snap = final.snapshot
        if isinstance(snap, dict):
            score = snap.get("score") if isinstance(snap.get("score"), dict) else snap
            if isinstance(score.get("facts"), dict) and isinstance(score.get("evaluation"), dict):
                return numeric_days(score["facts"].get("elapsed_days"))
        if source is None and isinstance(final.legacy_facts, dict):
            first = _date(final.legacy_facts.get("first_wfs_available_date_la"))
        if first is not None and final.decided_at is not None:
            stop = final.decided_at.astimezone(LA).date()
            return Decimal(max(0, (stop - first).days + 1))
        return None

    days = Decimal((today - first).days + 1) if first and first <= today else None
    if (
        source
        and isinstance(source.authority, dict)
        and isinstance(source.automatic, dict)
        and isinstance(source.automatic.get("dimensions"), dict)
        and source.has_elapsed
    ):
        days = numeric_days(source.elapsed)

    # A local authoritative publication replaces source evidence only on the
    # existing non-purchased workflow path, just as the list hydration does.
    effective = decision if decision and isinstance(decision.authority, dict) else source
    if purchase_status not in ("submitted", "approved") and _automatic_current(effective, version):
        if effective is not None and effective.has_elapsed:
            days = numeric_days(effective.elapsed)
    return days


def rank_keys(values: dict[Key, Decimal | None], direction: str) -> list[Key]:
    if direction not in ("asc", "desc"):
        raise ValueError("Unsupported elapsed_days_order")
    return sorted(
        values,
        key=lambda key: (
            values[key] is None,
            (-values[key] if direction == "desc" else values[key])
            if values[key] is not None
            else Decimal(0),
            key,
        ),
    )


def _load_evidence(session, keys: list[Key]) -> dict[Key, ProgressEvidence]:
    from sqlalchemy import and_, func, select, tuple_

    from .models import NewProductPerformanceCurrent, NewProductRegistry

    registry, perf = NewProductRegistry, NewProductPerformanceCurrent
    identity = (registry.source_account_ref, registry.store_id, registry.item_id)
    coverage = perf.data_coverage_json
    facts = coverage["new_products_score_facts_v2"]
    stmt = (
        select(
            *identity,
            perf.first_wfs_available_date_la,
            coverage["new_products_authority_v2"],
            coverage["auto_dimension_scores"],
            and_(func.jsonb_typeof(facts) == "object", facts.has_key("elapsed_days")),
            facts["elapsed_days"],
        )
        .join(perf, perf.registry_id == registry.id)
        .where(tuple_(*identity).in_(keys))
    )
    return {
        (a, s, i): ProgressEvidence(first, authority, auto, bool(has_elapsed), elapsed)
        for a, s, i, first, authority, auto, has_elapsed, elapsed in session.execute(stmt).all()
    }


def _latest_purchase_statuses(session, keys: list[Key]) -> dict[Key, str]:
    if not keys:
        return {}
    from sqlalchemy import select, tuple_

    from .models import PurchaseApplication

    app = PurchaseApplication
    identity = (app.source_account_ref, app.store_id, app.item_id)
    stmt = (
        select(*identity, app.status)
        .where(tuple_(*identity).in_(keys))
        .distinct(*identity)
        .order_by(*identity, app.created_at.desc(), app.id.desc())
    )
    return {(a, s, i): status for a, s, i, status in session.execute(stmt).all()}


def order_progress(service, candidates: list[Key], direction: str) -> list[Key]:
    if not candidates:
        return []
    today = datetime.now(LA).date()
    _, version = service._config()
    source_session = service.repo.session
    decision_session = service.db
    values: dict[Key, Decimal | None] = {}
    # Preserve the existing 200-identity bounds of the frozen-result loader.
    # Only the selected page gets the normal expensive list hydration afterward.
    for offset in range(0, len(candidates), 200):
        keys = candidates[offset : offset + 200]
        first = service.repo.first_available_dates(keys)
        source = _load_evidence(source_session, keys)
        local = (
            source if decision_session is source_session else _load_evidence(decision_session, keys)
        )
        finals = service._final_decisions(keys)
        needs_purchase = []
        for key in keys:
            candidate = local.get(key)
            if candidate is None or not isinstance(candidate.authority, dict):
                candidate = source.get(key)
            if key not in finals and _automatic_current(candidate, version):
                needs_purchase.append(key)
        purchases = _latest_purchase_statuses(decision_session, needs_purchase)
        for key in keys:
            values[key] = elapsed_for_display(
                first.get(key),
                source.get(key),
                local.get(key),
                finals.get(key),
                purchases.get(key),
                today,
                version,
            )
    return rank_keys(values, direction)
