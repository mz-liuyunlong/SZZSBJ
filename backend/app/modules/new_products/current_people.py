"""Current personnel for New Product reads; no write or approval side effect."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.modules.sku_detail.alias_resolution import current_people_lookup


def sku_people_key(account: str, sku: str | None) -> tuple[str, str]:
    return account, (sku or "").strip().lower()


def load_current_people(session: Session, keys: Collection[tuple[str, str]]):
    wanted = {sku_people_key(account, sku) for account, sku in keys if sku.strip()}
    if not wanted:
        return {}
    lookup = current_people_lookup()
    rows = session.execute(
        select(lookup).where(
            tuple_(lookup.c.source_account_ref, lookup.c.lingxing_sku_code).in_(sorted(wanted))
        )
    ).mappings()
    return {(row["source_account_ref"], row["lingxing_sku_code"]): row for row in rows}


def current_owner_filter(mart, owners: Collection[str]):
    relation = getattr(mart, "__table__", mart)
    lookup = current_people_lookup()
    match = (lookup.c.source_account_ref == relation.c.source_account_ref) & (
        lookup.c.lingxing_sku_code == func.lower(func.trim(relation.c.local_sku))
    )
    known = sorted(set(owners) - {"未分配"})
    clauses = []
    if known:
        clauses.append(
            select(1)
            .select_from(lookup)
            .where(
                match,
                or_(lookup.c.owner_uid.in_(known), lookup.c.owner_name.in_(known)),
            )
            .correlate(relation)
            .exists()
        )
    if "未分配" in owners:
        clauses.append(
            ~select(1)
            .select_from(lookup)
            .where(
                match,
                or_(lookup.c.owner_uid.is_not(None), lookup.c.owner_name.is_not(None)),
            )
            .correlate(relation)
            .exists()
        )
    return or_(*clauses)
