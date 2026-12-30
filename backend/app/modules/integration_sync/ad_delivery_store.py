"""Atomic publication per source, report, advertiser and LA day under 0158."""

import hashlib
from uuid import uuid4

from sqlalchemy import text

from app.integrations.lingxing.security import canonical_json, redact_json
from app.modules.ads_foundation.schema_0158 import metadata

from .ad_campaign_data import SOURCE, InvalidReport
from .ad_delivery_contract import ACCOUNT, SPECS
from .ad_delivery_history import settings
from .models import ApiRawRequestRef, IntegrationSyncRunWorkItem, utc_now


def raw_pages(db, batch, job):
    policy = db.execute(
        text("""
        SELECT id FROM gov_raw_retention_policies WHERE provider='lingxing'
        AND policy_key=:key AND interface_key=:api AND is_active
    """),
        dict(key=batch.spec.policy, api=job),
    ).scalar_one()
    ids = []
    for body, response, _ in batch.pages:
        raw = canonical_json(
            dict(source=SOURCE, interface=job, request=body, response=redact_json(response))
        )
        encoded = raw.encode()
        ids.append(
            db.execute(
                text("""
          INSERT INTO ods_api_raw_blobs (id,response_hash,payload_json,payload_bytes,
              content_type,storage_mode,retention_policy_id,received_at,created_at)
          VALUES (gen_random_uuid(),:hash,cast(:raw AS jsonb),:size,'application/json',
                  'database',:policy,:ts,now())
          ON CONFLICT (response_hash) DO UPDATE SET received_at=greatest(
            ods_api_raw_blobs.received_at,excluded.received_at)
          WHERE ods_api_raw_blobs.retention_policy_id=:policy
            AND ods_api_raw_blobs.payload_json IS NOT NULL
          RETURNING id
        """),
                dict(
                    hash=hashlib.sha256(encoded).hexdigest(),
                    size=len(encoded),
                    policy=policy,
                    ts=batch.seen,
                    raw=raw,
                ),
            ).scalar_one()
        )
    return ids


def trace(db, batch, ids, run_id, ordinal, start=0):
    items = []
    refs = []
    scope = f"{batch.spec.dimension}:{batch.aid}:{batch.day}"
    for i, (body, response, count) in enumerate(batch.pages):
        size = body.get("pageSize", body.get("limit"))
        common = dict(
            run_id=run_id,
            request_kind="offset_page",
            request_safe_params=body,
            response_count=count,
            provider_code=str(response["code"]),
        )
        wid = uuid4()
        items.append(
            IntegrationSyncRunWorkItem(
                id=wid,
                ordinal=ordinal + i + 1,
                scope_key=scope,
                offset_value=(i + start) * size,
                length_value=size,
                status="succeeded",
                attempt_count=1,
                started_at=batch.seen,
                finished_at=utc_now(),
                **common,
            )
        )
        refs.append(
            ApiRawRequestRef(
                work_item_id=wid,
                raw_blob_id=ids[i],
                attempt_no=1,
                is_success=True,
                requested_at=batch.seen,
                received_at=utc_now(),
                **common,
            )
        )
    db.add_all(items)
    db.flush()
    db.add_all(refs)
    db.flush()


def directory(db, batch):
    db.execute(
        text("""
      INSERT INTO dim_walmart_advertisers
      (id,source_account_ref,advertiser_id,advertiser_name,platform_code,raw_status,
       standard_status,source_observed_at,synced_at,created_at,updated_at)
      VALUES(gen_random_uuid(),'primary',:id,:name,'10008',:status,:status,:ts,now(),now(),now())
      ON CONFLICT(source_account_ref,advertiser_id) DO UPDATE SET
      advertiser_name=coalesce(excluded.advertiser_name,dim_walmart_advertisers.advertiser_name),
      raw_status=coalesce(excluded.raw_status,dim_walmart_advertisers.raw_status),
      standard_status=coalesce(excluded.standard_status,dim_walmart_advertisers.standard_status),
      synced_at=now(),updated_at=now(),source_observed_at=excluded.source_observed_at
      WHERE dim_walmart_advertisers.source_observed_at IS NULL
       OR dim_walmart_advertisers.source_observed_at < excluded.source_observed_at
    """),
        [
            dict(
                id=aid,
                name=r.get("advertiserName") or None,
                status=str(r["status"]) if r.get("status") is not None else None,
                ts=batch.seen,
            )
            for aid, (_, r) in batch.rows.items()
        ],
    )


def publish(
    db, key, batch, *, historical=False, archive=False, run_id=None, ordinal=0, page_ids=None
):
    if SPECS[key] != batch.spec or not batch.complete:
        raise InvalidReport("unfinished batch")
    kind = batch.spec.dimension
    db.execute(text("SET LOCAL lock_timeout='2s'"))
    db.execute(text("SET LOCAL statement_timeout='45s'"))
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock,0))"),
        dict(lock=f"ads:delivery:{kind}:{batch.aid}"),
    )
    if kind != ACCOUNT:
        params = dict(aid=batch.aid, day=batch.day, kind=kind)
        prior = db.execute(
            text("""
          SELECT id,run_id,store_id,observed_at,row_count FROM gov_ads_delivery_coverage
          WHERE source_account_ref='primary' AND provider='lingxing' AND ad_type='SP'
          AND advertiser_id=:aid AND business_date_la=:day AND dimension=:kind
          AND attribution_days=14 AND status='published' FOR UPDATE
        """),
            params,
        ).one_or_none()
        # A verified archive can fill a zero-row placeholder. Never replace
        # newer nonempty data, even when the archive contains additional keys.
        if archive and prior and not prior.row_count and not batch.rows:
            batch.archive_result = "IDENTICAL"
            return False
        if archive and prior and prior.row_count:
            batch.archive_result = compare_archive(db, params, prior, batch)
            if batch.archive_result != "SUPERSET":
                return False
        if not archive and prior and prior.observed_at >= batch.seen:
            if run_id:
                raise InvalidReport("stale delivery")
            return False
        if prior and prior.row_count and not batch.rows:
            raise InvalidReport("unexpected empty replacement")
        if prior and prior.row_count:
            # A complete-looking provider placeholder must not erase a good snapshot.
            missing = [
                col
                for col in (
                    "impressions",
                    "clicks",
                    "spend_amount",
                    "attributed_orders",
                    "attributed_sales_amount",
                    "attributed_units",
                )
                if not any(r[col] for _, r in batch.rows.values())
            ]
            if missing:
                predicate = " OR ".join(f"{col}>0" for col in missing)
                if db.scalar(
                    text(f"""
                    SELECT EXISTS(SELECT 1 FROM fact_ads_delivery_daily
                    WHERE source_account_ref='primary' AND provider='lingxing'
                    AND ad_type='SP' AND attribution_days=14 AND advertiser_id=:aid
                    AND dimension=:kind AND business_date_la=:day AND run_id=:run
                    AND ({predicate}))
                """),
                    dict(params, run=prior.run_id),
                ):
                    raise InvalidReport("unexpected metric reset")
        store = db.execute(
            text("""
          SELECT m.store_id FROM dim_walmart_advertisers a
          LEFT JOIN biz_walmart_ad_account_store_mapping m
          ON m.source_account_ref=a.source_account_ref AND m.advertiser_id=a.advertiser_id
          AND m.mapping_status='confirmed' AND (a.store_id IS NULL OR a.store_id=m.store_id)
          WHERE a.source_account_ref='primary' AND a.advertiser_id=:aid
        """),
            params,
        ).scalar_one()
        if store:
            from .ad_store import check_history

            check_history(db, batch.aid, batch.day, store)
        if prior and prior.store_id and prior.store_id != store:
            raise InvalidReport("delivery owner changed")
    ids = raw_pages(db, batch, key) if page_ids is None else page_ids
    if len(ids) != len(batch.pages):
        raise InvalidReport("missing raw pages")
    if run_id and page_ids is None:
        trace(db, batch, ids, run_id, ordinal)
    if kind == ACCOUNT:
        directory(db, batch)
        return True
    if not historical and not archive:
        settings(db, batch, ids)
    # Ignore volatile response envelopes and page order. Retain the new raw audit
    # trail even when a refresh leaves every native row unchanged.
    digest = hashlib.sha256()
    for k in sorted(batch.rows):
        item = batch.rows[k][1]
        digest.update(
            canonical_json(
                [k, item["attributes"], item["metrics"], item["match_type"], item["bidded_keyword"]]
            ).encode()
        )
    fingerprint = digest.hexdigest()
    if prior and prior.store_id == store and prior.row_count == len(batch.rows):
        if (
            not batch.rows
            or db.scalar(
                text("""
            SELECT attributes->>'slice_sha256' FROM fact_ads_delivery_daily
            WHERE source_account_ref='primary' AND provider='lingxing'
            AND advertiser_id=:aid AND business_date_la=:day AND dimension=:kind
            AND attribution_days=14 AND ad_type='SP' AND run_id=:run
            AND attributes ? 'slice_sha256' LIMIT 1
        """),
                dict(params, run=prior.run_id),
            )
            == fingerprint
        ):
            return False
    scope = dict(
        source_account_ref=SOURCE,
        advertiser_id=batch.aid,
        ad_type="SP",
        store_id=store,
        business_date_la=batch.day,
        dimension=kind,
        provider="lingxing",
        attribution_days=14,
        observed_at=batch.seen,
        run_id=uuid4(),
    )
    coverage = metadata.tables["gov_ads_delivery_coverage"]
    n, p = len(batch.rows), len(ids)
    cid = db.scalar(
        coverage.insert()
        .values(**scope, row_count=n, expected_rows=n, pages=p, expected_pages=p)
        .returning(coverage.c.id)
    )
    insert = metadata.tables["fact_ads_delivery_daily"].insert()
    chunk = []
    for pos, (index, item) in enumerate(batch.rows.values()):
        if pos == 0:
            item = dict(item, attributes=dict(item["attributes"], slice_sha256=fingerprint))
        chunk.append(dict(**scope, source_blob_id=ids[index], **item))
        if len(chunk) >= 500:
            db.execute(insert, chunk)
            chunk = []
    if chunk:
        db.execute(insert, chunk)
    if prior:
        db.execute(coverage.update().where(coverage.c.id == prior.id).values(status="superseded"))
    db.execute(
        coverage.update()
        .where(coverage.c.id == cid)
        .values(status="published", published_at=utc_now())
    )
    return True


def compare_archive(db, params, prior, batch):
    """Only replace a proven strict subset, never regress a newer live observation."""
    from decimal import Decimal

    from .ad_delivery_contract import FIELDS

    existing = (
        db.execute(
            text(
                """
        SELECT campaign_id,entity_key,attributes,metrics,match_type,bidded_keyword,
        """
                + ",".join(FIELDS)
                + """
        FROM fact_ads_delivery_daily WHERE source_account_ref='primary'
        AND advertiser_id=:aid AND provider='lingxing' AND business_date_la=:day
        AND dimension=:kind AND ad_type='SP' AND attribution_days=14 AND run_id=:run
    """
            ),
            dict(params, run=prior.run_id),
        )
        .mappings()
        .all()
    )
    if len(existing) != prior.row_count:
        return "REVIEW_REQUIRED"
    if prior.observed_at > batch.seen and len(existing) < len(batch.rows):
        return "NEWER_INCOMPLETE"
    different = False
    for old in existing:
        key = (old["campaign_id"], old["entity_key"])
        if key not in batch.rows:
            return "NEWER_PROTECTED" if prior.observed_at > batch.seen else "REVIEW_REQUIRED"
        item = batch.rows[key][1]
        attrs = dict(old["attributes"])
        attrs.pop("slice_sha256", None)
        if (
            attrs != item["attributes"]
            or any(old[k] != item[k] for k in ("match_type", "bidded_keyword"))
            or any(old[k] != (None if item[k] is None else Decimal(str(item[k]))) for k in FIELDS)
        ):
            different = True
    if len(existing) == len(batch.rows) and not different:
        return "IDENTICAL"
    if prior.observed_at > batch.seen:
        return "NEWER_PROTECTED"
    if different:
        return "REVIEW_REQUIRED"
    return "SUPERSET"
