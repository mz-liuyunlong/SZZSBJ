"""Transaction-scoped bulk SKU identity index for read-only calculation.

No writes. The original resolver remains the authoritative live-write path.
Never reuse the index outside one PostgreSQL repeatable-read read-only transaction.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace

from sqlalchemy import select, text

from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.sku_lifecycle import canonical_sku, merge_sku_evidence

CACHE_KEY = "listing_sku_read_snapshot_v1"


def identity(row):
    return row.source_account_ref, row.store_id, row.item_id


def tag_present(row):
    return isinstance(row.product_tags_json, list) and any(
        isinstance(tag, dict) and tag.get("label") == "\u4fb5\u6743\u4ea7\u54c1"
        for tag in row.product_tags_json
    )


class SkuReadSnapshot:
    """Bulk identity/stock-date lookup plus lazy memoization of verified decisions."""

    def __init__(
        self,
        *,
        account_refs,
        mart_rows,
        registry_rows,
        manual_keys,
        first_dates,
        outside_skus=(),
        progress_membership=(),
    ):
        self.account_refs = frozenset(account_refs)
        self.mart = {identity(row): row for row in mart_rows}
        self.registry = {identity(row): row for row in registry_rows}
        self.manual_keys = frozenset(manual_keys)
        self.first_dates = dict(first_dates)
        self.outside_skus = frozenset(outside_skus)
        self.progress_membership = frozenset(progress_membership)
        self.peers = defaultdict(set)
        self.registries = defaultdict(set)
        for key, row in self.mart.items():
            if sku := canonical_sku(row.local_sku):
                self.peers[sku].add(key)
        for key, row in self.registry.items():
            if sku := canonical_sku(row.sku):
                self.registries[sku].add(key)
        self.decisions = {}
        self.groups = {}
        self.results = {}
        self.requests = 0
        self.hits = 0
        self.authority_reads = 0

    @classmethod
    def load(cls, session, account_refs):
        from app.modules.data_pages.models import ListingManagementCurrentMart as M
        from app.modules.listing_rule_config.sku_progress_membership import load_progress_membership
        from app.modules.new_products.models import NewProductRegistry as R
        from app.modules.new_products.models import TrackingDecision as T

        refs = frozenset(account_refs)
        if not refs:
            raise ValueError("SKU_SNAPSHOT_EMPTY_SCOPE")
        mart = session.execute(
            select(
                M.source_account_ref,
                M.store_id,
                M.item_id,
                M.local_sku,
                M.product_tags_json,
                M.product_tags_match_status,
            ).where(M.source_account_ref.in_(refs))
        ).all()
        registry = session.execute(
            select(R.source_account_ref, R.store_id, R.item_id, R.sku).where(
                R.source_account_ref.in_(refs)
            )
        ).all()
        manual = session.execute(
            select(T.source_account_ref, T.store_id, T.item_id).where(
                T.source_account_ref.in_(refs)
            )
        ).all()
        from sqlalchemy import bindparam

        dates = session.execute(
            text("""
            SELECT f.source_account_ref, f.store_id, f.item_id,
                   MIN(f.first_wfs_available_date_la) AS first_day
            FROM listing_wfs_first_stock_la_locked f
            JOIN mart_listing_management_current m
              ON m.source_account_ref=f.source_account_ref
             AND m.store_id=f.store_id AND m.item_id=f.item_id
            WHERE m.source_account_ref IN :accounts
            GROUP BY f.source_account_ref,f.store_id,f.item_id
        """).bindparams(bindparam("accounts", expanding=True)),
            {"accounts": sorted(refs)},
        ).all()
        # Only collect the set of outside-scope SKU strings, never outside identities or evidence.
        outside = set()
        for model, column in ((M, M.local_sku), (R, R.sku)):
            outside.update(
                session.scalars(
                    select(column)
                    .where(~model.source_account_ref.in_(refs), column.is_not(None))
                    .distinct()
                ).all()
            )
        return cls(
            account_refs=refs,
            mart_rows=mart,
            registry_rows=registry,
            manual_keys=[tuple(row) for row in manual],
            first_dates={tuple(row[:3]): row[3] for row in dates},
            outside_skus=outside,
            progress_membership=load_progress_membership(session, refs),
        )

    def item(self, service, key):
        if key not in self.decisions:
            # With neither registry nor manual decision, the existing verifier
            # has no performance/tracking/approval source and returns this exact
            # reason. Tracking action events alone never establish an outcome.
            if key not in self.registry and key not in self.manual_keys:
                decision = DecisionEvidence(key, None, reason="NO_CONFIRMED_DECISION")
            else:
                self.authority_reads += 1
                decision = service.read(key=key, account_refs=self.account_refs)
            self.decisions[key] = decision
        return self.decisions[key]

    def group(self, service, sku):
        if sku in self.groups:
            return self.groups[sku]
        peers = self.peers[sku]
        registries = self.registries[sku]
        reason = None
        confirmed = False
        decisions = ()
        if sku in self.outside_skus:
            reason = "SKU_SCOPE_INCOMPLETE"
        elif any(
            key in self.mart and canonical_sku(self.mart[key].local_sku) != sku
            for key in registries
        ) or any(
            key in self.registry
            and self.registry[key].sku is not None
            and canonical_sku(self.registry[key].sku) != sku
            for key in peers
        ):
            reason = "SKU_IDENTITY_CONFLICT"
        else:
            confirmed = any(
                self.mart[key].product_tags_match_status == "matched"
                and tag_present(self.mart[key])
                for key in peers
            )
            if not confirmed and any(
                self.mart[key].product_tags_match_status != "matched"
                and tag_present(self.mart[key])
                for key in peers
            ):
                reason = "SKU_INFRINGEMENT_TAG_UNVERIFIED"
            if not reason and not confirmed:
                decisions = tuple(self.item(service, key) for key in sorted(peers | registries))
        result = (reason, confirmed, decisions)
        self.groups[sku] = result
        return result

    def resolve(self, service, listing, account_refs):
        key = identity(listing)
        if frozenset(account_refs) != self.account_refs or key[0] not in self.account_refs:
            raise ValueError("SKU_SNAPSHOT_SCOPE_MISMATCH")
        if key not in self.mart:
            raise ValueError("SKU_SNAPSHOT_LISTING_MISSING")
        sku = canonical_sku(getattr(listing, "local_sku", None))
        if sku != canonical_sku(self.mart[key].local_sku):
            raise ValueError("SKU_SNAPSHOT_IDENTITY_CHANGED")
        self.requests += 1
        if key in self.results:
            self.hits += 1
            return self.results[key]
        if sku is None:
            result = self.item(service, key)
        else:
            reason, confirmed, decisions = self.group(service, sku)
            if reason:
                result = DecisionEvidence(key, None, reason=reason, sku=sku)
            else:
                result = merge_sku_evidence(
                    target=key, sku=sku, decisions=decisions, confirmed_infringement=confirmed
                )
                from app.modules.listing_rule_config.sku_progress_membership import (
                    apply_progress_membership,
                )

                result = apply_progress_membership(
                    result,
                    sku=sku,
                    member_accounts={peer[0] for peer in self.peers[sku] | self.registries[sku]},
                    membership=self.progress_membership,
                )
                if (
                    result.event is None
                    and result.active_stage is None
                    and result.reason in {"", "NO_CONFIRMED_DECISION"}
                ):
                    since = min(
                        (
                            self.first_dates[peer]
                            for peer in self.peers[sku] - {key}
                            if self.first_dates.get(peer) is not None
                        ),
                        default=None,
                    )
                    result = replace(result, sku_operating_since=since)
        self.results[key] = result
        return result

    def metrics(self):
        return {
            "sku_requests": self.requests,
            "listing_cache_hits": self.hits,
            "resolved_groups": len(self.groups),
            "item_decisions": len(self.decisions),
            "authority_reads": self.authority_reads,
            "indexed_listings": len(self.mart),
            "indexed_skus": len(self.peers),
        }


@contextmanager
def read_only_sku_snapshot(session, account_refs):
    tx = session.get_transaction()
    if tx is None or CACHE_KEY in session.info:
        raise RuntimeError("SKU_SNAPSHOT_TRANSACTION_REQUIRED")
    if session.bind.dialect.name != "postgresql":
        raise RuntimeError("SKU_SNAPSHOT_POSTGRESQL_REQUIRED")
    ro, iso = session.execute(
        text(
            "SELECT current_setting('transaction_read_only'), "
            "current_setting('transaction_isolation')"
        )
    ).one()
    if ro != "on" or iso != "repeatable read":
        raise RuntimeError("SKU_SNAPSHOT_REQUIRES_REPEATABLE_READ_READ_ONLY")
    with session.no_autoflush:
        cache = SkuReadSnapshot.load(session, account_refs)
    session.info[CACHE_KEY] = (tx, cache)
    try:
        yield cache
    finally:
        session.info.pop(CACHE_KEY, None)


def active_snapshot(session):
    entry = session.info.get(CACHE_KEY)
    if entry is None:
        return None
    tx, cache = entry
    if session.get_transaction() is not tx or not tx.is_active:
        raise RuntimeError("SKU_SNAPSHOT_TRANSACTION_CHANGED")
    return cache
