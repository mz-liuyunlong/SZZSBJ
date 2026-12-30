"""Account ownership is independent from listing coverage. No provider calls."""

from collections import defaultdict

from sqlalchemy import text

PLATFORM = "(platform_code_raw='10008' OR lower(platform_code) IN ('walmart','10008'))"


def normalize(value):
    return " ".join(str(value or "").casefold().split())


def directory(db, account):
    names = defaultdict(set)
    stores = set()
    for sid, name in db.execute(
        text(
            "SELECT store_id,store_name FROM dim_lingxing_stores "
            "WHERE source_account_ref=:account AND " + PLATFORM
        ),
        {"account": account},
    ):
        if sid and sid.strip():
            stores.add(sid)
            if normalize(name):
                names[normalize(name)].add(sid)
    return names, stores


def resolve(names, sellers, explicit=()):
    """Require unanimous exact names or an explicit id. Never choose among homonyms."""
    ids = {str(s).strip() for s in explicit if s and str(s).strip()}
    for name in {normalize(s) for s in sellers} - {""}:
        possible = names.get(name, set())
        if len(possible) != 1:
            return None, "ambiguous"
        ids.update(possible)
    if len(ids) > 1:
        return None, "ambiguous"
    return (ids.pop(), "confirmed") if ids else (None, "unmapped")


def item_owners(db, account, rows, names, stores):
    evidence = defaultdict(set)
    explicit = defaultdict(set)
    for r in rows:
        aid = str(r.get("advertiserId") or r.get("advertiser_id") or "").strip()
        evidence[aid].add(r.get("mpSellerName"))
        explicit[aid].update([r.get("storeId"), r.get("store_id")])
    blocked = set()
    for aid, sid, confirmed, status in db.execute(
        text("""
        SELECT a.advertiser_id,a.store_id,m.store_id,m.mapping_status
        FROM dim_walmart_advertisers a LEFT JOIN biz_walmart_ad_account_store_mapping m
          ON a.source_account_ref=m.source_account_ref AND a.advertiser_id=m.advertiser_id

        WHERE a.source_account_ref=:account
    """),
        dict(account=account),
    ):
        if status == "rejected" or (confirmed and status != "confirmed"):
            blocked.add(aid)
        explicit[aid].update([sid, confirmed])
    result = {}
    for aid, sellers in evidence.items():
        sid, state = resolve(names, sellers, explicit[aid])
        if aid in blocked or (sid and sid not in stores):
            sid, state = None, "ambiguous"
        result[aid] = (sid, state)
    return result


def mark_conflicts(db, account, day, owners):
    """Flag the first page reference, never the source blob. Recompute on sibling replay."""
    conflicts = [aid for aid, (_, state) in owners.items() if state == "ambiguous"]
    params = dict(account=account, day=day, ids=conflicts, scope=list(owners))
    if conflicts and db.scalar(
        text("""
        SELECT EXISTS (SELECT 1 FROM gov_walmart_ad_daily_coverage g
          JOIN biz_walmart_ad_account_store_mapping m USING (source_account_ref,advertiser_id)
          WHERE g.source_account_ref=:account AND g.business_date_la=:day
          AND g.published_at IS NOT NULL AND g.row_count>0 AND m.mapping_status='confirmed'
          AND g.advertiser_id=ANY(CAST(:ids AS text[]))
          AND jsonb_typeof(g.pages->0) IS DISTINCT FROM 'object')
    """),
        params,
    ):
        from .data_pages_real_sync import DataPagesRealSyncError

        raise DataPagesRealSyncError("ADS_CONFLICT_MISSING_PAGE_REFERENCE")
    db.execute(
        text("""
        UPDATE gov_walmart_ad_daily_coverage
        SET pages=CASE WHEN advertiser_id=ANY(CAST(:ids AS text[]))
          THEN jsonb_set(pages,'{0,store_conflict}','true'::jsonb)
          ELSE pages #- '{0,store_conflict}' END
        WHERE source_account_ref=:account AND business_date_la=:day
        AND advertiser_id=ANY(CAST(:scope AS text[]))
        AND published_at IS NOT NULL AND jsonb_typeof(pages->0)='object'
        AND (advertiser_id=ANY(CAST(:ids AS text[])))
            IS DISTINCT FROM coalesce(pages#>>'{0,store_conflict}'='true',false)
    """),
        params,
    )


def check_history(db, aid, day, store, *, account="primary", require=False):
    """Current published blob references win over obsolete observations."""
    from .ad_campaign_data import InvalidReport

    p = dict(account=account, aid=aid, day=day)
    refs = db.execute(
        text("""
        SELECT ad_type,pages,row_count,ad_spend_amount FROM gov_walmart_ad_daily_coverage
        WHERE source_account_ref=:account AND business_date_la=:day AND advertiser_id=:aid
        AND published_at IS NOT NULL AND ad_type IN ('sp','sb','sv')
    """),
        p,
    ).all()
    active = set()
    required = set()
    for kind, pages, count, spend in refs:
        parser = f"walmart_ad_item_{kind}_list"
        for page in pages or []:
            if isinstance(page, dict) and page.get("store_conflict"):
                raise InvalidReport("historical seller conflict")
            if isinstance(page, dict) and page.get("id"):
                active.add((parser, str(page["id"])))
        if count and (require or spend):
            required.add(parser)
    # Legacy facts can predate coverage, or have only a sibling report published.
    # A previous SKU is never evidence that today's paid row belongs to this shop.
    if require:
        required.update(
            db.scalars(
                text("""
                SELECT DISTINCT 'walmart_ad_item_'||ad_type||'_list'
                FROM fact_walmart_ad_item_sp_daily
                WHERE source_account_ref=:account AND business_date_la=:day AND advertiser_id=:aid
                  AND store_id IS DISTINCT FROM :store AND ad_spend_amount IS DISTINCT FROM 0
            """),
                dict(p, store=store),
            )
        )
    witnesses = set()
    witnessed_pages = set()
    names = None
    rows = db.execute(
        text("""
        SELECT DISTINCT source_interface,source_blob_id,payload_json->>'mpSellerName',
                        payload_json->>'storeId',payload_json->>'store_id'
        FROM dwd_walmart_ad_source_observations
        WHERE source_account_ref=:account AND business_date_la=:day
        AND (btrim(payload_json->>'advertiserId')=:aid
          OR btrim(payload_json->>'advertiser_id')=:aid)
    """),
        p,
    )
    for parser, blob, seller, first, second in rows:
        if active and (parser, str(blob)) not in active:
            continue
        if not any(normalize(x) for x in (seller, first, second)):
            continue
        if names is None:
            names, _ = directory(db, account)
        if resolve(names, [seller], [first, second]) != (store, "confirmed"):
            raise InvalidReport("historical seller conflict")
        if (parser, str(blob)) in active:
            witnesses.add(parser)
            witnessed_pages.add((parser, str(blob)))
    for parser, _ in active - witnessed_pages:
        witnesses.discard(parser)
    if required - witnesses and db.scalar(
        text("""
        SELECT EXISTS(SELECT FROM fact_walmart_ad_item_sp_daily
        WHERE source_account_ref=:account AND business_date_la=:day AND advertiser_id=:aid
          AND ('walmart_ad_item_'||ad_type||'_list')=ANY(:missing)
          AND store_id IS DISTINCT FROM :store AND ad_spend_amount IS DISTINCT FROM 0)
    """),
        dict(p, missing=list(required - witnesses), store=store),
    ):
        raise InvalidReport("missing historical seller evidence")

    from .ad_spend_guard import check_paid_lines

    check_paid_lines(db, p, store, active, names)


def validate_day(db, day, aid=None):
    from .ad_campaign_data import InvalidReport
    from .ad_spend_guard import paid_conflicts

    if paid_conflicts(db, "primary", day, day, aid):
        raise InvalidReport("historical paid store conflict")

    for advertiser, store in db.execute(
        text("""
        SELECT DISTINCT g.advertiser_id,m.store_id FROM gov_walmart_ad_daily_coverage g
        JOIN biz_walmart_ad_account_store_mapping m USING(source_account_ref,advertiser_id)
        WHERE g.source_account_ref='primary' AND g.business_date_la=:day
        AND (CAST(:aid AS text) IS NULL OR g.advertiser_id=:aid)
        AND g.published_at IS NOT NULL AND m.mapping_status='confirmed'
    """),
        dict(day=day, aid=aid),
    ):
        check_history(db, advertiser, day, store)


def shared_dates(db, aid):
    return db.scalars(
        text("""
        SELECT DISTINCT m.business_date_la FROM mart_ads_campaign_daily m
        JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id
        WHERE c.source_account_ref='primary' AND c.advertiser_id=:aid
        AND c.store_id IS NULL AND m.metric_source='adItems'
        ORDER BY 1
    """),
        dict(aid=aid),
    ).all()


def check_shared(db, aid, store):
    for other in shared_dates(db, aid):
        check_history(db, aid, other, store, require=True)
