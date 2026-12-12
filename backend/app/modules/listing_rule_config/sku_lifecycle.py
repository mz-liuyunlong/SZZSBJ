"""Resolve SKU business evidence without using MSKU or another link's inventory.

All reads are scoped. A partial account scope never claims a global SKU decision.
The original item verifier remains responsible for approval/event evidence.
"""

from __future__ import annotations

from dataclasses import replace

from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence

FALLBACK = "DEFAULT_STARTUP_FALLBACK"
TERMINAL = frozenset({"testing_fail", "promotion_fail", "promotion_pass"})


def canonical_sku(value):
    # Both persisted fields use the same local SKU projection. Do not strip
    # MSKU suffixes, change case, or group null identities.
    return value if isinstance(value, str) and value and value == value.strip() else None


def merge_sku_evidence(*, target, sku, decisions, confirmed_infringement=False):
    """Project a confirmed SKU event onto the target Listing's own identity.

    Preserve a target's existing event ID when it proves the same decision;
    inherited events use a deterministic source event ID. Disagreeing terminal
    decisions must be reconciled, not picked by row order or creation time.
    """
    rows = tuple(decisions)
    own = next((row for row in rows if row.key == target), DecisionEvidence(target, None))
    if confirmed_infringement:
        return DecisionEvidence(target, "infringement", "provider-infringement-label", sku=sku)
    terminals = {row.event for row in rows if row.event in TERMINAL}
    if len(terminals) > 1:
        return DecisionEvidence(target, None, reason="SKU_TERMINAL_DECISION_CONFLICT", sku=sku)
    uncertain = [row for row in rows if row.reason not in {"", "NO_CONFIRMED_DECISION"}]
    # Never fan out a failure or success in the presence of an unresolved
    # contradictory current workflow. Historical gaps remain auditable.
    if uncertain and terminals:
        return DecisionEvidence(target, None, reason="SKU_DECISION_EVIDENCE_PENDING", sku=sku)
    if terminals:
        event = next(iter(terminals))
        candidates = [row for row in rows if row.event == event]
        # A genuine current transition must not be masked by a historical import
        # when the same SKU has both kinds of successful evidence.
        live_candidates = [row for row in candidates if not row.legacy_imported_success]
        preferred = live_candidates or candidates
        chosen = (
            own
            if own in preferred
            else min(preferred, key=lambda row: (row.key, row.event_id or ""))
        )
        return replace(
            chosen,
            key=target,
            sku=sku,
            active_stage=None,
            active_status=None,
            sku_event_ids=tuple(sorted({row.event_id for row in candidates if row.event_id})),
        )
    if uncertain:
        if own in uncertain:
            safe_success = all(
                row.reason == "TRACKING_TRANSITION_UNVERIFIED" and row.historical_success_projection
                for row in uncertain
            ) and not any(row.active_stage is not None or row.event is not None for row in rows)
            return replace(own, sku=sku, historical_success_projection=safe_success)
        return DecisionEvidence(target, None, reason="SKU_DECISION_EVIDENCE_PENDING", sku=sku)
    active = [row for row in rows if row.active_stage == "打品期"]
    if not active:
        active = [row for row in rows if row.active_stage == "测品期"]
    passed = [row for row in rows if row.event == "testing_pass"]
    if passed:
        chosen = (
            own
            if own.event == "testing_pass"
            else min(passed, key=lambda row: (row.key, row.event_id or ""))
        )
        # A confirmed testing pass is the existing workflow's entry into
        # promotion. Do not let another link's older testing state undo it.
        return replace(
            chosen,
            key=target,
            sku=sku,
            active_stage="打品期" if any(row.active_stage == "打品期" for row in rows) else None,
            active_status="打品跟踪" if any(row.active_stage == "打品期" for row in rows) else None,
        )
    if active:
        chosen = own if own in active else min(active, key=lambda row: row.key)
        return replace(chosen, key=target, sku=sku)
    return replace(own, sku=sku)


def resolve_for_listing(service, listing, *, account_refs):
    from app.modules.listing_rule_config.sku_read_snapshot import active_snapshot

    cache = active_snapshot(service.session)
    if cache is not None:
        return cache.resolve(service, listing, account_refs)

    from sqlalchemy import select, tuple_

    from app.modules.data_pages.models import ListingManagementCurrentMart
    from app.modules.new_products.models import NewProductRegistry

    target = (listing.source_account_ref, listing.store_id, listing.item_id)
    if target[0] not in account_refs:
        raise ValueError("WORKFLOW_SCOPE_DENIED")
    sku = canonical_sku(getattr(listing, "local_sku", None))
    if sku is None:
        return service.read(key=target, account_refs=account_refs)
    s = service.session
    mart = ListingManagementCurrentMart
    reg = NewProductRegistry
    # Only ask whether a global decision is incomplete; never expose another
    # account's rows or source identities to a restricted preview.
    for model, column in ((mart, mart.local_sku), (reg, reg.sku)):
        outside = s.scalar(
            select(model.id)
            .where(column == sku, ~model.source_account_ref.in_(account_refs))
            .limit(1)
        )
        if outside is not None:
            return DecisionEvidence(target, None, reason="SKU_SCOPE_INCOMPLETE", sku=sku)
    peers = list(
        s.scalars(
            select(mart).where(mart.local_sku == sku, mart.source_account_ref.in_(account_refs))
        ).all()
    )
    registries = list(
        s.scalars(select(reg).where(reg.sku == sku, reg.source_account_ref.in_(account_refs))).all()
    )

    def identity(row):
        return row.source_account_ref, row.store_id, row.item_id

    peer_keys = {identity(row) for row in peers}
    registry_keys = {identity(row) for row in registries}
    # A stale registry association must not transfer a failure to an unrelated
    # current product. Check both directions of the registered identity.
    if registry_keys:
        mapped = s.execute(
            select(mart.source_account_ref, mart.store_id, mart.item_id, mart.local_sku).where(
                tuple_(mart.source_account_ref, mart.store_id, mart.item_id).in_(registry_keys)
            )
        ).all()
        if any(canonical_sku(row[3]) != sku for row in mapped):
            return DecisionEvidence(target, None, reason="SKU_IDENTITY_CONFLICT", sku=sku)
    if peer_keys:
        mapped = s.execute(
            select(reg.sku).where(
                tuple_(reg.source_account_ref, reg.store_id, reg.item_id).in_(peer_keys)
            )
        ).all()
        if any(row[0] is not None and canonical_sku(row[0]) != sku for row in mapped):
            return DecisionEvidence(target, None, reason="SKU_IDENTITY_CONFLICT", sku=sku)
    confirmed = any(
        row.product_tags_match_status == "matched"
        and isinstance(row.product_tags_json, list)
        and any(
            isinstance(tag, dict) and tag.get("label") == "侵权产品"
            for tag in row.product_tags_json
        )
        for row in peers
    )
    if confirmed:
        return merge_sku_evidence(target=target, sku=sku, decisions=(), confirmed_infringement=True)
    if any(
        row.product_tags_match_status != "matched"
        and isinstance(row.product_tags_json, list)
        and any(
            isinstance(tag, dict) and tag.get("label") == "侵权产品"
            for tag in row.product_tags_json
        )
        for row in peers
    ):
        return DecisionEvidence(target, None, reason="SKU_INFRINGEMENT_TAG_UNVERIFIED", sku=sku)
    decisions = [
        service.read(key=key, account_refs=account_refs)
        for key in sorted(peer_keys | registry_keys | {target})
    ]
    decision = merge_sku_evidence(target=target, sku=sku, decisions=decisions)
    from app.modules.listing_rule_config.sku_progress_membership import (
        apply_progress_membership,
        load_progress_membership,
        needs_progress_membership,
    )

    if needs_progress_membership(decision):
        decision = apply_progress_membership(
            decision,
            sku=sku,
            member_accounts={key[0] for key in peer_keys | registry_keys | {target}},
            membership=load_progress_membership(s, account_refs, sku=sku),
        )
    # A previously opened sibling is evidence of normal SKU operation, not
    # evidence of this Listing's own stock, age, grade or startup clock.
    # Query only after the exact SKU identity and complete account scope have
    # been checked, and never use a stale stage label as the proof.
    if (
        decision.event is None
        and decision.active_stage is None
        and decision.reason in {"", "NO_CONFIRMED_DECISION"}
        and peer_keys - {target}
    ):
        from sqlalchemy import bindparam, text

        since = s.scalar(
            text("""
                SELECT MIN(f.first_wfs_available_date_la)
                FROM mart_listing_management_current m
                JOIN listing_wfs_first_stock_la_locked f
                  ON f.source_account_ref = m.source_account_ref
                 AND f.store_id = m.store_id AND f.item_id = m.item_id
                WHERE m.local_sku = :sku
                  AND m.source_account_ref IN :accounts
                  AND NOT (m.source_account_ref = :account AND m.store_id = :store
                           AND m.item_id = :item)
            """).bindparams(bindparam("accounts", expanding=True)),
            {
                "sku": sku,
                "accounts": sorted(account_refs),
                "account": target[0],
                "store": target[1],
                "item": target[2],
            },
        )
        decision = replace(decision, sku_operating_since=since)
    return decision
