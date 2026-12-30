"""从分店归档回读未分类的历史投放。仅核对当前店，不改其他广告账户。"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import text

from app.modules.integration_sync.ad_daily import REPORTS, validate_row
from app.modules.integration_sync.ad_store_attribution import StoreSpend


def replay(pages, kind, aid, receipt):
    from app.modules.integration_sync.data_pages_real_sync import (
        _ad_identity_hash,
        _dedupe_ad_rows_for_resolution,
    )

    rows = []
    if not receipt["pages"] or len(pages) != len(receipt["pages"]):
        raise ValueError("missing page")
    for page in pages:
        data = page["data"]
        batch = data["list"] if isinstance(data, dict) else data
        if not isinstance(batch, list) or any(not isinstance(r, dict) for r in batch):
            raise ValueError("invalid page")
        rows.extend(batch)
    unique = _dedupe_ad_rows_for_resolution(rows)
    paid = {}
    for row in unique:
        amount = validate_row(row, kind, aid)
        if amount:
            paid[_ad_identity_hash(row)] = (str(row["itemId"]), amount)
    if len(unique) != receipt["rows"] or sum((a for _, a in paid.values()), Decimal(0)) != Decimal(
        receipt["usd"]
    ):
        raise ValueError("receipt mismatch")
    return paid


def supplement(db, account, store, advertiser, days, conflicts, out):
    """旧事实须逐笔对应原件。存在正常发布或混合类型的日期一律留给正常逻辑。"""
    if not days:
        return
    import hashlib

    from app.integrations.lingxing.security import canonical_json
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncError

    bindings = db.execute(
        text("""
        SELECT DISTINCT substring(i.source_account_ref from 5),i.advertiser_id
        FROM fact_ads_billing_invoices i
        WHERE i.store_id=:store AND i.is_current AND i.source_account_ref LIKE 'ads:%'
        AND NOT EXISTS (SELECT 1 FROM fact_ads_billing_invoices x WHERE x.is_current AND
          x.advertiser_id=i.advertiser_id AND x.store_id<>i.store_id)
    """),
        dict(store=store),
    ).all()
    if len(bindings) != 1:
        return
    code, aid = bindings[0]
    if not code or not aid or (advertiser and aid != advertiser):
        return
    params = dict(account=account, store=store, code=code, aid=aid, days=sorted(days))
    refs = defaultdict(dict)
    invalid = set()
    for day, k, run, receipt, interface in db.execute(
        text("""
        SELECT (r.window_start AT TIME ZONE 'America/Los_Angeles')::date AS day,
          e.safe_details->>'kind',r.id,e.safe_details::jsonb->'scope'->CAST(:code AS text),
               r.interface_key
        FROM gov_integration_sync_runs r JOIN gov_integration_sync_run_events e ON r.id=e.run_id
        WHERE e.message_code='ADS_RAW_ARCHIVED' AND r.status='succeeded' AND r.provider='lingxing'
          AND r.source_account_ref=:account AND r.trigger_type='backfill'
          AND e.safe_details->>'day'=to_char(r.window_start
               AT TIME ZONE 'America/Los_Angeles','YYYY-MM-DD')
          AND (r.window_start AT TIME ZONE 'America/Los_Angeles')::date=ANY(:days)
          AND NOT EXISTS (SELECT 1 FROM gov_walmart_ad_daily_coverage c WHERE
              c.source_account_ref=:account AND
               c.business_date_la=(r.window_start AT TIME ZONE 'America/Los_Angeles')::date)
    """),
        params,
    ):
        if not receipt:
            continue
        if k not in REPORTS or k in refs[day] or interface != f"walmartAdItem{k.title()}List":
            invalid.add(day)
            continue
        refs[day][k] = (run, receipt)
    if not refs:
        return
    facts = defaultdict(dict)
    for d, a, k, s, h, item, amount, cc, placeholder in db.execute(
        text("""
        SELECT business_date_la,advertiser_id,ad_type,store_id,source_line_hash,item_id,
               ad_spend_amount,ad_spend_currency_code,
               item_id='1001' AND source_key=item_id AND nullif(trim(msku),'') IS NULL
               AND ad_item_id IS NULL
               AND NOT EXISTS (SELECT 1 FROM dim_walmart_listings
               l WHERE l.source_account_ref=:account
                 AND l.store_id=:store AND l.item_id=f.item_id)
        FROM fact_walmart_ad_item_sp_daily f WHERE source_account_ref=:account
            AND business_date_la=ANY(:days) AND (advertiser_id=:aid OR store_id=:store)
            AND ad_spend_amount IS DISTINCT FROM 0
    """),
        params,
    ):
        if (
            k is not None
            or a != aid
            or s != store
            or not item
            or cc != "USD"
            or h in facts[d]
            or amount is None
            or amount <= 0
        ):
            invalid.add(d)
        else:
            facts[d][h] = (item, amount, placeholder)
    invalid.update(d for d, a, _ in conflicts if a == aid)
    for d, batches in refs.items():
        if d in invalid or batches.keys() != REPORTS.keys():
            continue
        paid = {}
        try:
            ids = [UUID(p["id"]) for _, ref in batches.values() for p in ref["pages"]]
            blobs = {
                bid: payload
                for bid, payload, digest in db.execute(
                    text("""
                SELECT id,payload_json,response_hash FROM ods_api_raw_blobs WHERE id=ANY(:ids)
            """),
                    dict(ids=ids),
                )
                if payload
                and hashlib.sha256(canonical_json(payload).encode()).hexdigest() == digest
            }
            for k, (run, ref) in batches.items():
                pages = [blobs[UUID(p["id"])] for p in ref["pages"]]
                for h, line in replay(pages, k, aid, ref).items():
                    if h in paid or facts[d].get(h, ())[:2] != line:
                        raise ValueError("ambiguous historical ad")
                    paid[h] = (k.lower(), run)
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            InvalidOperation,
            DataPagesRealSyncError,
        ):
            continue
        if facts[d].keys() != paid.keys():
            continue
        # 零花费也要三个渠道各自的完整回执。覆盖证明仅对本店成立。
        out.issues.pop(d, None)
        out.covered.update((d, k.lower()) for k in REPORTS)
        for h, (kind, run) in paid.items():
            item, amount, placeholder = facts[d][h]
            if kind == "sv" and placeholder:
                out.store_only.append(StoreSpend(d, kind, amount, h, "direct", aid, store, run))
            else:
                out.spend.append((d, item, kind, amount))
