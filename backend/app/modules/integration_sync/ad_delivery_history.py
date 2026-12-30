"""Observed settings only. Never use a report date as a bid change timestamp."""

import hashlib
import json

from sqlalchemy import text

from .ad_delivery_contract import number


def remember(db, kind, observations):
    if not observations:
        return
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
        if last and ts <= last:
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
