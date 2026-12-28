"""Single SEM input for the Daily Sales/Profit MART transaction.

Preserve approved primary-account history in the same MART transaction;
the live source is the existing official performance ODS. Legacy accounts and dates before the
approved history keep their existing source. No provider calls are made here.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from app.modules.integration_sync.data_pages_mart_invariants import DataPagesMartInvariantError

HISTORY_START = date(2026, 5, 1)
OFFICIAL_START = date(2026, 12, 8)
HISTORY_ACCOUNT = "primary"
HISTORY_TOTAL = Decimal("23268.7100")


def sem_source_mode(account: str, day: date) -> str:
    if account != HISTORY_ACCOUNT or day < HISTORY_START:
        return "legacy"
    return "history" if day < OFFICIAL_START else "official"


def lock_operating_mart(session: Session, account: str) -> None:
    """Serialize rate publication and daily MART updates for the same account."""
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"data-pages-sem-mart:{account}"},
    )


def lock_sem_mart(session: Session, account: str, day: date) -> None:
    # Retain the date argument for the existing daily and refund writers.
    lock_operating_mart(session, account)


def _money(value: object) -> Decimal:
    return Decimal(str(value if value is not None else 0))


def _key(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (str(row["store_id"] or ""), str(row["item_id"] or ""), str(row["msku"] or ""))


def _booked(session: Session, account: str, day: date) -> dict[tuple[str, str, str], Decimal]:
    rows = session.execute(
        text(
            "select store_id,item_id,msku,sum(sem_ad_spend_amount) amount "
            "from mart_daily_sales_item_day where source_account_ref=:account "
            "and business_date_la=:day group by 1,2,3 "
            "having sum(sem_ad_spend_amount)<>0"
        ),
        {"account": account, "day": day},
    ).mappings()
    return {_key(row): _money(row["amount"]) for row in rows}


def _sku_amounts(session: Session, account: str, day: date, *, daily: bool) -> dict[str, Decimal]:
    table = "mart_daily_sales_item_day" if daily else "mart_order_profit_sku_day"
    key = "coalesce(nullif(local_sku,''),item_id)" if daily else "local_sku"
    rows = session.execute(
        text(
            f"select {key} sku,sum(sem_ad_spend_amount) amount from {table} "
            "where source_account_ref=:account and business_date_la=:day "
            "group by 1 having sum(sem_ad_spend_amount)<>0"
        ),
        {"account": account, "day": day},
    ).mappings()
    return {str(row["sku"]): _money(row["amount"]) for row in rows}


def assert_sem_profit_rollup(session: Session, account: str, day: date) -> None:
    if sem_source_mode(account, day) == "legacy":
        return
    if _sku_amounts(session, account, day, daily=True) != _sku_amounts(
        session, account, day, daily=False
    ):
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_PROFIT_MISMATCH", business_date=day)


def _current_reserves(session: Session, account: str, day: date) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in session.execute(
            text(
                "select store_id,task_id,row_index,raw_hash,campaign_id,candidate_item_id,"
                "spend_amount_usd,reason_code from biz_finance_unallocated_sem_lines "
                "where source_account_ref=:account and business_date_la=:day and is_current=true"
            ),
            {"account": account, "day": day},
        ).mappings()
    ]


def _reserve_key(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        row["store_id"],
        row["task_id"],
        row["row_index"],
        row["raw_hash"],
        row["campaign_id"],
        row["candidate_item_id"],
        _money(row["spend_amount_usd"]),
        row["reason_code"],
    )


@dataclass
class SemDaySource:
    mode: str
    booked: dict[tuple[str, str, str], Decimal]
    ready_stores: set[str]
    reserves: list[dict[str, Any]]
    retained_reserve_total: Decimal
    needs_refresh: bool
    source_total: Decimal | None = None
    historical_sku_amounts: dict[str, Decimal] | None = None

    @property
    def expected(self) -> Decimal:
        if self.source_total is not None:
            return self.source_total
        return (
            sum(self.booked.values(), Decimal(0))
            + sum((_money(row["spend_amount_usd"]) for row in self.reserves), Decimal(0))
            + self.retained_reserve_total
        )

    def bindings(self) -> dict[str, str]:
        return {
            "sem_input": json.dumps(
                [
                    {"store_id": k[0], "item_id": k[1], "msku": k[2], "sem_ad_spend": str(v)}
                    for k, v in sorted(self.booked.items())
                    if v
                ]
            ),
            "sem_source_mode": self.mode,
            "sem_ready_stores": json.dumps(sorted(self.ready_stores)),
        }


# An empty report never invalidates the previous usable report. The report
# normally lags two days: require a completed, nonempty report covering a
# mature LA day, and reject active rows without matching download evidence.
_OFFICIAL_ROWS = text(
    """
    with ready as (
        select r.store_id
        from (
            select distinct on (store_id) *
            from ods_walmart_sem_report_requests
            where source_account_ref=:account and status='downloaded'
              and row_count>0 and csv_sha256 is not null
              and data_start_date<=:day and data_end_date>=:day
              and finished_at is not null
            order by store_id,requested_at desc,finished_at desc,request_id desc
        ) r
        where cast(r.requested_at at time zone 'America/Los_Angeles' as date)>=:day+2
          and not exists (
            select 1 from ods_walmart_sem_performance_daily p
            where p.source_account_ref=:account and p.store_id=r.store_id
              and p.report_date=:day and p.missing_since is null
              and not exists (
                select 1 from ods_walmart_sem_report_requests evidence
                where evidence.source_account_ref=p.source_account_ref
                  and evidence.store_id=p.store_id
                  and evidence.request_id=p.report_request_id
                  and evidence.request_id=r.request_id
                  and evidence.status='downloaded' and evidence.row_count>0
                  and evidence.csv_sha256 is not null
                  and evidence.data_start_date<=p.report_date
                  and evidence.data_end_date>=p.report_date
              )
          )
    )
    select ready.store_id,p.id,p.item_id,p.campaign_id,p.row_hash,p.ad_spend,
           l.msku,l.msku_count
    from ready
    left join ods_walmart_sem_performance_daily p
      on p.source_account_ref=:account and p.store_id=ready.store_id
      and p.report_date=:day and p.missing_since is null
    left join lateral (
        select min(trim(msku)) msku,count(distinct trim(msku)) msku_count
        from dim_walmart_listings l
        where l.source_account_ref=:account and l.store_id=p.store_id
          and l.item_id=p.item_id and nullif(trim(msku),'') is not null
    ) l on true
    """
)


def load_sem_day_source(session: Session, account: str, day: date) -> SemDaySource | None:
    mode = sem_source_mode(account, day)
    if mode == "legacy":
        return None
    lock_sem_mart(session, account, day)
    before = _booked(session, account, day)
    prior_reserves = _current_reserves(session, account, day)
    if any(not all(key) or amount <= 0 for key, amount in before.items()):
        raise DataPagesMartInvariantError(
            "DATA_PAGES_SEM_PRIOR_IDENTITY_INVALID", business_date=day
        )
    if mode == "history":
        # No new table: verify the full approved amount before any deletion.
        # An already damaged history must be restored from the approved backups,
        # never silently accepted as the new baseline.
        params = {"account": account, "start": HISTORY_START, "end": OFFICIAL_START}
        totals = (
            session.execute(
                text(
                    "select (select coalesce(sum(sem_ad_spend_amount),0) "
                    "from mart_daily_sales_item_day where source_account_ref=:account "
                    "and business_date_la>=:start and business_date_la<:end) daily, "
                    "(select coalesce(sum(sem_ad_spend_amount),0) "
                    "from mart_order_profit_sku_day where source_account_ref=:account "
                    "and business_date_la>=:start and business_date_la<:end) profit, "
                    "(select coalesce(sum(spend_amount_usd),0) "
                    "from biz_finance_unallocated_sem_lines where source_account_ref=:account "
                    "and business_date_la>=:start and business_date_la<:end "
                    "and is_current=true) reserve"
                ),
                params,
            )
            .mappings()
            .one()
        )
        # The approved historical baseline includes current unallocated
        # expenses exactly once, not only the amounts attributed to SKUs.
        historical_reserve = _money(totals["reserve"])
        if (
            _money(totals["daily"]) + historical_reserve != HISTORY_TOTAL
            or _money(totals["profit"]) + historical_reserve != HISTORY_TOTAL
        ):
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_HISTORY_BASELINE_MISMATCH", business_date=day
            )
        historical_skus = _sku_amounts(session, account, day, daily=True)
        if historical_skus != _sku_amounts(session, account, day, daily=False):
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_HISTORY_SKU_MISMATCH", business_date=day
            )
        return SemDaySource(
            "history",
            before,
            set(),
            [],
            sum((_money(row["spend_amount_usd"]) for row in prior_reserves), Decimal(0)),
            False,
            historical_sku_amounts=historical_skus,
        )

    ready: set[str] = set()
    observed: set[str] = set()
    raw_total = Decimal(0)
    booked: dict[tuple[str, str, str], Decimal] = {}
    reserves: list[dict[str, Any]] = []
    for row in session.execute(_OFFICIAL_ROWS, {"account": account, "day": day}).mappings():
        store = str(row["store_id"])
        ready.add(store)
        if row["id"] is None:
            continue
        observed.add(store)
        amount = _money(row["ad_spend"])
        raw_total += amount
        if not amount:
            continue
        if amount < 0:
            reason = "NEGATIVE_CREDIT_REVIEW"
        elif not row["msku_count"]:
            reason = "LISTING_NOT_FOUND"
        elif row["msku_count"] != 1:
            reason = "LISTING_IDENTITY_AMBIGUOUS"
        else:
            key = (store, str(row["item_id"]), str(row["msku"]))
            booked[key] = booked.get(key, Decimal(0)) + amount
            continue
        reserves.append(
            {
                "store_id": store,
                "task_id": f"official:{row['id']}",
                "row_index": 0,
                "raw_hash": row["row_hash"],
                "campaign_id": row["campaign_id"],
                "candidate_item_id": row["item_id"],
                "spend_amount_usd": amount,
                "reason_code": reason,
            }
        )

    # Only a verified store/day can replace its prior charges. Preserve all
    # other store/day bookings and reserves, without blocking sales/SP writes.
    # No explicit day rows is not proof of zero. If earlier spend or reserves
    # exist, keep them until a report supplies explicit day evidence.
    prior_stores = {k[0] for k in before} | {str(row["store_id"]) for row in prior_reserves}
    ready -= prior_stores - observed
    booked.update({k: v for k, v in before.items() if k[0] not in ready})
    retained = sum(
        (_money(row["spend_amount_usd"]) for row in prior_reserves if row["store_id"] not in ready),
        Decimal(0),
    )
    old_ready = {_reserve_key(row) for row in prior_reserves if row["store_id"] in ready}
    return SemDaySource(
        "official",
        booked,
        ready,
        reserves,
        retained,
        before != booked or old_ready != {_reserve_key(row) for row in reserves},
        raw_total + retained + sum((v for k, v in before.items() if k[0] not in ready), Decimal(0)),
    )


def sem_mart_insert_statement(statement: TextClause, source: SemDaySource | None) -> TextClause:
    """Replace only the SEM CTE; keep all existing sales/cost/profit SQL intact."""
    if source is None:
        return statement
    sql = str(statement)
    start = sql.index("sem_raw as (")
    # The next refund CTE is the exact boundary of the legacy SEM block.
    end = sql.index("r as (select r.source_account_ref", start)
    replacement = (
        "sem_resolved as (select cast(:day as date) sem_date,store_id,item_id,msku,sem_ad_spend "
        "from jsonb_to_recordset(cast(:sem_input as jsonb)) "
        "as x(store_id text,item_id text,msku text,sem_ad_spend numeric)),"
    )
    sql = sql[:start] + replacement + sql[end:]
    lineage = (
        "'sem_source',cast(:sem_source_mode as text),"
        "'sem_source_ready',case when cast(:sem_source_mode as text)='history' then true "
        "else jsonb_exists(cast(:sem_ready_stores as jsonb),k.store_id) end,"
    )
    anchor = "'basis','sale_stat_union_positive_ad_spend_union_refund_union_sample',"
    if sql.count(anchor) != 1:
        raise ValueError("DATA_PAGES_SEM_LINEAGE_ANCHOR_INVALID")
    sql = sql.replace(anchor, lineage + anchor, 1)
    return text(sql)


def assert_sem_bookings(session: Session, account: str, day: date, source: SemDaySource) -> None:
    if source.historical_sku_amounts is not None and (
        _sku_amounts(session, account, day, daily=True) != source.historical_sku_amounts
    ):
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_HISTORY_SKU_MISMATCH", business_date=day)
    if _booked(session, account, day) != source.booked:
        raise DataPagesMartInvariantError(
            "DATA_PAGES_SEM_ITEM_RECONCILIATION_FAILED", business_date=day
        )


def persist_sem_reserves(
    session: Session, account: str, day: date, source: SemDaySource
) -> Decimal:
    params = {"account": account, "day": day}
    if source.mode == "official" and source.ready_stores:
        session.execute(
            text(
                "update biz_finance_unallocated_sem_lines set is_current=false "
                "where source_account_ref=:account and business_date_la=:day "
                "and is_current=true and jsonb_exists(cast(:stores as jsonb),store_id)"
            ),
            {**params, "stores": json.dumps(sorted(source.ready_stores))},
        )
        if source.reserves:
            # The provider row hash also includes traffic and sales metrics.
            # Reopen reviewed exceptions only when their financial evidence
            # changes; a report replay or traffic-only correction is not enough.
            session.execute(
                text(
                    "insert into biz_finance_unallocated_sem_lines "
                    "(id,source_account_ref,business_date_la,store_id,task_id,row_index,raw_hash,"
                    "campaign_id,candidate_item_id,spend_amount_usd,reason_code,status,is_current,"
                    "created_at,last_seen_at) "
                    "values (gen_random_uuid(),:account,:day,:store_id,:task_id,:row_index,"
                    ":raw_hash,:campaign_id,:candidate_item_id,:spend_amount_usd,:reason_code,"
                    "'pending',true,now(),now()) "
                    "on conflict (source_account_ref,business_date_la,store_id,task_id,row_index) "
                    "do update set raw_hash=excluded.raw_hash,campaign_id=excluded.campaign_id,"
                    "candidate_item_id=excluded.candidate_item_id,"
                    "spend_amount_usd=excluded.spend_amount_usd,"
                    "reason_code=excluded.reason_code,is_current=true,last_seen_at=now(),"
                    "status=case when biz_finance_unallocated_sem_lines.status "
                    "in ('resolved','dismissed') and "
                    "(biz_finance_unallocated_sem_lines.campaign_id,"
                    "biz_finance_unallocated_sem_lines.candidate_item_id,"
                    "biz_finance_unallocated_sem_lines.spend_amount_usd,"
                    "biz_finance_unallocated_sem_lines.reason_code) is distinct from "
                    "(excluded.campaign_id,excluded.candidate_item_id,"
                    "excluded.spend_amount_usd,excluded.reason_code) "
                    "then 'pending' else biz_finance_unallocated_sem_lines.status end"
                ),
                [{**params, **row} for row in source.reserves],
            )
    return _money(
        session.execute(
            text(
                "select coalesce(sum(spend_amount_usd),0) from biz_finance_unallocated_sem_lines "
                "where source_account_ref=:account and business_date_la=:day and is_current=true"
            ),
            params,
        ).scalar_one()
    )


def official_refresh_days(
    session: Session, account: str, start: date, end: date
) -> tuple[date, ...]:
    """Include carried downloads and retries; never replay protected historical days."""
    if account != HISTORY_ACCOUNT or end < OFFICIAL_START:
        return ()
    rows = (
        session.execute(
            text(
                "select min(data_start_date) start_day,max(data_end_date) end_day "
                "from ods_walmart_sem_report_requests "
                "where source_account_ref=:account and status='downloaded' and row_count>0 "
                "and data_end_date>=:start and data_start_date<=:end"
            ),
            {"account": account, "start": max(start, OFFICIAL_START), "end": end},
        )
        .mappings()
        .one()
    )
    if rows["start_day"] is None:
        return ()
    low = max(OFFICIAL_START, start, rows["start_day"])
    high = min(end, rows["end_day"])
    return tuple(low + timedelta(days=n) for n in range((high - low).days + 1))


def refresh_official_sem_day(
    session: Session, account: str, day: date, heartbeat: Callable[[], None]
) -> int:
    """Publish SEM only; never reprice existing sales and cost facts."""
    from app.modules.integration_sync.data_pages_sem_publish import publish_sem_only

    source = load_sem_day_source(session, account, day)
    if source is None or not source.needs_refresh:
        return 0
    return publish_sem_only(session, account, day, source, heartbeat)
