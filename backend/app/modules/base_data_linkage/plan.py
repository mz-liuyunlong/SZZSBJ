"""Account-scoped setup and history planning. Never changes a financial fact."""

from __future__ import annotations

import argparse
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.history import seed_account
from app.modules.base_data_linkage.task_center import (
    INTERFACE_KEY,
    PROVIDER,
    SCHEDULE,
    ready_processor,
    stage_registration,
)


def enqueue_rule_boundaries(session: Session, account: str) -> None:
    """An active interval can start or end without another UPDATE on that day."""
    now = q._now(session)
    row = session.execute(
        text("""
        SELECT max(t) AS boundary FROM (
          SELECT effective_from AS t FROM ref_product_pricing_rule_versions
          WHERE source_account_ref=:account AND rule_key='product_management'
            AND is_active AND effective_from<=:at
          UNION ALL
          SELECT effective_to AS t FROM ref_product_pricing_rule_versions
          WHERE source_account_ref=:account AND rule_key='product_management'
            AND is_active AND effective_to<=:at
        ) b
    """),
        {"account": account, "at": now},
    ).scalar_one()
    if row is not None:
        q.record_intent(
            session,
            source_account_ref=account,
            source_kind="wfs_standard",
            source_event_key=f"pricing-boundary:{row.timestamp():.6f}",
            old_scope=None,
            new_scope=q.ImpactScope(account_wide=True),
        )


def _history_bases(session, account, store, orders):
    """Check the recorded LA-day standard, never today's catalog price."""
    from app.modules.warehouse_wfs.history_fee_basis import BASE_UNIT_SQL

    days = sorted({o.day for o in orders.values() if o.day is not None})
    if not days:
        return {}
    rows = session.execute(
        text(f"""
        SELECT item_id, trim(msku), business_date_la, min({BASE_UNIT_SQL})
        FROM mart_daily_sales_item_day d
        WHERE source_account_ref=:ac AND store_id=:st AND business_date_la=ANY(:days)
          AND lower(trim(coalesce(platform_code,'walmart'))) IN ('walmart','10008')
        GROUP BY 1,2,3
        HAVING count(*)=1 AND min(wfs_fee_currency_code)='USD'
          AND min(wfs_fee_expected_unit_amount)>0
          AND min(wfs_low_price_surcharge_amount) BETWEEN 0 AND min(cost_quantity)
          AND min(wfs_low_price_surcharge_amount)=trunc(min(wfs_low_price_surcharge_amount))
    """),
        dict(ac=account, st=store, days=days),
    )
    return {(item, sku, day): fee for item, sku, day, fee in rows if fee is not None}


def _history_orders(
    c, e, r, orders, bases, base=None, standard_item=None, *, isolate_missing=False
):
    """Match by item, MSKU and order. Quarantine known conflicting days."""
    from decimal import ROUND_HALF_UP, Decimal

    from app.modules.product_management.calculations import wfs_low_price_surcharge_usd

    if base is None:
        base = e.standard_unit_fee
    valid = {}
    blocked = set()
    sku = e.msku.strip()
    for x in r.order_samples:
        key = (e.item_id, sku, x.platform_order_no)
        o = orders.get(key)
        if o is None or o.day is None:
            continue
        if isolate_missing and x.retail_unit_price_usd is None:
            # Missing proof cannot cast a vote or erase an independent order.
            continue
        extra = wfs_low_price_surcharge_usd(
            x.retail_unit_price_usd, standard_item=standard_item is not False
        )
        if (
            o.qty != x.sales_units
            or o.qty <= 0
            or x.retail_unit_price_usd is None
            or not x.retail_unit_price_usd.is_finite()
            or extra is None
            or (extra and standard_item is None)
            or x.unit_fee <= extra
            or o.settlement_date != x.settlement_date
            or o.day > o.settlement_date
            or not c.window_start <= o.settlement_date <= c.window_end
            or o.settlement_date > e.business_as_of_date
            or (bases is not None and bases.get((e.item_id, sku, o.day)) != base)
            or (o.actual_fee_amount / o.qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            != x.unit_fee
        ):
            blocked.add(o.day)
        else:
            valid[key] = o
    return {key: o for key, o in valid.items() if o.day not in blocked}


def _snapshot_matches(c, e, r, base, standard_item):
    """Verify the complete settlement snapshot before matching sales."""

    from app.modules.warehouse_wfs.anomaly_detection import WfsStandardFee, detect_wfs_anomalies

    if (
        base <= 0
        or e.is_backtest
        or e.collection_id != c.id
        or e.source_account_ref != c.source_account_ref
        or e.store_id != c.store_id
        or e.msku != r.msku
        or r.source_account_ref != c.source_account_ref
        or r.store_id != c.store_id
        or e.fee_scope_status != "verified_wfs"
        or r.fee_scope_status != "verified_wfs"
        or not e.latest_settlement_date
        or not e.business_as_of_date
        or not c.window_start <= e.latest_settlement_date <= c.window_end
        or e.latest_settlement_date > e.business_as_of_date
        or not e.standard_unit_fee.is_finite()
        or e.standard_unit_fee <= 0
        or not e.actual_unit_fee.is_finite()
        or e.actual_unit_fee <= 0
        or not r.order_samples
        or r.skipped_no_qty
        or e.sample_orders != len(r.order_samples)
        or e.sample_units != r.sample_units
    ):
        return False

    standard = WfsStandardFee(
        e.source_account_ref,
        e.store_id,
        e.msku,
        base,
        e.standard_fee_source,
        e.rule_version,
        low_price_surcharge_applicable=standard_item,
    )
    replay = detect_wfs_anomalies([r], [standard], as_of=e.business_as_of_date, min_sample_units=1)
    pairs = (*replay.candidates, *replay.normal_evidence)
    if len(pairs) != 1:
        return False
    x = pairs[0]
    if e.evidence_status != "STALE" and (
        (e.evidence_status == "NO_OVERCHARGE") != bool(replay.normal_evidence)
    ):
        return False
    return (
        x.actual_unit_fee == e.actual_unit_fee
        and x.standard_unit_fee == e.standard_unit_fee
        and x.unit_overcharge == e.unit_fee_diff
        and x.mode_count == e.mode_count
        and x.latest_settlement_date == e.latest_settlement_date
        and x.theoretical_overcharge == e.theoretical_overcharge
        and x.net_sample_difference == e.net_sample_difference
    )


def restore_archived_collections(session, account, collections, scope, until):
    """Explicit archive replay only. No collector or scheduler is invoked."""
    from app.modules.warehouse_wfs.settled_basis import archive_run

    return archive_run(session, account, collections, scope, until, write=True)


def preview_archived_collections(session, account, collections, scope, until):
    from app.modules.warehouse_wfs.settled_basis import archive_run

    return archive_run(session, account, collections, scope, until, write=False)


def restore_collection(
    session: Session, account: str, collection_id: UUID, *, _bill_sink=None
) -> tuple[int, int]:
    """Replay prior immutable evidence only. Never infer old dimensions from today's SKU."""
    from app.modules.warehouse_wfs.fee_detection import resolve_wfs_fees
    from app.modules.warehouse_wfs.models import WfsFeeDetectionEvidence as Evidence
    from app.modules.warehouse_wfs.models import WfsSettlementCollection as Collection
    from app.modules.warehouse_wfs.operating_rates import (
        matched_orders,
        observe,
        save_batch,
    )
    from app.modules.warehouse_wfs.settlement_repository import (
        WfsSettlementRepository,
        rate_batch_candidate,
    )

    c = session.scalar(
        select(Collection).where(
            Collection.source_account_ref == account, Collection.id == collection_id
        )
    )
    from app.modules.base_data_linkage.release_policy import allow_wfs_period_write

    if not allow_wfs_period_write() and _bill_sink is None:
        raise RuntimeError("WFS_PERIOD_PAUSED")
    if c is None or not rate_batch_candidate(c):
        raise ValueError("WFS_COLLECTION_NOT_VERIFIED")
    raw = WfsSettlementRepository(session).list_rows(
        source_account_ref=account,
        store_id=c.store_id,
        start_date=c.window_start,
        end_date=c.window_end,
        collection_id=c.id,
    )
    resolved = {r.msku: r for r in resolve_wfs_fees(list(raw), min_sample_units=1)}
    orders = matched_orders(session, account, c.store_id, c.id)
    observations = []
    held = 0
    from app.modules.warehouse_wfs.history_fee_basis import (
        legacy_review,
        review_days,
        reviewed_orders,
    )

    bases = None
    booked = None
    for e in session.scalars(
        select(Evidence)
        .where(
            Evidence.source_account_ref == account,
            Evidence.collection_id == c.id,
            Evidence.store_id == c.store_id,
            Evidence.is_backtest.is_(False),
        )
        .order_by(Evidence.item_id, Evidence.msku)
    ):
        if (getattr(e, "rule_version", "") or "").endswith(":history-bill-v2"):
            # The explicit archive reader checks these against raw statement lines again.
            continue
        review = legacy_review(e)
        if (
            e.fee_scope_status != "verified_wfs"
            or not review
            and e.evidence_status not in ("NO_OVERCHARGE", "OVERCHARGE_CANDIDATE", "STALE")
        ):
            held += 1
            continue
        r = resolved.get(e.msku)
        if not r or not r.order_samples or not e.business_as_of_date:
            held += 1
            continue
        from app.modules.product_management.calculations import (
            WFS_LOW_PRICE_RULE_VERSION,
            WFS_LOW_PRICE_SURCHARGE_USD,
            wfs_low_price_surcharge_usd,
        )

        stale = e.evidence_status == "STALE"
        low = any(
            wfs_low_price_surcharge_usd(x.retail_unit_price_usd, standard_item=True)
            for x in r.order_samples
        )
        base, standard_item = e.standard_unit_fee, None
        if review:
            # Reproduce the original unpriced snapshot first. A legacy candidate
            # may only be an ordinary low-price charge under today's comparison.
            if not _snapshot_matches(c, e, r, base, None):
                held += 1
                continue
            if booked is None:
                booked = review_days(session, account, c.store_id, orders)
            standard_item = True if low else None
        elif stale or low:
            priced = (getattr(e, "rule_version", "") or "").startswith(
                WFS_LOW_PRICE_RULE_VERSION + ":"
            )
            options = [(base, True if priced else None)]
            if low and priced:
                # Standard in a priced snapshot may already include the selected order's add-on.
                options.append((base - WFS_LOW_PRICE_SURCHARGE_USD, True))
            matches = [(b, kind) for b, kind in options if _snapshot_matches(c, e, r, b, kind)]
            if not matches:
                held += 1
                continue
            if bases is None:
                bases = _history_bases(session, account, c.store_id, orders)
            if len(matches) != 1:
                held += 1
                continue
            base, standard_item = matches[0]
        from app.modules.warehouse_wfs.history_archive import active as archive_active

        archive_index = archive_active(session)
        if review and archive_index is not None:
            archive_index.review_ok.add((str(c.id), e.item_id, e.msku.strip()))
        eligible = _history_orders(
            c,
            e,
            r,
            orders,
            None if review else (bases if stale or low else None),
            base,
            standard_item,
            isolate_missing=archive_active(session) is not None,
        )
        if review:
            eligible, standard_item = reviewed_orders(e, r, eligible, booked, bill_vote=True)
        if not eligible:
            held += 1
            continue
        count = observe(
            session,
            actual=r,
            item=e.item_id,
            standard=base,
            standard_item=standard_item,
            evidence=e.id,
            orders=eligible,
            as_of=e.business_as_of_date,
            batch=observations,
        )
        if not count:
            held += 1
    for vote in observations:
        vote["_origin"] = c.id
    if _bill_sink is not None:
        _bill_sink.extend(observations)
        return 0, held
    return save_batch(session, account, c.store_id, observations), held


def main() -> None:
    from app.db.session import get_session_factory

    parser = argparse.ArgumentParser()
    parser.add_argument("--account", required=True)
    parser.add_argument("--plan-key", help="enqueue full operating history once per key")
    parser.add_argument("--collection", type=UUID, action="append")
    parser.add_argument("--local-capture", action="store_true")
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--schedule", action="store_true")
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    from app.modules.base_data_linkage.release_policy import local_linkage_enabled

    if args.commit and not local_linkage_enabled():
        raise RuntimeError("LOCAL_DEV_ONLY")
    account = q._key(args.account, 128)
    with get_session_factory()() as session:
        if args.local_capture:
            if not local_linkage_enabled():
                raise RuntimeError("LOCAL_DEV_ONLY")
            session.execute(text("SET LOCAL lock_timeout = '3s'"))
            for table in (
                "dwd_lingxing_sku_product_info_current",
                "dwd_lingxing_sku_identity_index",
                "products",
                "dim_walmart_listings",
                "fact_lingxing_fx_rate",
                "ref_product_pricing_rule_versions",
                "ref_store_commission_rule_versions",
            ):
                session.execute(
                    text(f"ALTER TABLE public.{table} ENABLE TRIGGER trg_base_data_capture")
                )
        if args.register or args.schedule:
            print("registered", stage_registration(session, accounts=frozenset({account})))
        for cid in args.collection or []:
            added, held = restore_collection(session, account, cid)
            print(cid, "new days", added, "held identities", held)
        if args.plan_key:
            print("intent", seed_account(session, account=account, plan_key=args.plan_key))
        if args.schedule:
            if ready_processor() is None:
                raise RuntimeError("BASE_LINKAGE_CONSUMER_NOT_READY")
            interface = session.scalar(
                text("""
              UPDATE gov_integration_interfaces SET outbound_enabled=true
              WHERE provider=:provider AND interface_key=:key RETURNING id
            """),
                {"provider": PROVIDER, "key": INTERFACE_KEY},
            )
            updated = session.scalar(
                text("""
               UPDATE gov_integration_sync_configs SET is_enabled=true,schedule_enabled=true,
                  schedule_cron=:schedule,schedule_timezone='UTC',next_run_at=now()
               WHERE interface_id=:id AND source_account_ref=:account RETURNING id
            """),
                dict(schedule=SCHEDULE, id=interface, account=account),
            )
            if not updated:
                raise ValueError("BASE_LINKAGE_CONFIG_MISSING")
        if args.commit:
            session.commit()
            print("committed")
        else:
            session.rollback()
            print("preview rolled back")


if __name__ == "__main__":
    main()
