"""Seal the approved historical SEM basis. Dry-run by default; no provider calls.

Run after migration 0118, with old MART workers stopped/drained. No MART
or ODS updates. Reject any difference from the approved historical total,
official item/day amounts, or persisted SKU/day rollups.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.integration_sync.data_pages_sem_source import (
    HISTORY_ACCOUNT,
    HISTORY_APPROVAL,
    HISTORY_START,
    HISTORY_TOTAL,
    OFFICIAL_START,
    lock_sem_mart,
)

PARAMS = {"account": HISTORY_ACCOUNT, "start": HISTORY_START, "end": OFFICIAL_START}


def seal(session: Session) -> int:
    lock_sem_mart(session, HISTORY_ACCOUNT, HISTORY_START)
    # Prevent an old runner or report download from changing the evidence.
    session.execute(text(
        "lock table fact_walmart_sem_history_day, mart_daily_sales_item_day, "
        "mart_order_profit_sku_day, biz_finance_unallocated_sem_lines, "
        "ods_walmart_sem_performance_daily in share row exclusive mode"
    ))
    daily = session.execute(text(
        "select business_date_la,store_id,item_id,msku,sem_ad_spend_amount "
        "from mart_daily_sales_item_day where source_account_ref=:account "
        "and business_date_la>=:start and business_date_la<:end and sem_ad_spend_amount<>0 "
        "order by business_date_la,store_id,item_id,msku"
    ), PARAMS).mappings().all()
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    items: dict[tuple[date, str, str], Decimal] = defaultdict(Decimal)
    seen: set[tuple[date, str, str, str]] = set()
    for row in daily:
        day = row["business_date_la"]
        store, item, sku = row["store_id"], row["item_id"], row["msku"]
        amount = Decimal(row["sem_ad_spend_amount"])
        key = (day, store, item, sku)
        if not all((store, item, sku)) or amount <= 0 or key in seen:
            raise RuntimeError("SEM_SEAL_INVALID_DAILY_IDENTITY")
        seen.add(key)
        items[(day, store, item)] += amount
        by_day[day].append({
            "store_id": store, "item_id": item, "msku": sku, "sem_ad_spend": str(amount),
        })
    total = sum(items.values(), Decimal(0))
    if total != HISTORY_TOTAL:
        raise RuntimeError("SEM_SEAL_APPROVED_TOTAL_MISMATCH")
    official = {
        (r["report_date"], r["store_id"], r["item_id"]): Decimal(r["amount"])
        for r in session.execute(text(
            "select report_date,store_id,item_id,sum(ad_spend) amount "
            "from ods_walmart_sem_performance_daily where source_account_ref=:account "
            "and report_date>=:start and report_date<:end and missing_since is null "
            "group by 1,2,3 having sum(ad_spend)<>0"
        ), PARAMS).mappings()
    }
    if official != dict(items):
        raise RuntimeError("SEM_SEAL_OFFICIAL_ITEM_DIFF")
    profit_diff = session.execute(text(
        "with d as (select business_date_la,coalesce(nullif(local_sku,''),item_id) sku,"
        "sum(sem_ad_spend_amount) amount from mart_daily_sales_item_day "
        "where source_account_ref=:account and business_date_la>=:start "
        "and business_date_la<:end group by 1,2 having sum(sem_ad_spend_amount)<>0),"
        "p as (select business_date_la,local_sku sku,sum(sem_ad_spend_amount) amount "
        "from mart_order_profit_sku_day where source_account_ref=:account "
        "and business_date_la>=:start and business_date_la<:end "
        "group by 1,2 having sum(sem_ad_spend_amount)<>0) "
        "select count(*) from d full join p using (business_date_la,sku) "
        "where d.amount is distinct from p.amount"
    ), PARAMS).scalar_one()
    if profit_diff:
        raise RuntimeError("SEM_SEAL_PROFIT_DIFF")
    active_reserves = session.execute(text(
        "select count(*) from biz_finance_unallocated_sem_lines "
        "where source_account_ref=:account and business_date_la>=:start "
        "and business_date_la<:end and is_current=true and spend_amount_usd<>0"
    ), PARAMS).scalar_one()
    if active_reserves:
        raise RuntimeError("SEM_SEAL_ACTIVE_RESERVES")
    days = (OFFICIAL_START - HISTORY_START).days
    for n in range(days):
        day = HISTORY_START + timedelta(days=n)
        rows = by_day[day]
        amount = sum((Decimal(r["sem_ad_spend"]) for r in rows), Decimal(0))
        values = {
            "account": HISTORY_ACCOUNT, "day": day, "rows": json.dumps(rows),
            "amount": amount, "approval": HISTORY_APPROVAL, "now": datetime.now(UTC),
        }
        session.execute(text(
            "insert into fact_walmart_sem_history_day "
            "(source_account_ref,business_date_la,rows_json,spend_amount_usd,"
            "currency_code,approval_ref,created_at) "
            "values (:account,:day,cast(:rows as jsonb),:amount,'USD',:approval,:now) "
            "on conflict (source_account_ref,business_date_la) do nothing"
        ), values)
        matches = session.execute(text(
            "select count(*) from fact_walmart_sem_history_day where "
            "source_account_ref=:account and business_date_la=:day "
            "and rows_json=cast(:rows as jsonb) and spend_amount_usd=:amount "
            "and approval_ref=:approval and currency_code='USD'"
        ), values).scalar_one()
        if matches != 1:
            raise RuntimeError("SEM_SEAL_EXISTING_SNAPSHOT_DIFF")
    print(f"SEM_HISTORY_DAYS={days} ROWS={len(daily)} TOTAL={total:.2f} ITEM_DIFF=0 PROFIT_DIFF=0")
    return days


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with get_session_factory()() as session:
        try:
            seal(session)
            if args.apply:
                session.commit()
                print("SEM_HISTORY_SEALED=YES")
            else:
                session.rollback()
                print("SEM_HISTORY_SEALED=NO DRY_RUN=YES")
        except Exception:
            session.rollback()
            raise


if __name__ == "__main__":
    main()
