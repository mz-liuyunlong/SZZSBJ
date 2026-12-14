"""Local-only forced clearance transaction adapter; never dispatches marketplace actions.

The infringement label uses the existing discount application method in the local fixture.
No marketplace execution or production activation is authorized here.
No unverified stock estimate, ordinary clearance, or manually marked done task
can cause a forced archive.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.modules.listing_rule_config.evaluation_publication import assert_evaluation_write_target
from app.modules.listing_rule_config.new_product_workflow import (
    DecisionEvidence,
    ListingNewProductEvidenceService,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

FORCED = frozenset({"testing_fail", "promotion_fail", "infringement"})
SALE_METHODS = frozenset({"降价", "广告清货"})
PREFIX = "LISTING_V3_FORCED:"
ACTOR = "system"


@dataclass(frozen=True)
class ExitPlan:
    action: str
    reason: str
    source: str | None = None
    marker: str | None = None
    qty: int | None = None


def infringement_tag(tags: Any) -> bool:
    """Use the exact provider label contract, not custom tags or substrings."""
    return isinstance(tags, list) and any(
        isinstance(t, dict) and t.get("label") == "侵权产品" for t in tags
    )


def event_marker(key: tuple[str, str, str], source: str, event_id: str) -> str:
    if source not in FORCED or not event_id or not all(key):
        raise ValueError("INVALID_FORCED_EVENT")
    raw = json.dumps([*key, source, event_id], ensure_ascii=False, separators=(",", ":"))
    return PREFIX + source + ":" + sha256(raw.encode()).hexdigest()


def valid_qty(qty: Any) -> bool:
    return type(qty) is int and qty >= 0


def configured_forced_methods(options) -> tuple[str, ...]:
    """Owner-approved default for legacy/missing V3 configuration."""
    configured = tuple(options.forced_clearance_methods) if options is not None else ()
    return configured or ("降价",)


def forced_methods(source: str | None, methods: tuple[str, ...]) -> tuple[str, ...]:
    # Same existing workflow, only the system application's method is selected.
    return ("降价",) if source == "infringement" else methods


def verified_event_markers(key, decision, source, event_id):
    """Only markers for current, verified decisions of the same kind.

    A sibling appearing or disappearing must not change the identity of an
    already authorized request when its original event remains verified.
    """
    primary = event_marker(key, source, event_id)
    aliases = decision.sku_event_ids if decision.event == source else ()
    return tuple(dict.fromkeys((primary, *(event_marker(key, source, e) for e in aliases if e))))


def positive_inbound(value):
    from decimal import Decimal, InvalidOperation

    try:
        qty = Decimal(str(value))
        return qty.is_finite() and qty > 0
    except (InvalidOperation, TypeError, ValueError):
        return False


def previous_forced_application(session, *, key, decision, plan, lock=False):
    """Find existing system-event applications by verified aliases.

    Conflicting historical same-cause requests are not silently replayed.
    Never claim an operator-created request or a different exit reason.
    """
    from sqlalchemy import bindparam, text

    if not plan.marker or plan.source not in FORCED:
        return None
    markers = verified_event_markers(
        key,
        decision,
        plan.source,
        "provider-infringement-label" if plan.source == "infringement" else decision.event_id,
    )
    query = """SELECT * FROM biz_clearance_applications
        WHERE source_account_ref=:a AND store_id=:s AND item_id=:i
          AND (note IN :markers OR (applicant_ref=:actor AND note LIKE :prefix))"""
    if lock:
        query += " FOR UPDATE"
    rows = list(
        session.execute(
            text(query).bindparams(bindparam("markers", expanding=True)),
            {
                **dict(zip(("a", "s", "i"), key, strict=False)),
                "markers": markers,
                "actor": ACTOR,
                "prefix": PREFIX + plan.source + ":%",
            },
        ).mappings()
    )
    if len(rows) > 1:
        raise ValueError("MULTIPLE_FORCED_EVENT_HISTORY_REQUIRES_RECONCILIATION")
    return dict(rows[0]) if rows else None


def build_exit_plan(
    *,
    key: tuple[str, str, str],
    decision: DecisionEvidence,
    provider_tags: Any,
    tags_confirmed: bool,
    actual_stock: int | None,
    inbound_stock=None,
    archived: bool,
    existing: dict | None = None,
    methods: tuple[str, ...] = (),
) -> ExitPlan:
    if decision.key != key:
        raise ValueError("FORCED_SCOPE_MISMATCH")
    if archived:
        return ExitPlan("none", "ALREADY_ARCHIVED")
    if decision.reason.startswith("SKU_"):
        return ExitPlan("pending", decision.reason)
    source = decision.event
    event_id = decision.event_id
    if infringement_tag(provider_tags) and source != "infringement":
        if not tags_confirmed:
            return ExitPlan("pending", "INFRINGEMENT_TAG_MATCH_UNVERIFIED")
        source, event_id = "infringement", "provider-infringement-label"
    if (
        source not in FORCED
        or not event_id
        or (source != "infringement" and decision.effective_at is None)
    ):
        if existing and str(existing.get("note", "")).startswith(PREFIX):
            return ExitPlan("pending", "RESULT_REVERSAL_REQUIRES_RECONCILIATION")
        return ExitPlan("none", "NO_CONFIRMED_FORCED_EVENT")
    markers = verified_event_markers(key, decision, source, event_id)
    marker = markers[0]
    if existing is not None and existing.get("note") in markers:
        marker = existing["note"]

    def out(action, reason, qty=None):
        return ExitPlan(action, reason, source, marker, qty)

    if archived:
        return out("none", "ALREADY_ARCHIVED")
    if existing is not None:
        if existing.get("note") != marker or existing.get("applicant_ref") != ACTOR:
            return out("pending", "EXISTING_CLEARANCE_NOT_OWNED_BY_EVENT")
        status = existing.get("status")
        if (
            source == "infringement"
            and status == "pending"
            and tuple(existing.get("methods_json") or ()) != forced_methods(source, methods)
        ):
            return out("pending", "FORCED_METHOD_INVALID")
        if status == "pending":
            return out("approve", "RESUME_OWN_PENDING_APPLICATION")
        if status == "running":
            return out("reconcile", "RECONCILE_OWN_APPLICATION")
        if status == "done":
            return out("verify_done", "VERIFY_APPROVED_QUANTITY")
        return out("pending", "TERMINAL_APPLICATION_REQUIRES_RECONCILIATION")
    if not valid_qty(actual_stock):
        return out("pending", "ACTUAL_STOCK_UNKNOWN")
    if actual_stock == 0:
        if positive_inbound(inbound_stock):
            return out("pending", "INBOUND_STOCK_REQUIRES_RECONCILIATION")
        return out("archive", "ACTUAL_STOCK_ZERO", 0)
    methods = forced_methods(source, methods)
    if (
        not methods
        or len(methods) > 2
        or len(set(methods)) != len(methods)
        or not set(methods) <= SALE_METHODS
    ):
        return out("pending", "FORCED_CLEARANCE_METHOD_NOT_CONFIGURED")
    return out("create_approve", "CONFIRMED_FORCED_EXIT", actual_stock)


def completion_verified(*, row: dict, marker: str, sold: Any) -> bool:
    """Approved quantity is the criterion, not zero stock or a manual done flag."""
    from decimal import Decimal, InvalidOperation

    if (
        row.get("note") != marker
        or row.get("applicant_ref") != ACTOR
        or row.get("status") not in {"running", "done"}
    ):
        return False
    try:
        target, progress = Decimal(str(row.get("approved_qty"))), Decimal(str(sold))
        return target.is_finite() and progress.is_finite() and target > 0 and progress >= target
    except (InvalidOperation, ValueError, TypeError):
        return False


def approved_system_request(row: dict, approval: dict | None, *, key, marker: str) -> bool:
    """Require the original system approval, not merely an approved status."""
    return bool(
        approval is not None
        and row.get("id") is not None
        and row.get("approval_id") is not None
        and approval.get("id") == row["approval_id"]
        and row.get("note") == marker
        and row.get("applicant_ref") == ACTOR
        and tuple(row.get(k) for k in ("source_account_ref", "store_id", "item_id")) == key
        and row.get("status") in {"running", "done"}
        and row.get("approved_at") is not None
        and row.get("approved_date_la") is not None
        and approval.get("approval_type") == "clearance_request"
        and str(approval.get("business_ref")) == str(row["id"])
        and approval.get("source_account_ref") == key[0]
        and approval.get("status") == "approved"
        and approval.get("reviewed_by") == ACTOR
        and approval.get("reviewed_at") is not None
    )


def _verified_sales_quantity(value):
    from decimal import Decimal, InvalidOperation

    try:
        quantity = Decimal(str(value))
        return quantity if quantity.is_finite() and quantity >= 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def reconcile_forced_progress(session: Session, *, row: dict, marker: str, sold: Any) -> bool:
    """Keep a running system task's actual progress visible; never close it here.

    The caller locks the application and verifies its original system approval.
    A corrected lower sales total is legitimate; absent/invalid data is not zero.
    Repeated evidence produces no UPDATE or audit event. No commit in this helper.
    """
    from sqlalchemy import text

    from app.modules.clearance import service as clearance

    if row.get("status") != "running" or row.get("applicant_ref") != ACTOR:
        return False
    if row.get("note") != marker:
        return False
    actual = _verified_sales_quantity(sold)
    saved = _verified_sales_quantity(row.get("sold_qty"))
    target = _verified_sales_quantity(row.get("approved_qty"))
    if actual is None or saved is None or target is None or target <= 0 or actual == saved:
        return False
    # The completion branch owns completion, not this progress-only helper.
    if actual >= target:
        return False
    session.execute(
        text("""
            UPDATE biz_clearance_applications
            SET sold_qty=:sold,updated_at=now(),version=version+1
            WHERE id=:id AND status='running'
        """),
        {"sold": actual, "id": row["id"]},
    )
    clearance._event(
        session,
        row["id"],
        "sales_reconciled",
        ACTOR,
        {"previous": float(saved), "sold": float(actual), "marker": marker},
    )
    return True


class ListingClearanceWorkflow:
    """Internal same-DB local test transaction, with real existing service reuse.

    Caller owns transaction; no commit here. Listing lock is taken first. Any
    failure rolls back the complete unit when used inside session.begin().
    This is not registered with a route, worker, or production setting.
    """

    def __init__(self, session: Session):
        self.session = session

    def apply(
        self,
        *,
        key: tuple[str, str, str],
        account_refs: frozenset[str],
        methods: tuple[str, ...] = (),
    ) -> ExitPlan:
        s = self.session
        assert_evaluation_write_target(s)
        if key[0] not in account_refs:
            raise ValueError("WORKFLOW_SCOPE_DENIED")
        if not s.in_transaction():
            raise RuntimeError("EXPLICIT_TRANSACTION_REQUIRED")
        from sqlalchemy import select, text

        from app.modules.clearance import service as clearance
        from app.modules.clearance.repository import current_available, find_listing
        from app.modules.data_pages.models import ListingArchiveState

        listing = find_listing(s, *key, lock=True)
        if listing is None:
            raise ValueError("LISTING_NOT_FOUND")
        archive = s.scalar(
            select(ListingArchiveState)
            .where(ListingArchiveState.listing_id == listing.id)
            .with_for_update()
        )
        # An explicit restore takes priority over a stale historical stage.
        archived = (
            bool(archive.is_archived)
            if archive is not None
            else listing.lifecycle_status == "已归档"
        )
        decision = ListingNewProductEvidenceService(s).read_for_listing(
            listing, account_refs=account_refs
        )
        # Exact provider product label. The accepted match status must be
        # verified against ingestion before enabling production use.
        tags = listing.product_tags_json
        confirmed = listing.product_tags_match_status == "matched"
        stock = current_available(s, listing)
        active = list(
            s.execute(
                text("""
            SELECT * FROM biz_clearance_applications
            WHERE source_account_ref=:a AND store_id=:s AND item_id=:i
              AND status IN ('pending','running') FOR UPDATE
        """),
                dict(zip(("a", "s", "i"), key, strict=False)),
            ).mappings()
        )
        if len(active) > 1:
            raise ValueError("MULTIPLE_ACTIVE_CLEARANCES")
        preliminary = build_exit_plan(
            key=key,
            decision=decision,
            provider_tags=tags,
            tags_confirmed=confirmed,
            actual_stock=stock,
            inbound_stock=getattr(listing, "inbound_quantity", None),
            archived=archived,
            existing=dict(active[0]) if active else None,
            methods=methods,
        )
        # Re-read the same event's previous task even after its status became
        # done. Never create a new application after a terminal event replay.
        existing = dict(active[0]) if active else None
        if existing is None and preliminary.marker:
            existing = previous_forced_application(
                s, key=key, decision=decision, plan=preliminary, lock=True
            )
        plan = build_exit_plan(
            key=key,
            decision=decision,
            provider_tags=tags,
            tags_confirmed=confirmed,
            actual_stock=stock,
            inbound_stock=getattr(listing, "inbound_quantity", None),
            archived=archived,
            existing=existing,
            methods=methods,
        )
        if plan.action in {"none", "pending"}:
            return plan
        if plan.action == "archive":
            self._archive(listing, archive, plan)
            return plan
        if plan.action == "create_approve":
            result = clearance.submit_application(
                s,
                account=key[0],
                store=key[1],
                item=key[2],
                accounts=account_refs,
                actor=ACTOR,
                qty=plan.qty,
                reason="Listing V3 " + plan.source,
                methods=list(forced_methods(plan.source, methods)),
                note=plan.marker,
                commit=False,
            )
            existing = clearance._application_row(s, UUID(result["id"]), account_refs, lock=True)
            if existing["note"] != plan.marker:
                raise ValueError("FORCED_MARKER_MISMATCH")
        if plan.action in {"create_approve", "approve"}:
            if (
                not existing
                or not set(existing.get("methods_json") or ()) <= SALE_METHODS
                or not existing.get("methods_json")
            ):
                raise ValueError("FORCED_METHOD_INVALID")
            if plan.source == "infringement" and tuple(existing["methods_json"]) != forced_methods(
                plan.source, methods
            ):
                raise ValueError("FORCED_METHOD_INVALID")
            prior_stage, prior_grade = listing.lifecycle_status, listing.product_grade
            result = clearance.review_application(
                s,
                existing["id"],
                account_refs,
                ACTOR,
                "approved",
                plan.marker,
                existing["version"],
                commit=False,
            )
            if result["status"] == "stock_closed":
                # Stock changed between submission and approval. Do not invent
                # a successful approval; transaction can be retried/reconciled.
                raise RuntimeError("FORCED_STOCK_CHANGED_DURING_APPROVAL")
            if result["status"] != "running":
                raise RuntimeError("FORCED_APPROVAL_NOT_RUNNING")
            self._audit(listing, plan, prior_stage, prior_grade, "清货期")
            listing.product_grade = None
            s.flush()
            return ExitPlan(
                "approved", "SYSTEM_APPROVED", plan.source, plan.marker, result["approved_qty"]
            )
        if plan.action in {"reconcile", "verify_done"}:
            # The current clearance reconciliation includes a zero-stock shortcut.
            # V3 forced exits must instead verify the approved quantity.
            approval = (
                s.execute(
                    text("""SELECT id,approval_type,business_ref,source_account_ref,
                        status,reviewed_by,reviewed_at FROM app_approval_requests
                WHERE id=:id FOR UPDATE"""),
                    {"id": existing["approval_id"]},
                )
                .mappings()
                .first()
            )
            if not approved_system_request(existing, approval, key=key, marker=plan.marker):
                return ExitPlan("pending", "SYSTEM_APPROVAL_UNVERIFIED", plan.source, plan.marker)
            if existing["status"] == "running" and listing.lifecycle_status != "清货期":
                # A conflicting manual state must not be overwritten by the forced workflow.
                from app.modules.clearance.lifecycle_v28 import restore_verified_running_lifecycle

                if not restore_verified_running_lifecycle(
                    s, listing=listing, cutoff=existing["approved_date_la"]
                ):
                    return ExitPlan(
                        "pending", "RUNNING_CLEARANCE_STAGE_MISMATCH", plan.source, plan.marker
                    )
            sold = clearance._sales_since_approval(s, existing)
            if not completion_verified(row=existing, marker=plan.marker, sold=sold):
                reconcile_forced_progress(s, row=existing, marker=plan.marker, sold=sold)
                return ExitPlan(
                    "pending", "APPROVED_QUANTITY_NOT_VERIFIED", plan.source, plan.marker
                )
            if positive_inbound(getattr(listing, "inbound_quantity", None)):
                return ExitPlan(
                    "pending", "INBOUND_STOCK_REQUIRES_RECONCILIATION", plan.source, plan.marker
                )
            if existing["status"] == "running":
                s.execute(
                    text("""UPDATE biz_clearance_applications
                    SET sold_qty=:sold,status='done',finished_at=now(),finished_by=:actor,
                        finish_reason=:reason,version=version+1,updated_at=now()
                    WHERE id=:id AND status='running' """),
                    {
                        "sold": sold,
                        "actor": ACTOR,
                        "reason": "V3 approved quantity completed",
                        "id": existing["id"],
                    },
                )
                clearance._event(
                    s,
                    existing["id"],
                    "done",
                    ACTOR,
                    {"sold": sold, "approved_qty": existing["approved_qty"], "marker": plan.marker},
                )
            self._archive(listing, archive, plan, application_id=existing["id"])
            return ExitPlan("archived", "APPROVED_QUANTITY_COMPLETED", plan.source, plan.marker)
        raise RuntimeError("UNHANDLED_FORCED_PLAN")

    def _audit(self, listing, plan, previous, grade, target):
        # Existing lifecycle audit schema, with explicit prior grade in reason.
        # Full structured grade-event persistence must be accepted separately.
        from sqlalchemy import text

        self.session.execute(
            text("""INSERT INTO biz_listing_lifecycle_manual_history
            (id,source_account_ref,store_id,item_id,listing_id,msku,
             previous_stage,new_stage,reason,actor_ref,changed_at)
            VALUES (:id,:a,:s,:i,:listing,:msku,:previous,:target,:reason,:actor,:at)"""),
            {
                "id": uuid4(),
                "a": listing.source_account_ref,
                "s": listing.store_id,
                "i": listing.item_id,
                "listing": listing.id,
                "msku": listing.msku,
                "previous": previous,
                "target": target,
                "reason": f"{plan.marker};previous_grade={grade or 'none'}"[:200],
                "actor": ACTOR,
                "at": datetime.now(UTC),
            },
        )

    def _archive(self, listing, archive, plan, application_id=None):
        from sqlalchemy import text

        from app.modules.data_pages.models import ListingArchiveState

        s = self.session
        self._audit(listing, plan, listing.lifecycle_status, listing.product_grade, "已归档")
        if archive is None:
            archive = ListingArchiveState(
                listing_id=listing.id,
                source_account_ref=listing.source_account_ref,
                store_id=listing.store_id,
                item_id=listing.item_id,
                msku=listing.msku,
            )
            s.add(archive)
        elif (archive.source_account_ref, archive.store_id, archive.item_id) != (
            listing.source_account_ref,
            listing.store_id,
            listing.item_id,
        ):
            raise ValueError("ARCHIVE_SCOPE_MISMATCH")
        archive.is_archived = True
        archive.archive_reason = plan.marker
        archive.archived_at = datetime.now(UTC)
        archive.archived_by = ACTOR
        archive.updated_at = archive.archived_at
        listing.lifecycle_status = "已归档"
        listing.product_grade = None
        # Remove only the matching clearance-owned override; other manual
        # stages are intentionally retained for explicit reconciliation.
        if application_id is not None:
            s.execute(
                text("""DELETE FROM biz_listing_lifecycle_manual_states
                WHERE source_account_ref=:a AND store_id=:s AND item_id=:i AND stage='清货期'
                AND updated_by=:actor AND reason=:reason """),
                {
                    "a": listing.source_account_ref,
                    "s": listing.store_id,
                    "i": listing.item_id,
                    "actor": ACTOR,
                    "reason": f"WFS清货审批通过 {application_id}",
                },
            )
        s.flush()
