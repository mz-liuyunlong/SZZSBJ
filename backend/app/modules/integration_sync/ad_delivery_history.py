"""Observed settings only. Never use a report date as a bid change timestamp."""

import hashlib
import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import text

from .ad_campaign_data import InvalidReport
from .ad_delivery_contract import number


def remember(db, kind, observations):
    if not observations:
        return
    # Lock in key order even before the first version exists. Identical prices
    # advance the observation fence without modifying immutable history rows.
    fresh = set(
        db.scalars(
            text("""
        INSERT INTO gov_ads_bid_watermark AS w
        (source_account_ref,object_type,object_key,last_seen_at)
        SELECT 'primary',:kind,k,ts FROM unnest(CAST(:keys AS text[]),
          CAST(:times AS timestamptz[])) u(k,ts) ORDER BY k
        ON CONFLICT(source_account_ref,object_type,object_key)
        DO UPDATE SET last_seen_at=excluded.last_seen_at
        WHERE w.last_seen_at<excluded.last_seen_at RETURNING object_key
    """),
            dict(kind=kind, keys=list(observations), times=[x[0] for x in observations.values()]),
        )
    )
    old = {
        k: (i, v, t, s)
        for k, i, v, t, s in db.execute(
            text("""
        SELECT object_key,id,version,valid_from,snapshot FROM hist_ads_config_version
        WHERE source_account_ref='primary' AND object_type=:kind AND valid_until IS NULL
        AND object_key=ANY(:keys) FOR UPDATE
    """),
            dict(kind=kind, keys=list(observations)),
        )
    }
    close = []
    new = []
    for key, (ts, blob, values) in observations.items():
        oid, version, last, prior = old.get(key, (None, 0, None, {}))
        if key not in fresh or (last and ts <= last):
            continue
        snapshot = prior | {k: v for k, v in values.items() if v is not None and v != ""}
        if snapshot == prior:
            continue
        if oid:
            close.append(dict(id=oid, ts=ts))
        raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
        changes = {
            k: {"from": prior.get(k), "to": v} for k, v in snapshot.items() if prior.get(k) != v
        }
        new.append(
            dict(
                kind=kind,
                key=key,
                v=version + 1,
                ts=ts,
                blob=blob,
                digest=hashlib.sha256(raw.encode()).hexdigest(),
                raw=raw,
                diff=json.dumps(changes),
            )
        )
    if close:
        db.execute(text("UPDATE hist_ads_config_version SET valid_until=:ts WHERE id=:id"), close)
    if new:
        db.execute(
            text("""
        INSERT INTO hist_ads_config_version
         (source_account_ref,object_type,object_key,version,observed_at,valid_from,origin,
          source_blob_id,config_hash,snapshot,changes)
        VALUES ('primary',:kind,:key,:v,:ts,:ts,'lingxing',:blob,:digest,
                CAST(:raw AS jsonb),CAST(:diff AS jsonb))
        """),
            new,
        )


def price(v):
    x = number(v)
    return None if x is None else format(x.normalize(), "f")


def settings(db, batch, ids):
    aid = batch.aid
    seen = batch.seen
    if batch.spec.dimension == "keywords":
        observations = {}
        for page, r in batch.rows.values():
            a = r["attributes"]
            key = "/".join([aid, r["campaign_id"], r["ad_group_id"], r["target_id"]])
            observations[key] = (
                seen,
                ids[page],
                dict(
                    bid=price(a.get("keywordBid")),
                    state=a.get("keywordState"),
                    review=a.get("keywordStatus"),
                    keyword=r["bidded_keyword"],
                    match=r["match_type"],
                ),
            )
        remember(db, "sp_keyword", observations)
    if batch.spec.dimension != "adGroups":
        return
    groups = []
    for _, r in batch.rows.values():
        a = r["attributes"]
        if a.get("adGroupName") and a.get("adGroupStatus"):
            groups.append(
                dict(
                    aid=aid,
                    cid=r["campaign_id"],
                    gid=r["ad_group_id"],
                    name=a["adGroupName"],
                    status=a["adGroupStatus"],
                    ts=seen,
                )
            )
    if groups:
        lock_groups(db, aid)
        upsert_groups(db, groups)
        db.execute(
            text("""
          INSERT INTO gov_ads_reconciliation AS j
            (source_account_ref,purpose,scope_key,updated_at,details)
          SELECT 'primary','group',:aid||'/'||:cid||'/'||:gid,:ts,
            jsonb_build_object('aid',CAST(:aid AS text),'cid',CAST(:cid AS text),
              'gid',CAST(:gid AS text),'name',CAST(:name AS text),'status',CAST(:status AS text))
          WHERE NOT EXISTS (SELECT FROM biz_ads_campaign_config
             WHERE source_account_ref='primary' AND ad_type='SP'
               AND advertiser_id=:aid AND campaign_id=:cid)
          ON CONFLICT(source_account_ref,purpose,scope_key) DO UPDATE SET
          updated_at=excluded.updated_at,details=excluded.details
          WHERE j.updated_at<excluded.updated_at
        """),
            groups,
        )
    # Seed installations without replay pointers. Never let a mutable current
    # row leapfrog an unconsumed snapshot after the new publisher is active.
    if db.scalar(
        text("""
       SELECT EXISTS(SELECT 1 FROM gov_integration_sync_run_events e
         JOIN gov_integration_sync_runs r ON r.id=e.run_id
         WHERE e.message_code='ADS_DAILY_SNAPSHOT_READY' AND r.provider='lingxing'
         AND r.source_account_ref='primary' AND e.safe_details ? 'sp_observations')
    """)
    ):
        return
    # Item bids must never be promoted to a group default or copied across products.
    items = {}
    for c, g, i, sku, bid, suggestion, state, ts, blob in db.execute(
        text("""
        SELECT campaign_id,ad_group_id,ad_item_id,item_id,bid_amount,suggested_bid_amount,
        ad_status_raw,source_observed_at,source_blob_id FROM dwd_walmart_ad_item_config_ext
        WHERE source_account_ref='primary' AND advertiser_id=:aid
        AND lower(campaign_and_targeting_type)
           IN ('sponsoredproducts+auto','sponsoredproducts-auto')
        AND source_observed_at IS NOT NULL
    """),
        dict(aid=aid),
    ):
        items["/".join((aid, c, g, i, sku))] = (
            ts,
            blob,
            dict(bid=price(bid), suggested_bid=price(suggestion), state=state),
        )
    remember(db, "sp_auto_item", items)


def replay_auto(service, run_id):
    """Consume one committed snapshot, independently of the latest mutable item config."""
    db = service.session
    if not db.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended('ads:auto_replay:primary',0))")
    ):
        return False
    event = db.execute(
        text("""
      SELECT e.id,e.safe_details->'sp_observations' FROM gov_integration_sync_run_events e
      JOIN gov_integration_sync_runs r ON r.id=e.run_id
      WHERE r.provider='lingxing' AND r.source_account_ref='primary'
        AND e.message_code='ADS_DAILY_SNAPSHOT_READY'
        AND jsonb_array_length(e.safe_details->'sp_observations')>0
        AND NOT EXISTS (
            SELECT 1 FROM gov_integration_sync_run_events a
            WHERE a.message_code='ADS_AUTO_OBSERVED'
              AND a.safe_details->>'snapshot_id'=e.id::text)
        AND NOT EXISTS (SELECT FROM gov_ads_reconciliation j
          WHERE j.source_account_ref='primary' AND j.purpose='auto_retry'
          AND j.scope_key=e.id::text AND j.retry_at>now())
      ORDER BY e.id LIMIT 1 FOR UPDATE OF e SKIP LOCKED
    """)
    ).one_or_none()
    if not event:
        return False
    snapshot_id, refs = event
    try:
        with db.begin_nested():
            items, incomplete = read_auto(db, refs)
            remember(db, "sp_auto_item", items)
        if incomplete:
            raise InvalidReport("partial auto snapshot")
        db.execute(
            text("""DELETE FROM gov_ads_reconciliation
        WHERE source_account_ref='primary' AND purpose='auto_retry' AND scope_key=:id"""),
            dict(id=str(snapshot_id)),
        )
    except (ValueError, TypeError, KeyError, InvalidReport, ArithmeticError) as exc:
        service._renew_live_lease(run_id, commit=False)
        db.execute(
            text("""
          INSERT INTO gov_ads_reconciliation(source_account_ref,purpose,scope_key,retry_at)
          VALUES('primary','auto_retry',:id,now()+interval '1 hour')
          ON CONFLICT(source_account_ref,purpose,scope_key)
          DO UPDATE SET retry_at=excluded.retry_at,updated_at=now()
        """),
            dict(id=str(snapshot_id)),
        )
        service._event(
            run_id,
            "running",
            "running",
            "ADS_AUTO_DEFERRED",
            dict(snapshot_id=snapshot_id, error_type=type(exc).__name__),
        )
        db.commit()
        return True
    service._renew_live_lease(run_id, commit=False)
    service._event(
        run_id,
        "running",
        "running",
        "ADS_AUTO_OBSERVED",
        dict(snapshot_id=snapshot_id, items=len(items)),
    )
    db.commit()
    return True


def read_auto(db, refs):
    observed = {UUID(b): datetime.fromisoformat(ts) for b, ts in refs}
    items = {}
    rejected = set()
    incomplete = False
    for blob, payload in db.execute(
        text("""
      SELECT id,payload_json FROM ods_api_raw_blobs WHERE id=ANY(:ids)
    """),
        dict(ids=list(observed)),
    ):
        ts = observed.pop(blob)
        data = payload.get("data") if isinstance(payload, dict) else None
        rows = data.get("list") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            incomplete = True
            continue
        for row in rows:
            if not isinstance(row, dict):
                incomplete = True
                continue
            if str(row.get("campaignAndTargetingType")).lower() not in (
                "sponsoredproducts+auto",
                "sponsoredproducts-auto",
            ):
                continue
            parts = [
                str(row.get(k) or "").strip()
                for k in ("advertiserId", "campaignId", "adGroupId", "adItemId", "itemId")
            ]
            if not all(parts) or any("/" in part for part in parts):
                incomplete = True
                continue
            key = "/".join(parts)
            if key in rejected:
                continue
            try:
                values = dict(
                    bid=price(row.get("bid")),
                    suggested_bid=price(row.get("suggestedBid")),
                    state=row.get("adStatus"),
                )
                if key in items and items[key][2] != values:
                    raise InvalidReport("ambiguous auto item")
            except (InvalidReport, ArithmeticError, ValueError, TypeError):
                rejected.add(key)
                items.pop(key, None)
                continue
            items[key] = (ts, blob, values)
    return items, bool(observed or rejected or incomplete)


def lock_groups(db, aid):
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('ad-groups:'||:aid,0))"), dict(aid=aid)
    )


def upsert_groups(db, groups):
    db.execute(
        text("""
          INSERT INTO biz_ads_ad_group
          (source_account_ref,campaign_ref,ad_group_id,name,status,currency_code,observed_at)
          SELECT 'primary',id,:gid,:name,:status,'USD',:ts FROM biz_ads_campaign_config
          WHERE source_account_ref='primary' AND advertiser_id=:aid
            AND ad_type='SP' AND campaign_id=:cid
          ON CONFLICT(source_account_ref,campaign_ref,ad_group_id) DO UPDATE SET
           name=excluded.name,status=excluded.status,observed_at=excluded.observed_at
          WHERE biz_ads_ad_group.observed_at < excluded.observed_at
    """),
        groups,
    )


def link_groups(db, aid):
    lock_groups(db, aid)
    rows = db.execute(
        text("""
        DELETE FROM gov_ads_reconciliation j USING biz_ads_campaign_config c
        WHERE j.source_account_ref='primary' AND j.purpose='group'
        AND j.details->>'aid'=:aid AND c.source_account_ref=j.source_account_ref
        AND c.advertiser_id=:aid AND c.ad_type='SP' AND c.campaign_id=j.details->>'cid'
        RETURNING j.details,j.updated_at
    """),
        dict(aid=aid),
    ).all()
    if rows:
        upsert_groups(db, [dict(details, ts=ts) for details, ts in rows])
