"""Only the persisted detector may append observations. No raw billing writes.

A normal observation closes a period on its own sale date. The newest observation
includes its standard and low-price eligibility, even if the charge is unchanged.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue
from app.modules.warehouse_wfs.fee_detection import ResolvedWfsFee

Identity = tuple[str, str, str]

# Order dates, not statement dates or the lifetime sales window. Check all
# current lines before matching item_id, and reject conflicting snapshots.
MATCHED = """
WITH batch AS (
 SELECT f.* FROM fact_walmart_wfs_fee_actual f
 WHERE f.collection_id=:collection AND f.source_account_ref=:account
 AND f.store_id=:store AND f.source_type='lingxing_profit_order_v2'
 AND f.currency_code='USD' AND f.sales_num>0 AND f.actual_fee_amount>0
 AND nullif(trim(f.platform_order_no),'') IS NOT NULL
), orders AS (
 SELECT o.platform_order_no,trim(o.msku) sku,min(o.item_id) item,
 min(o.business_date_la) AS day,sum(o.quantity) qty
 FROM fact_walmart_order_items o
 JOIN (SELECT DISTINCT platform_order_no,trim(msku) sku FROM batch) b
 ON b.platform_order_no=o.platform_order_no AND b.sku=trim(o.msku)
 WHERE o.source_account_ref=:account AND o.store_id=:store AND o.is_identity_current
 GROUP BY o.platform_order_no,trim(o.msku)
 HAVING count(distinct o.business_date_la)=1 AND count(o.business_date_la)=count(*)
 AND count(distinct o.source_order_id)=1 AND count(nullif(trim(o.source_order_id),''))=count(*)
 AND count(distinct o.item_id)=1 AND count(o.item_id)=count(*)
 AND min(o.quantity)>0 AND count(o.quantity)=count(*)
)
SELECT b.platform_order_no,o.sku,o.item,o.day,o.qty,b.actual_fee_amount,b.settlement_date
FROM batch b JOIN orders o ON o.platform_order_no=b.platform_order_no
 AND o.sku=trim(b.msku) AND o.item=b.item_id AND o.qty=b.sales_num
WHERE o.day<=b.settlement_date
 AND NOT EXISTS (
   SELECT 1 FROM fact_walmart_wfs_fee_actual x
   WHERE x.source_account_ref=:account AND x.store_id=:store
   AND x.platform_order_no=b.platform_order_no AND trim(x.msku)=o.sku
   AND x.source_type='lingxing_profit_order_v2' AND x.id<>b.id
   AND (x.collection_id IS NULL OR x.collection_id=b.collection_id OR
   (x.item_id,x.sales_num,x.actual_fee_amount,x.currency_code,x.settlement_date)
   IS DISTINCT FROM
   (b.item_id,b.sales_num,b.actual_fee_amount,b.currency_code,b.settlement_date)))
"""


def matched_orders(session: Session, account: str, store: str, collection: UUID):
    rows = session.execute(text(MATCHED), dict(account=account, store=store, collection=collection))
    from app.modules.warehouse_wfs.history_archive import active

    result = {(r.item, r.sku, r.platform_order_no): r for r in rows}
    archive = active(session)
    if archive is not None:
        archive.append_matches(result, account, store, collection)
    return result


def observe(
    session: Session,
    *,
    actual: ResolvedWfsFee,
    item: str,
    standard: Decimal,
    standard_item: bool | None,
    evidence: UUID,
    orders: dict,
    as_of: date,
    batch: list | None = None,
) -> int:
    """Collect validated orders first. Count votes only once all snapshots are known."""
    from app.modules.warehouse_wfs.billing_mode import ballots

    votes = ballots(actual, item, standard, standard_item, evidence, orders, as_of)
    if batch is None:
        return save_batch(session, actual.source_account_ref, actual.store_id, votes)
    batch.extend(votes)
    return len(votes)


def save_batch(session: Session, account: str, store: str, observations: list) -> int:
    """Reduce order ballots to sale days before passing them to the writer."""
    from app.modules.base_data_linkage.release_policy import allow_wfs_period_write
    from app.modules.warehouse_wfs.billing_mode import prepare_days

    if not observations:
        return 0
    if not allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    days = prepare_days(session, account, store, observations)
    return _write_daily(session, account, store, days) if days else 0


def _write_daily(session: Session, account: str, store: str, observations: list) -> int:
    """Bound SQL round trips and coalesce work across SKUs in the same store."""
    if not observations:
        return 0
    from app.modules.base_data_linkage.release_policy import allow_wfs_period_write

    if not allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    from app.modules.integration_sync.data_pages_sem_source import lock_operating_mart

    # Serialize publication with daily sales, including days not yet booked.
    from app.modules.warehouse_wfs.billing_mode import protected_days

    lock_operating_mart(session, account)
    observations = protected_days(session, account, store, observations)
    if not observations:
        return 0
    prices = defaultdict(set)
    for row in observations:
        key = row["item"], row["sku"], row["sale_date"]
        prices[key].add(
            (Decimal(row["value"]), Decimal(row["standard"]), row.get("low_price_applicable"))
        )
    observations = [
        row for row in observations if len(prices[row["item"], row["sku"], row["sale_date"]]) == 1
    ]
    added = []
    for offset in range(0, len(observations), 1000):
        added.extend(
            session.execute(
                text(
                    "\n"
                    "          INSERT INTO ops_wfs_operating_rates\n"
                    "          (source_account_ref,store_id,item_id,msku,sale_day,"
                    "charged_base,standard_base,evidence_id,low_price_applicable)\n"
                    "          SELECT :account,:store,item,sku,sale_date,value,standard,"
                    "evidence,low_price_applicable\n"
                    "          FROM jsonb_to_recordset(CAST(:payload AS jsonb)) AS x(\n"
                    "              item text,sku text,sale_date date,value numeric,standard "
                    "numeric,evidence uuid,low_price_applicable boolean)\n"
                    "          ORDER BY item,sku,sale_date\n"
                    "          ON CONFLICT DO NOTHING RETURNING sale_day,evidence_id,item_id,"
                    "msku\n"
                    "        "
                ),
                dict(
                    account=account,
                    store=store,
                    payload=json.dumps(observations[offset : offset + 1000]),
                ),
            )
        )
    earliest = {}
    for row in added:
        key = row.item_id, row.msku
        if key not in earliest or row.sale_day < earliest[key].sale_day:
            earliest[key] = row
    for r in earliest.values():
        queue.record_intent(
            session,
            source_account_ref=account,
            source_kind="wfs_rate",
            source_event_key=f"rate:{r.evidence_id}:{r.sale_day}",
            old_scope=None,
            new_scope=queue.ImpactScope(
                store_ids=(store,),
                item_ids=(r.item_id,),
                sku_aliases=(r.msku,),
                date_from=r.sale_day,
            ),
        )
    return len(added)


class PeriodRates(dict):
    """Keep the classification used when the abnormal base fee was first booked."""

    def __init__(self, rows):
        super().__init__()
        self.eligibility = {}
        self.normal_today = {}
        self.nonstandard: set[Identity] = set()
        self.standard: set[Identity] = set()
        for row in rows:
            key = row.store_id, row.item_id, row.msku
            from app.modules.warehouse_wfs.settled_basis import period_adjustment

            self.eligibility[key] = row.low_price_applicable
            abnormal = period_adjustment(row.charged_base, row.standard_base)
            self[key] = row.charged_base if abnormal else None
            if not abnormal and getattr(row, "observed_today", False):
                self.normal_today[key] = row.standard_base
            if abnormal and row.low_price_applicable is False:
                self.nonstandard.add(key)
            if abnormal and row.low_price_applicable is True:
                self.standard.add(key)


def confirmed_nonstandard(rates, key: Identity) -> bool:
    return isinstance(rates, PeriodRates) and key in rates.nonstandard


def period_rates(
    session: Session, account: str, day: date, rebuilding: bool = False
) -> dict[Identity, Decimal | None]:
    """A normal observation is distinct from missing history."""
    rows = session.execute(
        text("""
      SELECT DISTINCT ON (store_id,item_id,msku)
          store_id,item_id,msku,charged_base,standard_base,low_price_applicable,
          sale_day=:day AS observed_today
      FROM ops_wfs_operating_rates
      WHERE source_account_ref=:account AND sale_day<=:day
      ORDER BY store_id,item_id,msku,sale_day DESC
    """),
        dict(account=account, day=day),
    )
    from app.modules.warehouse_wfs.settled_basis import refine_amounts

    materialized = list(rows)
    if rebuilding:
        from app.modules.warehouse_wfs.rate_replay import raw_amounts

        return raw_amounts(session, account, day, PeriodRates(materialized), materialized)
    return refine_amounts(session, account, day, PeriodRates(materialized), materialized)


def active_rates(
    session: Session, account: str, day: date, rebuilding: bool = False
) -> dict[Identity, Decimal]:
    rates = period_rates(session, account, day, rebuilding)
    for key in [key for key, amount in rates.items() if amount is None]:
        del rates[key]
    return rates


def protected_cost(base: Decimal, quantity: Decimal, surcharge: Decimal) -> tuple[Decimal, Decimal]:
    if base <= 0 or quantity < 0 or surcharge < 0:
        raise ValueError("WFS_OPERATING_COST_INVALID")
    total = base * quantity + surcharge
    return (total / quantity if quantity else base, total)
