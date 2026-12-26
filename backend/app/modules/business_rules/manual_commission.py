"""Manual commission updates use booked costs. The caller owns the transaction."""

from sqlalchemy import text

from app.modules.business_rules.constants import DEFAULT_STORE_COMMISSION_RATE


def validate(job):
    scope = job.get("rule_scope")
    items = job.get("item_ids") or []
    if (
        scope not in ("store", "item", "price_range")
        or job.get("platform_code", "walmart") != "walmart"
        or not job.get("source_account_ref")
        or not job.get("store_id")
    ):
        raise ValueError("COMMISSION_SCOPE_INVALID")
    if scope == "item":
        if (
            not isinstance(items, list)
            or not items
            or any(not isinstance(x, str) or not x.strip() for x in items)
        ):
            raise ValueError("COMMISSION_ITEMS_REQUIRED")
    elif items:
        raise ValueError("COMMISSION_SCOPE_INVALID")
    if scope == "price_range":
        lo, hi = job.get("price_min_amount"), job.get("price_max_amount")
        if (
            (lo is None and hi is None)
            or any(x < 0 for x in (lo, hi) if x is not None)
            or (lo is not None and hi is not None and lo >= hi)
        ):
            raise ValueError("COMMISSION_RANGE_INVALID")


def apply_day(db, job, day):
    from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

    validate(job)
    if (job.get("start_date") and day < job["start_date"]) or (
        job.get("end_date") and day > job["end_date"]
    ):
        raise ValueError("COMMISSION_DATE_OUT_OF_SCOPE")

    account = job["source_account_ref"]
    lock_sem_mart(db, account, day)

    args = dict(account=account, shop=job["store_id"], day=day)

    extra = ""

    if job["rule_scope"] == "item":
        extra = " AND k.item_id=ANY(:items)"
        args["items"] = job["item_ids"]

    if job["rule_scope"] == "price_range":
        extra = " AND k.gross_sales_qty>0"
        for name, op in (("price_min_amount", ">="), ("price_max_amount", "<")):
            if job.get(name) is not None:
                extra += f" AND k.gross_sales_amount/nullif(k.gross_sales_qty,0){op}:{name}"
                args[name] = job[name]

    return _apply(db, args, "k.store_id=:shop" + extra)


def _apply(db, args, predicate):
    """Called under the account lock with internally built, bound SQL."""
    from app.modules.base_data_linkage.scoped import RULE
    from app.modules.integration_sync.data_pages_sample_isolation import SAMPLE_CONFLICT_WARNING

    args.update(fallback=DEFAULT_STORE_COMMISSION_RATE, warning=SAMPLE_CONFLICT_WARNING)
    rows = db.execute(
        text(f"""
    WITH matched AS (
      SELECT k.*,commission.rule_id,
        coalesce(commission.commission_rate,:fallback) rate,
        CASE commission.rule_scope WHEN 'item' THEN 'item_commission_rule'
          WHEN 'price_range' THEN 'price_range_commission_rule'
          WHEN 'store' THEN 'store_commission_rule' ELSE 'default_15_percent' END basis,
        jsonb_build_object('commission_rule_version',commission.rule_version,
          'commission_rule_scope',commission.rule_scope,'commission_rule_item_id',commission.item_id,
          'commission_rule_price_min',commission.price_min_amount,
          'commission_rule_price_max',commission.price_max_amount) meta
      FROM mart_daily_sales_item_day k {RULE}
      WHERE k.source_account_ref=:account AND k.business_date_la=:day
        AND lower(coalesce(k.platform_code,'walmart')) in ('walmart','10008') AND ({predicate})
      ORDER BY k.id FOR UPDATE OF k
    ), priced AS (
      SELECT m.*,CASE WHEN sales_amount IS NULL OR refund_amount IS NULL
        OR sample_qty>gross_sales_qty OR sample_amount>gross_sales_amount
        OR jsonb_exists(calculation_warnings_json,:warning) THEN NULL
        ELSE round(greatest(sales_amount-refund_amount,0)*rate,4) END fee
      FROM matched m
    ), changed AS (
      SELECT p.*,gross_profit_amount+commission_fee_amount-fee profit
      FROM priced p WHERE (commission_rate,commission_rule_version_id,
                           commission_source,commission_fee_amount)
        IS DISTINCT FROM (rate,rule_id,basis,fee)
    )
    UPDATE mart_daily_sales_item_day d SET
      commission_rate=c.rate,commission_rule_version_id=c.rule_id,commission_source=c.basis,
      commission_fee_amount=c.fee,source_lineage_json=coalesce(c.source_lineage_json,'{{}}'::jsonb)||c.meta,
      gross_profit_amount=c.profit,
      gross_margin=CASE WHEN c.fee IS NOT DISTINCT FROM c.commission_fee_amount THEN c.gross_margin
        WHEN c.sales_amount>0 THEN c.profit/c.sales_amount END,
      roi=CASE WHEN c.fee IS NOT DISTINCT FROM c.commission_fee_amount THEN c.roi
        WHEN c.purchase_cost_total_usd+c.first_leg_cost_total_usd>0
        THEN c.profit/(c.purchase_cost_total_usd+c.first_leg_cost_total_usd) END,
      updated_at=now()
    FROM changed c WHERE d.id=c.id AND d.source_account_ref=:account
      AND d.store_id=c.store_id AND d.business_date_la=:day
    RETURNING coalesce(nullif(d.local_sku,''),d.item_id),
      (c.gross_profit_amount IS NOT NULL AND d.gross_profit_amount IS NULL)
    """),
        args,
    ).all()

    if not rows:
        return 0, 0

    if any(lost for _, lost in rows):
        raise ValueError("COMMISSION_PROFIT_INPUT_MISSING")

    keys = sorted({sku for sku, _ in rows})
    args["keys"] = keys

    result = db.execute(
        text(
            "\n"
            "    WITH totals AS (\n"
            "      SELECT coalesce(nullif(local_sku,''),item_id) sku,\n"
            "        sum(coalesce(commission_fee_amount,0)) fee,\n"
            "        round(sum(coalesce(refund_amount,0)*(1-coalesce(commission_rate,0))),4) "
            "loss,\n"
            "        CASE WHEN bool_and(gross_profit_amount IS NOT NULL) THEN "
            "sum(gross_profit_amount) END profit,\n"
            "        sum(coalesce(sales_amount,0)) sales,\n"
            "        sum(coalesce(purchase_cost_total_usd,"
            "0)+coalesce(first_leg_cost_total_usd,0)) cost,\n"
            "        sum(coalesce(wfs_fee_total_amount,0)) wfs,\n"
            "        sum(coalesce(wfs_low_price_surcharge_amount,0)) surcharge\n"
            "      FROM mart_daily_sales_item_day WHERE source_account_ref=:account\n"
            "        AND business_date_la=:day AND coalesce(nullif(local_sku,''),"
            "item_id)=ANY(:keys)\n"
            "      GROUP BY 1\n"
            "    ), updated AS (\n"
            "      UPDATE mart_order_profit_sku_day p SET commission_fee_amount=t.fee,\n"
            "        refund_loss_amount=t.loss,gross_profit_amount=t.profit,\n"
            "        gross_margin=CASE WHEN t.sales>0 THEN t.profit/t.sales END,\n"
            "        roi=CASE WHEN t.cost>0 THEN t.profit/t.cost END,updated_at=now()\n"
            "      FROM totals t WHERE p.source_account_ref=:account AND "
            "p.business_date_la=:day\n"
            "        AND p.local_sku=t.sku AND p.wfs_fee_total_amount=t.wfs\n"
            "        AND p.wfs_low_price_surcharge_amount=t.surcharge\n"
            "        AND (p.commission_fee_amount,p.refund_loss_amount,"
            "p.gross_profit_amount)\n"
            "        IS DISTINCT FROM (t.fee,t.loss,t.profit)\n"
            "      RETURNING p.local_sku\n"
            "    )\n"
            "    SELECT count(*),(SELECT count(*) FROM updated)\n"
            "    FROM totals t JOIN mart_order_profit_sku_day p ON p.local_sku=t.sku\n"
            "      AND p.source_account_ref=:account AND p.business_date_la=:day\n"
            "      AND p.wfs_fee_total_amount=t.wfs AND "
            "p.wfs_low_price_surcharge_amount=t.surcharge\n"
            "    "
        ),
        args,
    ).one()

    if result[0] != len(keys):
        raise ValueError("COMMISSION_ROLLUP_MISSING_OR_WFS_MISMATCH")

    return len(rows), result[1]
