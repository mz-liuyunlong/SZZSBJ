"""Local publication and ownership checks shared by sales, recovery and settlement."""

import logging
from collections import defaultdict
from uuid import UUID

from sqlalchemy import text


def _blob_ids(values):
    ids = set()
    for value in values:
        try:
            ids.add(UUID(value))
        except ValueError:
            continue
    return list(ids)


def published_pending(db, account, day, amount):
    """Only isolate a reconciled SP/SB/SV snapshot. Never waive a missing source."""
    valid = db.scalar(
        text("""
        WITH facts AS (
          SELECT advertiser_id,ad_type,count(*) n,sum(ad_spend_amount) spend,
            sum(ad_spend_amount) FILTER (WHERE store_id IS NULL OR item_id IS NULL) pending,
            bool_and(ad_spend_amount IS NOT NULL AND ad_spend_amount >= 0
              AND ad_spend_currency_code IS NOT DISTINCT FROM 'USD') valid
          FROM fact_walmart_ad_item_sp_daily
          WHERE source_account_ref=:account AND business_date_la=:day GROUP BY 1,2
        ), reports AS (
          SELECT advertiser_id,ad_type,row_count,ad_spend_amount,currency_code,pages,published_at,
                 count(*) OVER (PARTITION BY advertiser_id) types
          FROM gov_walmart_ad_daily_coverage
          WHERE source_account_ref=:account AND business_date_la=:day
        )
        SELECT sum(f.pending)=:amount AND bool_and(
          g.published_at IS NOT NULL AND g.types=3 AND g.ad_type IN ('sp','sb','sv')
          AND g.currency_code IS NOT DISTINCT FROM 'USD'
          AND g.row_count IS NOT DISTINCT FROM coalesce(f.n,0)
          AND g.ad_spend_amount IS NOT DISTINCT FROM coalesce(f.spend,0)
          AND (f.n IS NULL OR (f.valid AND nullif(g.pages#>>'{0,id}','') IS NOT NULL)))
        FROM facts f FULL JOIN reports g USING(advertiser_id,ad_type)
    """),
        dict(account=account, day=day, amount=amount),
    )
    if valid:
        logging.getLogger(__name__).warning(
            "ads_store_allocation_pending account=%s day=%s amount=%s", account, day, amount
        )
    return valid


def paid_conflicts(db, account, start, end, advertiser=None):
    """Identify disputed paid batches in bulk, without rewriting historical facts.

    Use the live page references only. Absence of a mapping is not itself a
    contradiction. A conflicting store cannot be used even with a valid MSKU.
    """
    from .ad_store import directory, normalize, resolve

    params = dict(account=account, start=start, end=end, aid=advertiser)
    rows = db.execute(
        text("""
        WITH paid AS (
          SELECT source_account_ref,business_date_la,advertiser_id,ad_type,
                 array_agg(DISTINCT store_id) stores
          FROM fact_walmart_ad_item_sp_daily
          WHERE source_account_ref=:account AND business_date_la BETWEEN :start AND :end
            AND ad_spend_amount>0 AND nullif(btrim(store_id),'') IS NOT NULL
            AND (CAST(:aid AS text) IS NULL OR advertiser_id=:aid)
          GROUP BY 1,2,3,4
        )
        SELECT p.business_date_la,p.advertiser_id,p.ad_type,p.stores,m.mapping_status,
               m.store_id,a.store_id,CASE WHEN g.published_at IS NOT NULL THEN g.pages END
        FROM paid p
        LEFT JOIN gov_walmart_ad_daily_coverage g
          USING(source_account_ref,business_date_la,advertiser_id,ad_type)
        LEFT JOIN biz_walmart_ad_account_store_mapping m USING(source_account_ref,advertiser_id)
        LEFT JOIN dim_walmart_advertisers a USING(source_account_ref,advertiser_id)
    """),
        params,
    ).all()
    active = {}
    owners = defaultdict(set)
    observed = defaultdict(set)
    disputed = set()
    for day, aid, kind, stores, status, mapped, direct, pages in rows:
        key = (day, aid, kind)
        observed[day, aid].update(stores)
        owners[key].update(x for x in (direct, mapped if status == "confirmed" else None) if x)
        if status == "rejected" or (mapped and status != "confirmed"):
            disputed.add(key)
        for page in pages or ():
            if not isinstance(page, dict):
                continue
            if page.get("store_conflict"):
                disputed.add(key)
            if page.get("id"):
                active[day, aid, f"walmart_ad_item_{kind}_list", str(page["id"])] = key
    if active:
        names, _ = directory(db, account)
        for day, aid, parser, blob, name, sid, alias in db.execute(
            text("""
            SELECT DISTINCT business_date_la,
                btrim(coalesce(payload_json->>'advertiserId',payload_json->>'advertiser_id')),
                source_interface,source_blob_id,payload_json->>'mpSellerName',
                payload_json->>'storeId',payload_json->>'store_id'
            FROM dwd_walmart_ad_source_observations
            WHERE source_account_ref=:account AND business_date_la BETWEEN :start AND :end
              AND source_interface IN ('walmart_ad_item_sp_list','walmart_ad_item_sb_list',
                                        'walmart_ad_item_sv_list')
              AND source_blob_id=ANY(CAST(:blobs AS uuid[]))
        """),
            dict(params, blobs=_blob_ids(key[3] for key in active)),
        ):
            key = active.get((day, aid, parser, str(blob)))
            if not key or not any(normalize(x) for x in (name, sid, alias)):
                continue
            owner, state = resolve(names, [name], [sid, alias])
            if state != "confirmed":
                disputed.add(key)
            if owner:
                owners[key].add(owner)
    result = {}
    for day, aid, kind, stores, *_ in rows:
        key = (day, aid, kind)
        expected = owners[key] or observed[day, aid]
        if key in disputed or set(stores) != expected or len(expected) != 1:
            result[key] = set(stores) | expected
    return result


def check_paid_lines(db, params, store, active, names):
    """Paid transfers from NULL need the actual source line, not a page-level witness."""
    from .ad_campaign_data import InvalidReport
    from .ad_daily import REPORTS, validate_row
    from .ad_store import resolve
    from .data_pages_real_sync import DataPagesRealSyncError, _ad_identity_hash, _field

    paid = db.execute(
        text("""
        SELECT ad_type,source_line_hash,source_key,campaign_id,ad_group_id,ad_item_id,item_id,
               ad_spend_amount,ad_spend_currency_code
        FROM fact_walmart_ad_item_sp_daily
        WHERE source_account_ref=:account AND business_date_la=:day AND advertiser_id=:aid
          AND store_id IS DISTINCT FROM :store AND ad_spend_amount IS DISTINCT FROM 0
    """),
        dict(params, store=store),
    ).all()
    if not paid:
        return
    expected = {(r.ad_type, r.source_line_hash): tuple(r[2:]) for r in paid}
    found = set()
    parsers = {v.parser: k for k, v in REPORTS.items()}
    for parser, blob, payload in db.execute(
        text("""
        SELECT source_interface,source_blob_id,payload_json
        FROM dwd_walmart_ad_source_observations
        WHERE source_account_ref=:account AND business_date_la=:day
          AND source_blob_id=ANY(CAST(:blobs AS uuid[]))
          AND (btrim(payload_json->>'advertiserId')=:aid
               OR btrim(payload_json->>'advertiser_id')=:aid)
    """),
        dict(params, blobs=_blob_ids(blob for _, blob in active)),
    ):
        if (parser, str(blob)) not in active:
            continue
        kind = parsers[parser]
        key = (kind.lower(), _ad_identity_hash(payload))
        if key not in expected:
            continue
        try:
            amount = validate_row(payload, kind, params["aid"])
        except DataPagesRealSyncError as exc:
            raise InvalidReport("invalid historical paid line") from exc
        identity = tuple(
            _field(payload, field)
            for field in ("key", "campaignId", "adGroupId", "adItemId", "itemId")
        )
        if (
            resolve(
                names or {},
                [payload.get("mpSellerName")],
                [payload.get("storeId"), payload.get("store_id")],
            )
            != (store, "confirmed")
            or (*identity, amount, "USD") != expected[key]
        ):
            raise InvalidReport("historical paid line mismatch")
        found.add(key)
    if found != expected.keys():
        raise InvalidReport("missing historical paid line evidence")
