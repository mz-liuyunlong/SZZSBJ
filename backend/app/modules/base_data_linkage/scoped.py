"""Product-scoped cost replay. Caller owns transaction and work lease."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.booked_costs import preserve_bookings, recovery_bases
from app.modules.base_data_linkage.history import scope_ranges
from app.modules.base_data_linkage.replay_guard import (
    ROLLUP_AMOUNTS,
    assert_profit_rollup,
    assert_protected_daily,
    check_wfs,
)
from app.modules.integration_sync import data_pages_business_rules_v2 as v
from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart
from app.modules.integration_sync.listing_product_tags_sync import PRODUCT_TAG_SQL
from app.modules.sku_detail.alias_resolution import SKU_ALIAS_CTE
from app.modules.warehouse_wfs.fee_detection import EPSILON
from app.modules.warehouse_wfs.operating_rates import period_rates

ROLL = (
    "insert into mart_order_profit_sku_day (id,business_date_la,source_account_ref,local_sku,"
    "item_ids_json,store_ids_json,store_count,item_count,sales_qty,order_count,sales_amount,"
    "sales_currency_code,return_qty,refund_amount,refund_loss_amount,ad_spend_amount,"
    "sem_ad_spend_amount,commission_fee_amount,wfs_fee_total_amount,"
    "wfs_low_price_surcharge_amount,purchase_cost_total_usd,first_leg_cost_total_usd,"
    "storage_fee_total_amount,gross_profit_amount,gross_profit_currency_code,gross_margin,"
    "roi,cost_status,missing_cost_codes_json,source_lineage_json,calc_version,calculated_at,"
    "created_at,updated_at) select gen_random_uuid(),business_date_la,source_account_ref,"
    "coalesce(nullif(local_sku,''),item_id),jsonb_agg(distinct item_id order by item_id),"
    "jsonb_agg(distinct store_id order by store_id),count(distinct store_id),count(distinct "
    "item_id),sum(coalesce(sales_qty,0)),sum(coalesce(order_count,0)),"
    "sum(coalesce(sales_amount,0)),coalesce(max(sales_currency_code),'USD'),"
    "sum(coalesce(return_qty,0)),sum(coalesce(refund_amount,0)),sum(coalesce(refund_amount,"
    "0) * (1 - coalesce(commission_rate,0))),sum(coalesce(ad_spend_amount,0)),"
    "sum(coalesce(sem_ad_spend_amount,0)),sum(coalesce(commission_fee_amount,0)),"
    "sum(coalesce(wfs_fee_total_amount,0)),sum(coalesce(wfs_low_price_surcharge_amount,0)),"
    "sum(coalesce(purchase_cost_total_usd,0)),sum(coalesce(first_leg_cost_total_usd,0)),"
    "sum(coalesce(storage_fee_total_amount,0)),case when bool_and(gross_profit_amount is not "
    "null) then sum(gross_profit_amount) end,'USD',case when bool_and(gross_profit_amount is "
    "not null) and sum(sales_amount)>0 then sum(gross_profit_amount)/sum(sales_amount) end,"
    "case when bool_and(gross_profit_amount is not null) and "
    "sum(coalesce(purchase_cost_total_usd,0)+coalesce(first_leg_cost_total_usd,0))>0 then "
    "sum(gross_profit_amount)/sum(coalesce(purchase_cost_total_usd,"
    "0)+coalesce(first_leg_cost_total_usd,0)) end,case when bool_and(cost_status='complete') "
    "then 'complete' when bool_or(cost_status<>'missing') then 'partial' else 'missing' end,"
    "case when bool_and(cost_status='complete') then '[]'::jsonb else "
    "'[\"daily_sales_cost_incomplete\"]'::jsonb end,jsonb_build_object('runner',cast(:runner "
    "as text),'basis','mart_daily_sales_item_day'),cast(:runner as text),:now,:now,:now from "
    "mart_daily_sales_item_day where source_account_ref=:account and business_date_la=:day "
    "and coalesce(nullif(local_sku,''),item_id)=any(:keys) group by business_date_la,"
    "source_account_ref,coalesce(nullif(local_sku,''),item_id)"
)
RULE = (
    "left join lateral (select rule.id rule_id,rule.commission_rate,rule.rule_version,"
    "rule.rule_scope,rule.item_id,rule.price_min_amount,rule.price_max_amount from "
    "ref_store_commission_rule_versions rule where "
    "rule.source_account_ref=k.source_account_ref and rule.platform_code='walmart' and "
    "rule.store_id=k.store_id and rule.is_active=true and "
    "rule.effective_from<=k.business_date_la and (rule.effective_to is null or "
    "rule.effective_to>k.business_date_la) and (rule.rule_scope='store' or "
    "(rule.rule_scope='item' and rule.item_id=k.item_id) or (rule.rule_scope='price_range' "
    "and (rule.price_min_amount is null or (coalesce(k.gross_sales_amount,"
    "0)/nullif(coalesce(k.gross_sales_qty,0),0))>=rule.price_min_amount) and "
    "(rule.price_max_amount is null or (coalesce(k.gross_sales_amount,"
    "0)/nullif(coalesce(k.gross_sales_qty,0),0))<rule.price_max_amount))) order by case "
    "rule.rule_scope when 'item' then 1 when 'price_range' then 2 when 'store' then 3 else "
    "99 end,rule.priority asc,rule.effective_from desc,rule.created_at desc limit 1) "
    "commission on true"
)
ERR = "BASE_LINKAGE_SOURCE_INCOMPLETE"
DAILY = "mart_daily_sales_item_day"
PROFIT = "mart_order_profit_sku_day"


def scope(db, p):
    kind = p["source_kind"]
    args = dict(account=p["source_account_ref"])
    parts, names, ids = [], set(), set()
    for raw in (p["old_scope"], p["new_scope"]):
        if raw is None:
            continue
        s = dict(raw)
        ms = s.pop("msku", None)
        if kind == "commission":
            from decimal import Decimal, InvalidOperation

            rule = s.pop("rule_scope", "item" if s["item_ids"] else None)
            try:
                lo, hi = (
                    Decimal(str(v)) if v is not None else None
                    for v in (s.pop("price_min_amount", None), s.pop("price_max_amount", None))
                )
            except InvalidOperation as exc:
                raise ValueError(ERR) from exc
            if (
                rule not in ("item", "store", "price_range")
                or (rule == "item") != bool(s["item_ids"])
                or (rule == "price_range") != (lo is not None or hi is not None)
                or any(not x.is_finite() or x < 0 for x in (lo, hi) if x is not None)
                or (lo is not None and hi is not None and lo >= hi)
                or s["identity_ids"]
                or s["sku_aliases"]
                or ms is not None
            ):
                raise ValueError(ERR)
        if kind == "sku_identity" and "msku" in raw and not (ms or "").strip():
            # Unlinked side of an old/new listing pair cannot address any sale.
            parts.append("(FALSE)")
            continue
        (window,) = scope_ranges(dict(source_kind=kind, new_scope=s))
        terms = []

        def bind(value):
            key = "p" + str(len(args))
            args[key] = value
            return ":" + key

        if window.start:
            terms.append("k.business_date_la >= " + bind(window.start))
        if window.end:
            terms.append("k.business_date_la < " + bind(window.end))
        stores, items = s["store_ids"], s["item_ids"]
        aliases = {x.casefold() for x in s["sku_aliases"]}
        if s["account_wide"] and (stores or items or aliases or s["identity_ids"]):
            raise ValueError(ERR)
        if s["account_wide"]:
            if kind not in ("initial", "fx", "storage", "wfs_standard") or (
                kind == "fx" and not (window.start and window.end)
            ):
                raise ValueError(ERR)
        elif kind == "commission" or stores:
            if (
                kind not in ("sku_identity", "wfs_rate", "commission")
                or len(stores) != 1
                or len(items) > 1
            ):
                raise ValueError(ERR)
            terms.append("k.store_id=" + bind(stores[0]))
            if items:
                terms.append("k.item_id=" + bind(items[0]))
            if kind == "commission":
                terms.append("lower(coalesce(k.platform_code,'walmart')) in ('walmart','10008')")
                if rule == "price_range":
                    terms.append("k.gross_sales_qty>0")
                    price = "k.gross_sales_amount/nullif(k.gross_sales_qty,0)"
                    if lo is not None:
                        terms.append(price + ">=" + bind(lo))
                    if hi is not None:
                        terms.append(price + "<" + bind(hi))
            if kind == "wfs_rate":
                if len(s["sku_aliases"]) != 1 or not window.start:
                    raise ValueError(ERR)
                ms = s["sku_aliases"][0]
            if kind != "commission":
                if not items or not ms:
                    raise ValueError(ERR)
                terms.append("trim(k.msku)=" + bind(ms))
        elif kind in ("sku_identity", "sku_detail", "sku_profile"):
            ids.update(s["identity_ids"])
            if s["identity_ids"]:
                aliases.update(
                    db.scalars(
                        text(
                            SKU_ALIAS_CTE
                            + """
                    SELECT DISTINCT sku FROM sku_aliases WHERE identity_id::text=ANY(:ids)
                    AND nullif(sku,'') IS NOT NULL"""
                        ),
                        dict(account=args["account"], ids=s["identity_ids"]),
                    )
                )
            if not aliases:
                raise ValueError(ERR)
            names.update(aliases)
            terms.append("lower(trim(k.local_sku))=any(" + bind(sorted(aliases)) + ")")
        else:
            raise ValueError(ERR)
        parts.append("(" + (" AND ".join(terms) or "TRUE") + ")")
    if not parts:
        raise ValueError(ERR)
    return "k.source_account_ref=:account AND (" + " OR ".join(parts) + ")", args, names, ids


def process(db, claim, p):
    account = claim.source_account_ref
    if p["source_account_ref"] != account:
        raise ValueError(ERR)
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    if claim.queue == "intent":
        _, p, now = q._locked_claim(db, claim)
        q.require_released(p["source_kind"])
        where, args, names, ids = scope(db, p)
        kind = p["source_kind"]
        cursor = p["cursor_date"]
        if cursor is None:
            if names:
                marker = "WHERE l.source_account_ref = :account"
                if PRODUCT_TAG_SQL.count(marker) != 1:
                    raise ValueError(ERR)
                db.execute(
                    text(
                        PRODUCT_TAG_SQL.replace(
                            marker, marker + " AND lower(trim(l.local_sku))=ANY(:names)"
                        )
                    ),
                    dict(account=account, names=sorted(names)),
                )
            if kind == "initial":
                q.enqueue_work(db, claim=claim, target_kind="listing_current")
            if kind in ("initial", "storage", "wfs_standard") or (
                kind == "fx"
                and any(
                    (x.start or date.min) <= today < (x.end or date.max) for x in scope_ranges(p)
                )
            ):
                q.enqueue_work(db, claim=claim, target_kind="product_current")
            elif ids:
                keys = list(
                    db.scalars(
                        text("""SELECT id::text FROM dwd_lingxing_sku_identity_index
                    WHERE source_account_ref=:account AND id::text=ANY(:ids) ORDER BY id"""),
                        dict(account=account, ids=sorted(ids)),
                    )
                )
                q._upsert_work_scopes(db, account, "product_current", keys, claim.row_id, now)
        if kind == "sku_profile":
            # Resolve the current owner only for a unique, still-bound identity.
            # Tags and product projection above remain independent of financial replay.
            db.execute(
                text(
                    SKU_ALIAS_CTE
                    + """
                UPDATE mart_daily_sales_item_day d
                SET owner_ref=coalesce(nullif(trim(c.owner_name),''),nullif(trim(c.owner_uid),''))
                FROM sku_candidates a JOIN dwd_lingxing_sku_product_info_current c
                  ON c.source_account_ref=a.source_account_ref
                 AND c.identity_id::text=a.identity_ref
                 AND c.source_snapshot_id::text=a.snapshot_ref
                WHERE a.candidates=1 AND a.identity_ref=ANY(:ids)
                  AND d.source_account_ref=:account AND a.sku=lower(trim(d.local_sku))
                  AND d.owner_ref IS DISTINCT FROM
                    coalesce(nullif(trim(c.owner_name),''),nullif(trim(c.owner_uid),''))
            """
                ),
                dict(account=account, ids=sorted(ids)),
            )
            return True
        if kind == "wfs_rate":
            args["eps"] = EPSILON
            from app.modules.warehouse_wfs.rate_replay import DAY_FILTER

            where += DAY_FILTER
        days = list(
            db.scalars(
                text(f"""SELECT DISTINCT k.business_date_la FROM {DAILY} k
            WHERE {where} AND k.business_date_la>:cursor AND k.business_date_la<=:today
            ORDER BY 1 LIMIT 65"""),
                dict(args, cursor=cursor or date.min, today=today),
            )
        )
        if days:
            keys = [f"{d}:{claim.row_id}" for d in days[:64]]
            q._upsert_work_scopes(db, account, "operating_day", keys, claim.row_id, now)
            q.advance_intent(db, claim, days[:64][-1])
        return len(days) <= 64
    from app.modules.base_data_linkage.consumer import (
        refresh_current_listing,
        refresh_current_product,
    )

    if claim.queue != "work":
        raise ValueError(ERR)
    t = q.change_intents
    intent = (
        db.execute(
            select(t).where(t.c.id == p["last_intent_id"], t.c.source_account_ref == account)
        )
        .mappings()
        .one()
    )
    q.require_released(intent["source_kind"])
    key, target = p["scope_key"], p["target_kind"]
    if target == "operating_day":
        d = date.fromisoformat(key[:10])
        if key != f"{d}:{intent['id']}" or d > today:
            raise ValueError(ERR)
        replay(db, intent, d)
    elif target == "product_current" and key != "current":
        from uuid import UUID

        refresh_current_product(db, account, UUID(key))
    elif (
        key == "current"
        and target == "product_current"
        and intent["source_kind"] in ("initial", "storage", "wfs_standard", "fx")
    ):
        q.enqueue_product_identities(db, claim)
    elif key == "current" and target == "listing_current" and intent["source_kind"] == "initial":
        refresh_current_listing(db, account)
    else:
        raise ValueError(ERR)
    return True


LISTING_MAPPING = """
JOIN LATERAL (
   SELECT min(nullif(trim(l.local_sku),'')) AS mapped
   FROM dim_walmart_listings l
   WHERE l.source_account_ref=k.source_account_ref AND l.store_id=k.store_id
     AND l.item_id=k.item_id AND trim(l.msku)=trim(k.msku)
   HAVING count(*)=1
) l ON l.mapped IS NOT NULL
"""


def replay(db, p, day):
    import json

    account, kind = p["source_account_ref"], p["source_kind"]
    lock_sem_mart(db, account, day)
    where, args, _, _ = scope(db, p)
    args["day"] = day
    where += " AND k.business_date_la=:day"
    if kind == "commission":
        from app.modules.business_rules.manual_commission import _apply

        _apply(db, args, where)
        return
    if kind == "wfs_rate":
        q.require_released(kind)
        from app.modules.warehouse_wfs.rate_replay import replay_wfs

        replay_wfs(db, account, day, where, args, period_rates(db, account, day, True))
        return
    select_cols, joins = "", ""
    if kind == "sku_identity" and any(
        s and s["store_ids"] for s in (p["old_scope"], p["new_scope"])
    ):
        # Only a unique live identity can reassign sales. Missing/unbound sides
        # remain byte-for-byte intact while other rows in the same intent proceed.
        select_cols = ",l.mapped"
        joins = LISTING_MAPPING
    before = (
        db.execute(
            text(f"""SELECT k.* {select_cols} FROM {DAILY} k {joins}
        WHERE {where} ORDER BY k.id FOR UPDATE OF k"""),
            args,
        )
        .mappings()
        .all()
    )
    rows = [dict(r, local_sku=r.get("mapped", r["local_sku"])) for r in before]
    if not rows:
        return
    from app.modules.integration_sync.wfs_rebuild_guard import frozen_rates

    rates = (
        period_rates(db, account, day, True)
        if q.release_policy.allow_wfs_period_write()
        else frozen_rates(before)
    )
    ids = [r["id"] for r in rows]
    selected = set(ids)
    original = [r for r in before if r["id"] in selected]
    assert_protected_daily(original, rows)
    costs = v.load_daily_sales_costs(
        db,
        source_account_ref=account,
        business_date=day,
        sku_keys={v.normalize_sku_key(r["local_sku"]) for r in rows},
    )
    runner = v.DataPagesRealSyncRunner(
        session=db,
        client=None,
        source_account_ref=account,
        business_date=day,
        page_size=100,
        campaign_type="SP",
        max_advertisers=20,
    )
    now = v._now()
    actual = {}
    if v.ACTUAL_WFS_SALES_DATE_RELEASED:
        actual = v.load_actual_sales_costs(db, source_account_ref=account, business_date=day)
    params = runner._cost_rows(rows, costs, rates, now, actual, {}, True, True, {}, {}, scoped=True)
    recoveries = recovery_bases(db, account, day, original, rates)
    keys = set()
    for r, old, (stmt, values) in zip(rows, original, params, strict=True):
        values.update(
            account=account,
            day=day,
            sku=r["local_sku"],
            rate=r["commission_rate"],
            rule=r["commission_rule_version_id"],
            basis=r["commission_source"],
        )
        preserve_bookings(old, values, recoveries)
        lineage = json.loads(values["wfs_lineage"])
        lineage["wfs_cost_basis"] = values["wfs_source"]
        values["wfs_lineage"] = json.dumps(lineage, default=str)
        update = (
            str(stmt)
            .replace("refund_amount=:refund_amount,refund_currency_code='USD',", "")
            .replace(
                "set owner_ref=",
                """set local_sku=:sku,commission_rate=:rate,
            commission_rule_version_id=:rule,commission_source=:basis,owner_ref=""",
            )
            .replace(
                "coalesce(source_lineage_json,'{}'::jsonb)",
                "(coalesce(source_lineage_json,'{}'::jsonb)-'wfs_protected_base_usd'-'wfs_period_nonstandard')",
            )
        )
        if kind == "fx":
            update += " AND exchange_rate IS DISTINCT FROM round(cast(:exchange_rate as numeric),6)"
        if kind in ("storage", "wfs_standard"):
            update += (
                " AND (storage_fee_unit_amount,wfs_fee_expected_unit_amount) IS DISTINCT "
                "FROM\n"
                "               (round(cast(:storage_unit as numeric),4),"
                "round(cast(:wfs_expected_unit as numeric),4))"
            )
        update += (
            " AND source_account_ref=:account AND business_date_la=:day AND (\n"
            "          (source_lineage_json->'wfs_order_surcharge_v1',local_sku,owner_ref,"
            "commission_rate,commission_rule_version_id,commission_fee_amount,\n"
            "           purchase_cost_unit_cny,first_leg_cost_unit_cny,"
            "storage_fee_unit_amount,exchange_rate,\n"
            "           wfs_fee_expected_unit_amount,wfs_fee_source,wfs_fee_unit_amount,"
            "wfs_fee_total_amount,\n"
            "           wfs_low_price_surcharge_amount,purchase_cost_total_usd,"
            "first_leg_cost_total_usd,storage_fee_total_amount)\n"
            "          IS DISTINCT FROM (cast(:wfs_lineage as "
            "jsonb)->'wfs_order_surcharge_v1',:sku,:owner_ref,:rate,:rule,"
            "round(cast(:commission as numeric),4),\n"
            "           round(cast(:purchase_unit as numeric),4),round(cast(:first_leg_unit "
            "as numeric),4),\n"
            "           round(cast(:storage_unit as numeric),4),round(cast(:exchange_rate as "
            "numeric),6),\n"
            "           round(cast(:wfs_expected_unit as numeric),4),:wfs_source,\n"
            "           round(cast(:wfs_unit as numeric),4),round(cast(:wfs_total as "
            "numeric),4),:wfs_low_price_surcharge,\n"
            "           round(cast(:purchase_total as numeric),4),"
            "round(cast(:first_leg_total as numeric),4),\n"
            "           round(cast(:storage_total as numeric),4))"
        )
        if kind == "sku_detail":
            # Amounts can match while status, price evidence or profit is stale.
            update += """
                OR (cost_status,missing_cost_codes_json,calculation_warnings_json,
                    gross_profit_amount,gross_margin,roi,fx_date,fx_source)
                IS DISTINCT FROM (:cost_status,cast(:missing_codes as jsonb),
                    cast(:warnings as jsonb),round(cast(:gross_profit as numeric),4),
                    round(cast(:gross_margin as numeric),6),round(cast(:roi as numeric),6),
                    :fx_date,:fx_source)"""
        update += ") RETURNING id"
        if db.scalar(text(update), values):
            keys.update(x["local_sku"] or x["item_id"] for x in (r, old))
    bind = dict(
        account=account,
        day=day,
        keys=sorted(keys),
        now=now,
        runner=v.DAILY_SALES_V2_VERSION,
        ids=ids,
    )
    cond = "source_account_ref=:account AND business_date_la=:day"
    after = (
        db.execute(text(f"SELECT * FROM {DAILY} WHERE {cond} AND id=ANY(:ids)"), bind)
        .mappings()
        .all()
    )
    assert_protected_daily(original, after)
    check_wfs(original, after, rates)
    if kind == "sku_detail":
        # Recheck the SKU totals even when a previous replay already wrote the
        # same numbers. Restrict repairs to these exact SKU/day keys.
        unchanged = {r["local_sku"] or r["item_id"] for r in rows} - keys
        if unchanged:
            # Share the post-write invariant. Opposing component deltas can
            # leave both gross profit and status unchanged.
            sums = ", ".join(f"sum(coalesce({c},0)) AS {c}" for c in ROLLUP_AMOUNTS)
            diff = " OR ".join(f"p.{c} IS DISTINCT FROM t.{c}" for c in ROLLUP_AMOUNTS)
            keys.update(
                db.scalars(
                    text(f"""
                WITH totals AS (
                    SELECT coalesce(nullif(local_sku,''),item_id) sku, {sums},
                        CASE WHEN bool_and(gross_profit_amount IS NOT NULL)
                            THEN sum(gross_profit_amount) END profit,
                        CASE WHEN bool_and(cost_status='complete') THEN 'complete'
                             WHEN bool_or(cost_status<>'missing') THEN 'partial'
                             ELSE 'missing' END state
                    FROM mart_daily_sales_item_day
                    WHERE source_account_ref=:account AND business_date_la=:day
                      AND coalesce(nullif(local_sku,''),item_id)=ANY(:unchanged)
                    GROUP BY 1
                )
                SELECT t.sku FROM totals t LEFT JOIN mart_order_profit_sku_day p
                  ON p.source_account_ref=:account AND p.business_date_la=:day
                 AND p.local_sku=t.sku
                WHERE (p.gross_profit_amount,p.cost_status)
                    IS DISTINCT FROM (t.profit,t.state)
                   OR {diff}
                   OR p.missing_cost_codes_json IS DISTINCT FROM
                       CASE WHEN t.state='complete' THEN '[]'::jsonb
                            ELSE '["daily_sales_cost_incomplete"]'::jsonb END
            """),
                    dict(bind, unchanged=sorted(unchanged)),
                )
            )
            bind["keys"] = sorted(keys)
    if keys:
        db.execute(text(f"DELETE FROM {PROFIT} WHERE {cond} AND local_sku=ANY(:keys)"), bind)
        db.execute(text(ROLL), bind)
        details = db.execute(
            text(
                f"SELECT * FROM {DAILY} WHERE {cond} AND "
                "coalesce(nullif(local_sku,''),item_id)=ANY(:keys)"
            ),
            bind,
        )
        totals = db.execute(
            text(f"SELECT * FROM {PROFIT} WHERE {cond} AND local_sku=ANY(:keys)"), bind
        )
        assert_profit_rollup(details.mappings().all(), totals.mappings().all())
