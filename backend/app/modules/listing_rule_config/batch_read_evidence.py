"""Scoped read batching, enabled only in a verified read-only SKU snapshot."""

from __future__ import annotations

from collections import OrderedDict, defaultdict

from sqlalchemy import bindparam, func, select, text, tuple_


def _active(session):
    from app.modules.listing_rule_config.sku_read_snapshot import active_snapshot

    if not isinstance(getattr(session, "info", None), dict):
        return None
    return active_snapshot(session)


def identity(row):
    return row.source_account_ref, row.store_id, row.item_id


class BatchReads:
    def __init__(self, keys, *, allowed, size=50):
        keys = tuple(dict.fromkeys(keys))
        if not keys or not set(keys).issubset(allowed) or not 1 <= size <= 50:
            raise ValueError("LISTING_BATCH_SCOPE_INVALID")
        self.groups = {}
        for i in range(0, len(keys), size):
            group = keys[i : i + size]
            self.groups.update((key, group) for key in group)
        self.cache = OrderedDict()

    def read(self, key, kind, start, cutoff, loader, row_key):
        group = self.groups.get(key)
        if group is None:
            return None
        cache_key = kind, group, start, cutoff
        if cache_key not in self.cache:
            rows = defaultdict(list)
            for row in loader(group):
                k = row_key(row)
                if k not in group:
                    raise ValueError("LISTING_BATCH_ROW_SCOPE_MISMATCH")
                rows[k].append(row)
            self.cache[cache_key] = rows
            while len(self.cache) > 8:
                self.cache.popitem(last=False)
        self.cache.move_to_end(cache_key)
        return list(self.cache[cache_key].get(key, ()))


def configure_batch_reads(session, rows):
    snapshot = _active(session)
    if snapshot is None:
        raise RuntimeError("LISTING_BATCH_READ_ONLY_SNAPSHOT_REQUIRED")
    rows = tuple(rows)
    keys = tuple(identity(row) for row in rows)
    snapshot.batch_reads = BatchReads(keys, allowed=snapshot.mart)
    # Separate caches prevent cheap workflow lookups evicting large history windows.
    snapshot.workflow_batch_reads = BatchReads(keys, allowed=snapshot.mart)
    by_key = {identity(row): row.id for row in rows if getattr(row, "id", None) is not None}
    if len(set(by_key.values())) != len(by_key):
        raise ValueError("LISTING_BATCH_DUPLICATE_ID")
    snapshot.batch_ids_by_key = by_key
    snapshot.batch_keys_by_id = {value: key for key, value in by_key.items()}


def _batch(session):
    snapshot = _active(session)
    return getattr(snapshot, "batch_reads", None) if snapshot is not None else None


def read_history_rows(session, *, model, key, day_col, start, cutoff, fallback):
    batch = _batch(session)
    if batch is None:
        return fallback()

    # Read-only snapshots can share a bounded calendar-quarter lower bound.
    # The engine computes a different exact start for each Item; keying the
    # group cache on that exact date repeatedly loads the same peer histories.
    # Keep the original cutoff and filter each Item back to its exact window.
    query_start = (
        start.replace(month=((start.month - 1) // 3) * 3 + 1, day=1) if start is not None else None
    )

    def load(group):
        return _load_history_group(session, model, group, day_col, query_start, cutoff)

    rows = batch.read(key, model, query_start, cutoff, load, identity)
    if rows is None:
        return fallback()
    if start is None:
        return rows
    return [row for row in rows if start <= getattr(row, day_col.key) <= cutoff]


def read_monitor_rows(session, listing, *, start, cutoff, observation, raw):
    """Only extract the two JSONB fields used by the existing decision adapter."""
    key = identity(listing)
    parsed = raw.payload_json["final_observation"]["parsed_result"]
    signal = parsed["diagnostic"]["matchedSignal"]
    strike = parsed["hasStrikethrough"]

    def load(group):
        stmt = (
            select(observation, signal, strike)
            .outerjoin(raw, observation.raw_event_id == raw.id)
            .where(
                tuple_(
                    observation.source_account_ref, observation.store_id, observation.item_id
                ).in_(group),
                func.lower(observation.monitor_outcome).in_(("success", "check_ok")),
                observation.captured_at >= start,
                observation.captured_at < cutoff,
            )
            .order_by(observation.captured_at)
        )
        return session.execute(stmt).all()

    batch = _batch(session)
    if batch is not None:
        rows = batch.read(key, "monitor", start, cutoff, load, lambda row: identity(row[0]))
        if rows is not None:
            return rows
    return load((key,))


def read_meta(session, listing):
    snapshot = _active(session)
    if snapshot is None:
        return None
    key = identity(listing)
    if key not in snapshot.mart:
        raise ValueError("LISTING_META_SCOPE_MISMATCH")
    if not hasattr(snapshot, "listing_batch_meta"):
        args = {"accounts": sorted(snapshot.account_refs)}
        first = session.execute(
            text("""
            SELECT source_account_ref,store_id,item_id,first_wfs_available_date_la,date_source
            FROM public.listing_wfs_first_stock_la_locked
            WHERE source_account_ref IN :accounts
        """).bindparams(bindparam("accounts", expanding=True)),
            args,
        ).all()
        manual = session.execute(
            text("""
            SELECT source_account_ref,store_id,item_id
            FROM public.biz_listing_lifecycle_manual_states
            WHERE source_account_ref IN :accounts
        """).bindparams(bindparam("accounts", expanding=True)),
            args,
        ).all()
        dates = {}
        for row in first:
            k = tuple(row[:3])
            if k in dates:
                raise ValueError("LISTING_FIRST_STOCK_DUPLICATE")
            dates[k] = (row[3], row[4])
        snapshot.listing_batch_meta = dates, {tuple(row) for row in manual}
    dates, manual = snapshot.listing_batch_meta
    return dates.get(key, (None, None)), key in manual


def read_snapshot_scalar(session, *, namespace, key, loader, account_refs=None, listing=None):
    """Memoize exact read queries only within the verified read-only snapshot.

    The live writer never has this cache. Keep a bounded working set and cache
    missing rows as missing, not as positive evidence. Locking callers must
    bypass this function entirely.
    """
    snapshot = _active(session)
    if snapshot is None:
        return loader()
    if account_refs is not None and frozenset(account_refs) != snapshot.account_refs:
        return loader()
    if listing is not None and identity(listing) not in snapshot.mart:
        return loader()
    if not hasattr(snapshot, "scalar_reads"):
        snapshot.scalar_reads = OrderedDict()
    cache = snapshot.scalar_reads
    cache_key = (namespace, key)
    if cache_key not in cache:
        cache[cache_key] = loader()
        while len(cache) > 512:
            cache.popitem(last=False)
    cache.move_to_end(cache_key)
    return cache[cache_key]


def read_listing_scalar(session, *, listing_id, account_refs, loader):
    snapshot = _active(session)
    batch = _scalar_batch(session)
    if (
        snapshot is not None
        and batch is not None
        and frozenset(account_refs) == snapshot.account_refs
    ):
        key = snapshot.batch_keys_by_id.get(listing_id)
        if key is not None:
            from app.modules.data_pages.models import ListingManagementCurrentMart as M

            def load(group):
                return session.scalars(
                    select(M).where(
                        _group_predicate(M, group),
                        M.source_account_ref.in_(account_refs),
                    )
                ).all()

            rows = batch.read(key, "listing_scalar", None, None, load, identity)
            if rows is not None:
                row = _one_or_none(rows, "DUPLICATE_LISTING_IDENTITY")
                if row is not None and row.id != listing_id:
                    raise ValueError("LISTING_BATCH_IDENTITY_CHANGED")
                return row
    return read_snapshot_scalar(
        session,
        namespace="listing",
        key=(listing_id, frozenset(account_refs)),
        loader=loader,
        account_refs=account_refs,
    )


def read_archive_scalar(session, listing, loader):
    snapshot = _active(session)
    batch = _scalar_batch(session)
    key = identity(listing)
    if (
        snapshot is not None
        and batch is not None
        and snapshot.batch_ids_by_key.get(key) == listing.id
    ):
        group = batch.groups.get(key)
        if group is not None and all(k in snapshot.batch_ids_by_key for k in group):
            from app.modules.data_pages.models import ListingArchiveState as A

            def load(keys):
                ids = [snapshot.batch_ids_by_key[k] for k in keys]
                return session.scalars(select(A).where(A.listing_id.in_(ids))).all()

            rows = batch.read(
                key,
                "archive_scalar",
                None,
                None,
                load,
                lambda row: snapshot.batch_keys_by_id[row.listing_id],
            )
            return _one_or_none(rows, "DUPLICATE_ARCHIVE_STATE")
    return read_snapshot_scalar(
        session,
        namespace="archive",
        key=(listing.id, key),
        loader=loader,
        listing=listing,
    )


def read_rule_scalar(session, *, version, loader):
    return read_snapshot_scalar(session, namespace="rule", key=version, loader=loader)


# Explicit projections: the evaluator consumes these existing MART fields,
# not descriptions, images, trend JSON, or lineage payloads.
_HISTORY_COLUMNS = {
    "mart_daily_sales_item_day": (
        "source_account_ref",
        "store_id",
        "item_id",
        "business_date_la",
        "msku",
        "sales_qty",
        "sales_amount",
        "gross_profit_amount",
        "ad_spend_amount",
        "sem_ad_spend_amount",
        "cost_status",
        "missing_cost_codes_json",
        "sales_currency_code",
        "gross_profit_currency_code",
        "ad_spend_currency_code",
    ),
    "fact_walmart_listing_inventory_daily": (
        "source_account_ref",
        "store_id",
        "item_id",
        "snapshot_date_la",
        "wfs_available_quantity",
        "captured_at",
        "available_quantity",
    ),
}


def _group_predicate(model, group):
    # Factor identical account/store terms out of tuple IN. This gives the
    # existing per-item/date indexes a compact, indexable item-id predicate.
    from sqlalchemy import and_, or_

    stores = defaultdict(list)
    for account, store, item in group:
        stores[account, store].append(item)
    return or_(
        *(
            and_(
                model.source_account_ref == account,
                model.store_id == store,
                model.item_id.in_(items),
            )
            for (account, store), items in stores.items()
        )
    )


def _load_history_group(session, model, group, day_col, start, cutoff):
    names = _HISTORY_COLUMNS.get(getattr(model, "__tablename__", ""))
    stmt = select(*(getattr(model, name) for name in names)) if names else select(model)
    stmt = stmt.where(_group_predicate(model, group), day_col <= cutoff)
    if start is not None:
        stmt = stmt.where(day_col >= start)
    stmt = stmt.order_by(day_col)
    # SQLAlchemy Row exposes exactly the same field attributes consumed by
    # evaluate_rows. No lazy ORM loads, and no synthetic financial facts.
    return session.execute(stmt).all() if names else session.scalars(stmt).all()


def _scalar_batch(session):
    snapshot = _active(session)
    return getattr(snapshot, "workflow_batch_reads", None) if snapshot is not None else None


def _one_or_none(rows, reason):
    if len(rows) > 1:
        raise ValueError(reason)
    return rows[0] if rows else None


def read_current_stock(session, listing, fallback):
    batch = _scalar_batch(session)
    if batch is None:
        return fallback()
    from app.modules.clearance.repository import available_from_observation
    from app.modules.data_pages.models import WalmartListingInventoryDailyFact as M

    def load(group):
        keys = (M.source_account_ref, M.store_id, M.item_id)
        # Exactly the scalar query's latest-observation ordering, independently
        # for each identity. Deliberately no daily calculation cutoff here.
        ranked = (
            select(
                *keys,
                M.captured_at,
                M.wfs_available_quantity,
                func.row_number()
                .over(
                    partition_by=keys,
                    order_by=(M.captured_at.desc(), M.snapshot_date_la.desc()),
                )
                .label("rn"),
            )
            .where(_group_predicate(M, group))
            .subquery()
        )
        return session.execute(
            select(
                ranked.c.source_account_ref,
                ranked.c.store_id,
                ranked.c.item_id,
                ranked.c.captured_at,
                ranked.c.wfs_available_quantity,
            ).where(ranked.c.rn == 1)
        ).all()

    rows = batch.read(identity(listing), "latest_stock", None, None, load, identity)
    if rows is None:
        return fallback()
    return available_from_observation(listing, _one_or_none(rows, "DUPLICATE_LATEST_STOCK"))


def read_active_clearances(session, listing, fallback):
    batch = _scalar_batch(session)
    if batch is None:
        return fallback()
    import json

    def load(group):
        keys = [dict(zip(("a", "s", "i"), key, strict=True)) for key in group]
        return (
            session.execute(
                text("""
            SELECT c.* FROM biz_clearance_applications c
            JOIN jsonb_to_recordset(CAST(:keys AS jsonb)) AS k(a text,s text,i text)
              ON c.source_account_ref=k.a AND c.store_id=k.s AND c.item_id=k.i
            WHERE c.status IN ('pending','running')
        """),
                {"keys": json.dumps(keys)},
            )
            .mappings()
            .all()
        )

    rows = batch.read(
        identity(listing),
        "active_clearance",
        None,
        None,
        load,
        lambda row: (row["source_account_ref"], row["store_id"], row["item_id"]),
    )
    return fallback() if rows is None else rows


# Authority data is cached only within the existing verified read-only
# repeatable-read snapshot. Keep SKU peers outside the selected Listing batch
# eligible when their account is inside the original authorization scope.
def _authority_group(session, key):
    snapshot = _active(session)
    if snapshot is None or key[0] not in snapshot.account_refs:
        return None, None
    if not hasattr(snapshot, "authority_groups"):
        keys = sorted(set(snapshot.registry) | set(snapshot.manual_keys))
        keys = [k for k in keys if k[0] in snapshot.account_refs]
        groups = {}
        for i in range(0, len(keys), 100):
            group = tuple(keys[i : i + 100])
            groups.update((k, group) for k in group)
        snapshot.authority_groups = groups
        snapshot.authority_rows = {}
    return snapshot, snapshot.authority_groups.get(key)


def _authority_rows(snapshot, group, namespace, loader, row_key):
    cache_key = namespace, group
    if cache_key not in snapshot.authority_rows:
        indexed = defaultdict(list)
        for row in loader(group):
            key = row_key(row)
            if key not in group:
                raise ValueError("LISTING_AUTHORITY_SCOPE_MISMATCH")
            indexed[key].append(row)
        snapshot.authority_rows[cache_key] = indexed
    return snapshot.authority_rows[cache_key]


def read_authority_item(
    session, key, model, fallback, *, filters=(), order_by=(), many=False, latest=False
):
    snapshot, group = _authority_group(session, key)
    if group is None:
        return fallback()

    def load(keys):
        stmt = select(model).where(_group_predicate(model, keys), *filters)
        if order_by:
            stmt = stmt.order_by(*order_by)
        return session.scalars(stmt).all()

    # Callers below use a single fixed query shape per model. Namespace includes
    # the shape so filtered events cannot be reused as an unfiltered read.
    namespace = (model, tuple(map(str, filters)), tuple(map(str, order_by)), many, latest)
    rows = _authority_rows(snapshot, group, namespace, load, identity).get(key, ())
    if many:
        return list(rows)
    if latest:
        return rows[0] if rows else None
    return _one_or_none(rows, "DUPLICATE_LISTING_AUTHORITY")


def read_authority_registry(session, key, model, registry_model, reg, fallback):
    if reg is None:
        return None
    snapshot, group = _authority_group(session, key)
    if group is None:
        return fallback()

    def load(keys):
        return session.execute(
            select(
                model,
                registry_model.source_account_ref,
                registry_model.store_id,
                registry_model.item_id,
            )
            .join(registry_model, model.registry_id == registry_model.id)
            .where(_group_predicate(registry_model, keys))
        ).all()

    rows = _authority_rows(
        snapshot, group, (model, "registry"), load, lambda row: tuple(row[1:4])
    ).get(key, ())
    row = _one_or_none(rows, "DUPLICATE_REGISTRY_AUTHORITY")
    if row is None:
        return None
    if row[0].registry_id != reg.id:
        raise ValueError("LISTING_AUTHORITY_REGISTRY_MISMATCH")
    return row[0]
