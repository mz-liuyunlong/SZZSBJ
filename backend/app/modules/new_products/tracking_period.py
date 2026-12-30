"""Sales and weighted margin for the first N LA days after tracking starts."""

import json
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

# Daily sales is sparse. A day without a transaction is not itself evidence
# that the store stopped syncing. Bound each window by the store's latest day.
_SQL = text("""
WITH wanted AS (
 SELECT * FROM jsonb_to_recordset(CAST(:windows AS jsonb))
 AS j(account text,store text,item text,started date,until_day date)
), stores AS (
 SELECT DISTINCT account,store FROM wanted
), limits AS (
 SELECT s.*, (SELECT max(business_date_la) FROM mart_daily_sales_item_day
 WHERE source_account_ref=s.account AND store_id=s.store
 AND business_date_la <= :cutoff) AS last_day FROM stores s
)
SELECT w.account,w.store,w.item,least(w.until_day,l.last_day)-w.started+1 AS elapsed,
 CASE WHEN count(d.sales_qty)=count(*) THEN sum(d.sales_qty) END AS qty,
 CASE WHEN bool_and(d.gross_profit_amount IS NOT NULL AND d.sales_amount IS NOT NULL
          AND d.cost_status IS NOT DISTINCT FROM 'complete')
 THEN sum(d.gross_profit_amount)*100.0/nullif(sum(d.sales_amount),0) END AS margin
FROM wanted w JOIN limits l USING(account,store)
LEFT JOIN mart_daily_sales_item_day d ON d.source_account_ref=w.account
 AND d.store_id=w.store AND d.item_id=w.item
 AND d.business_date_la BETWEEN w.started AND least(w.until_day,l.last_day)
WHERE l.last_day >= w.started
GROUP BY w.account,w.store,w.item,w.started,w.until_day,l.last_day
""")


def attach_period(source: Session, items: list[dict], period: int, cutoff: date) -> None:
    windows = []
    metrics = {}
    for row in items:
        listing = row["listing"]
        key = tuple(str(listing[k]) for k in ("source_account_ref", "store_id", "item_id"))
        row["tracking_period"] = metrics[key] = {
            "days": period,
            "elapsed": None,
            "sales_qty": None,
            "gross_margin_pct": None,
        }
        if not row.get("tracking_start_date"):
            continue
        start = date.fromisoformat(row["tracking_start_date"])
        if start > cutoff:
            continue
        end = min(cutoff, start + timedelta(days=period - 1))
        windows.append(
            dict(
                account=key[0],
                store=key[1],
                item=key[2],
                started=start.isoformat(),
                until_day=end.isoformat(),
            )
        )
    if not windows:
        return
    for record in source.execute(
        _SQL, {"windows": json.dumps(windows), "cutoff": cutoff}
    ).mappings():
        key = (record["account"], record["store"], record["item"])
        margin = record["margin"]
        qty = record["qty"]
        metrics[key].update(
            elapsed=record["elapsed"],
            sales_qty=int(qty) if qty is not None and qty == int(qty) else qty,
            gross_margin_pct=None if margin is None else Decimal(margin).quantize(Decimal("0.01")),
        )
