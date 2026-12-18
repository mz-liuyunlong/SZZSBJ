"""Read the same current SKU membership as the New Product management page.

Membership is not a passed/failed decision. Keep the authoritative terminal,
tracking, conflict, archive and manual guards in the existing evaluator.
"""

from __future__ import annotations

from dataclasses import replace


def needs_progress_membership(decision):
    return (
        decision.event is None
        and decision.active_stage is None
        and decision.reason in {"", "NO_CONFIRMED_DECISION"}
    )


def load_progress_membership(session, account_refs, *, sku=None):
    from sqlalchemy import bindparam, text

    from app.modules.new_products.sku_progress_projection import BASE

    if not account_refs:
        return frozenset()
    # Reuse the page's eligible/current progress projection rather than a
    # provider tag on a single listing or a required downstream assessment row.
    sql = (
        "SELECT source_account_ref, sku FROM (" + BASE + ") p "
        "WHERE p.identity_verified AND p.progress_status = 'in_progress'"
    )
    params = {"accounts": sorted(account_refs)}
    if sku is not None:
        sql += " AND p.sku = :sku"
        params["sku"] = sku
    rows = session.execute(
        text(sql).bindparams(bindparam("accounts", expanding=True)), params
    ).all()
    return frozenset((str(row[0]), str(row[1])) for row in rows)


def apply_progress_membership(decision, *, sku, member_accounts, membership):
    if (
        sku is not None
        and needs_progress_membership(decision)
        and any((account, sku) in membership for account in member_accounts)
    ):
        return replace(
            decision,
            active_stage="测品期",
            active_status="新品管理推进中",
            sku_operating_since=None,
        )
    return decision
