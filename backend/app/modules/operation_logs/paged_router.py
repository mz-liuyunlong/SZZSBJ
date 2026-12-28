"""Paginated operation log listing with server-side ownership enforcement."""

from __future__ import annotations

from datetime import date, datetime
from json import dumps
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_any_permission
from app.db.session import get_db_session
from app.modules.data_pages.field_access import (
    ORDER_PROFIT_GROSS_PROFIT_PERMISSION,
)
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.operation_logs.access import LogAccess, require_log_access

router = APIRouter()

# Group every candidate UID before matching the caller. A missing or conflicting
# UID vetoes the whole SKU, exactly as in owns_sku_sql. Names never grant access.
_SKU_OWNERS = """
sku_owners as (
  select pi.source_account_ref, pi.lingxing_sku_code,
         case when count(distinct nullif(btrim(pi.owner_uid), '')) = 1
                   and bool_and(nullif(btrim(pi.owner_uid), '') is not null)
              then max(btrim(pi.owner_uid)) end as verified_uid,
         case when nullif(btrim(pi.lingxing_sku_code), '') is not null
                   and count(distinct nullif(btrim(pi.owner_name), '')) = 1
              then max(nullif(btrim(pi.owner_name), '')) end as display_name
  from dwd_lingxing_sku_product_info_current pi
  where pi.source_account_ref = any(:accounts)
  group by pi.source_account_ref, pi.lingxing_sku_code
), assigned as (
  select o.source_account_ref, o.lingxing_sku_code
  from sku_owners o
  join ops_lingxing_owner_user_mappings m
    on m.source_account_ref = o.source_account_ref and m.owner_uid = o.verified_uid
  where m.app_user_id = :user_id
)
"""

# A visible row always needs a non-archived current listing. The unique
# (account, store, item) identifies that same listing for the final owner check.
# Neither historical sales nor a previous author can grant page visibility.
_SQL = f"""
with {_SKU_OWNERS}, visible_listings as materialized (
  select l.source_account_ref, l.store_id, l.store_name, l.item_id,
         coalesce(l.msku, '') as msku, coalesce(l.local_sku, '') as sku,
         coalesce(l.title, '') as title, coalesce(
           case when o.verified_uid is not null then o.display_name end, :unknown_owner
         ) as owner,
         l.sale_price_amount as price
  from mart_listing_management_current l
  left join sku_owners o on o.source_account_ref = l.source_account_ref
    and o.lingxing_sku_code = l.local_sku
  where l.source_account_ref = any(:accounts)
    and (:is_admin or (l.source_account_ref, l.local_sku) in (select * from assigned))
    and not exists (
      select 1 from listing_archive_states archive_state
      where archive_state.listing_id = l.id and archive_state.is_archived is true
    )
), zero_stock as (
  select source_account_ref, store_id, item_id, snapshot_date_la
  from fact_walmart_listing_inventory_daily
  where source_account_ref = any(:accounts)
    and snapshot_date_la between :start and :end
    and wfs_available_quantity = 0
), current_keys as materialized (
  select l.*, (cast(:start as date) + dates.day_offset) as log_date
  from visible_listings l
  -- Integer bounds let PostgreSQL estimate the actual 1-31 days instead of 1000.
  cross join generate_series(0, cast(:end as date) - cast(:start as date)) dates(day_offset)
), latest_manual as (
  select distinct on (source_account_ref, log_date, store_id, item_id, msku)
         source_account_ref, log_date, store_id, item_id, msku,
         log_content, revision, work_type, work_types_json, observe_days, status
  from ops_manual_operation_logs
  where source_account_ref = any(:accounts)
    and log_date between :start and :end
    and created_by_user_id = :user_id and source_kind = 'manual'
  order by source_account_ref, log_date, store_id, item_id, msku, id desc
), annotated as (
  select i.*, coalesce(m.log_content, '') as manual_content,
         coalesce(m.revision, 0) as revision,
         coalesce(m.work_type, '其他') as work_type,
         coalesce(m.work_types_json, '[]'::jsonb) as work_types_json,
         m.observe_days, coalesce(m.status, 'draft') as edit_status
  from current_keys i
  left join latest_manual m using (source_account_ref, log_date, store_id, item_id, msku)
), filtered as (
  select a.* from annotated a
  where (:owners_empty or a.owner = any(:owners))
    -- OPLOG_DATED_WFS_SNAPSHOT_FILTER_V2
    and not exists (
        select 1
        from zero_stock inventory_day
        where inventory_day.source_account_ref = a.source_account_ref
          and inventory_day.store_id = a.store_id
          and inventory_day.item_id = a.item_id
          and inventory_day.snapshot_date_la = a.log_date
    )
    and (:stores_empty or a.store_name = any(:stores))
    and (:works_empty or a.work_type = any(:works))
    and (
      :system_filter = 'all'
      or (:system_filter = 'has' and exists (
        select 1 from ops_system_operation_events e
        where e.source_account_ref = a.source_account_ref
          and e.event_date = a.log_date
          and e.store_id = a.store_id and e.item_id = a.item_id
          and e.msku = a.msku
      ))
      or (:system_filter = 'missing' and not exists (
        select 1 from ops_system_operation_events e
        where e.source_account_ref = a.source_account_ref
          and e.event_date = a.log_date
          and e.store_id = a.store_id and e.item_id = a.item_id
          and e.msku = a.msku
      ))
    )
    and (:keyword_empty or (case :search_field
      when 'productId' then a.item_id
      when 'sku' then a.sku
      when 'productName' then a.title
      when 'store' then a.store_name
      when 'owner' then a.owner
      when 'date' then a.log_date::text
      else a.item_id end) ilike :keyword)
    and (:batch_empty or exists (
      select 1 from unnest(cast(:batch_values as text[])) b(value)
      where a.item_id ilike '%' || b.value || '%'
         or a.sku ilike '%' || b.value || '%'
         or a.title ilike '%' || b.value || '%'
         or a.store_name ilike '%' || b.value || '%'
         or a.owner ilike '%' || b.value || '%'
         or a.log_date::text ilike '%' || b.value || '%'
    ))
)
"""


@router.get("/rows/query")
def query_rows(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
    _: Annotated[
        Principal,
        Depends(
            require_any_permission(
                "page:operations:log:view",
                "page:sales:daily-sales:view",
            )
        ),
    ],
    accounts: Annotated[frozenset[str], Depends(require_source_account_scope)],
    access: Annotated[LogAccess, Depends(require_log_access)],
    start_date: date | None = None,
    end_date: date | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    owner: Annotated[list[str] | None, Query()] = None,
    store: Annotated[list[str] | None, Query()] = None,
    work_type: Annotated[list[str] | None, Query()] = None,
    system_log: Literal["all", "has", "missing"] = "all",
    search_field: Literal[
        "productId", "sku", "productName", "store", "owner", "date"
    ] = "productId",
    keyword: str = "",
    batch_value: Annotated[list[str] | None, Query()] = None,
    include_events: bool = False,
):
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    start, end = start_date or today, end_date or today

    if start > end or (end - start).days > 30 or end > today:
        raise ApiError(code="OPERATION_LOG_DATE_RANGE_INVALID", status_code=422)

    allowed = list(access.accounts.intersection(accounts))
    if not allowed:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)

    if batch_value and len(batch_value) > 1000:
        raise ApiError(
            code="OPERATION_LOG_BATCH_SEARCH_TOO_LARGE",
            status_code=422,
        )

    params = {
        "accounts": allowed,
        "is_admin": access.is_admin,
        "unknown_owner": "未确认" if access.is_admin else access.display_name,
        "user_id": access.user_id,
        "start": start,
        "end": end,
        "owners": owner or [],
        "stores": store or [],
        "works": work_type or [],
        "owners_empty": not bool(owner),
        "stores_empty": not bool(store),
        "works_empty": not bool(work_type),
        "system_filter": system_log,
        "keyword_empty": not bool(keyword.strip()),
        "search_field": search_field,
        "keyword": "%" + keyword.strip() + "%",
        "batch_empty": not bool(batch_value),
        "batch_values": [value.strip() for value in (batch_value or []) if value.strip()],
        "limit": page_size,
        "offset": (page - 1) * page_size,
    }

    results = (
        session.execute(
            text(
                _SQL
                + """
        -- Only fetch counters and links for this page, never for skipped rows.
        , page_rows as (
          select f.*, count(*) over() as page_total
          from filtered f
          order by f.log_date desc, f.source_account_ref, f.store_id, f.item_id, f.msku
          limit :limit offset :offset
        )
        select f.*,
          (select count(*) from ops_system_operation_events e
           where e.source_account_ref = f.source_account_ref
             and e.event_date = f.log_date
             and e.store_id = f.store_id and e.item_id = f.item_id
             and e.msku = f.msku) as system_count,
          (select count(*) from ops_manual_operation_logs m
           where m.source_account_ref = f.source_account_ref
             and m.log_date = f.log_date
             and m.store_id = f.store_id and m.item_id = f.item_id
             and m.msku = f.msku
             and (:is_admin or m.created_by_user_id = :user_id)
          ) as manual_count,
          (select k.entry_url from ops_operation_log_links k
           where k.source_account_ref = f.source_account_ref
             and k.store_id = f.store_id and k.item_id = f.item_id
             and k.entry_type = 'keyword') as keyword_url,
          (select k.entry_url from ops_operation_log_links k
           where k.source_account_ref = f.source_account_ref
             and k.store_id = f.store_id and k.item_id = f.item_id
             and k.entry_type = 'ad') as ad_url
        from page_rows f
        order by f.log_date desc, f.source_account_ref, f.store_id, f.item_id, f.msku
        """
            ),
            params,
        )
        .mappings()
        .all()
    )

    # One query returns the selected page and its filtered total.
    # An empty page still requires a count query for correct pagination.
    total = (
        int(results[0]["page_total"])
        if results
        else int(session.scalar(text(_SQL + "select count(*) from filtered"), params) or 0)
    )

    # LEGACY_HISTORY_PAGE_OVERLAY_V2
    # History is read-only, never copied into editable manualLog.
    history_by_key = {}

    if results:
        keys = [
            {
                "day": r["log_date"].isoformat(),
                "account": r["source_account_ref"],
                "store": r["store_id"],
                "item": r["item_id"],
                "msku": r["msku"],
            }
            for r in results
        ]

        historic = (
            session.execute(
                text(f"""
                with {_SKU_OWNERS}, selected as (
                    select x.day::date as day,
                           x.account, x.store, x.item, x.msku
                    from jsonb_to_recordset(cast(:keys as jsonb))
                    as x(
                        day text,
                        account text,
                        store text,
                        item text,
                        msku text
                    )
                ),
                authorized as (
                    select s.*
                    from selected s
                    where :is_admin
                       or exists (
                           select 1
                           from mart_listing_management_current l
                           where l.source_account_ref = s.account
                             and l.store_id = s.store
                             and l.item_id = s.item
                             and coalesce(l.msku, '') = s.msku
                             and (l.source_account_ref, l.local_sku) in (select * from assigned)
                       )
                       or exists (
                           select 1
                           from mart_daily_sales_item_day d
                           where d.source_account_ref = s.account
                             and d.store_id = s.store
                             and d.item_id = s.item
                             and coalesce(d.msku, '') = s.msku
                             and d.business_date_la = s.day
                             and (d.source_account_ref, d.local_sku) in (select * from assigned)
                       )
                )
                select
                    s.day, s.account, s.store, s.item, s.msku,
                    coalesce((
                        select m.log_content
                        from ops_manual_operation_logs m
                        where m.source_kind = 'legacy'
                          and m.source_account_ref = s.account
                          and m.log_date = s.day
                          and m.store_id = s.store
                          and m.item_id = s.item
                          and m.msku = s.msku
                          and nullif(btrim(m.log_content), '') is not null
                        order by m.id desc
                        limit 1
                    ), '') as legacy_content,
                    (
                        select count(*)
                        from ops_manual_operation_logs m
                        where m.source_kind = 'legacy'
                          and m.source_account_ref = s.account
                          and m.log_date = s.day
                          and m.store_id = s.store
                          and m.item_id = s.item
                          and m.msku = s.msku
                    ) as legacy_count
                from authorized s
            """),
                {
                    "keys": dumps(keys, ensure_ascii=False),
                    "accounts": allowed,
                    "is_admin": access.is_admin,
                    "user_id": access.user_id,
                },
            )
            .mappings()
            .all()
        )

        history_by_key = {
            (h["day"], h["account"], h["store"], h["item"], h["msku"]): {
                "content": h["legacy_content"],
                "count": int(h["legacy_count"]),
            }
            for h in historic
        }

    # OPLOG_PAGE_METRICS_V3
    # The seven-day window ends on each row's LA business day.
    # WFS inventory comes from the current listing snapshot.
    profit_allowed = has_permission(
        _,
        ORDER_PROFIT_GROSS_PROFIT_PERMISSION,
    )

    metric_keys = [
        {
            "day": r["log_date"].isoformat(),
            "account": r["source_account_ref"],
            "store": r["store_id"],
            "item": r["item_id"],
            "msku": r["msku"],
        }
        for r in results
    ]

    metrics_by_key = {}

    if metric_keys:
        metrics = (
            session.execute(
                text("""
                WITH selected AS (
                    SELECT
                        x.day::date AS day,
                        x.account,
                        x.store,
                        x.item,
                        x.msku
                    FROM jsonb_to_recordset(
                        CAST(:metric_keys AS jsonb)
                    ) AS x(
                        day text,
                        account text,
                        store text,
                        item text,
                        msku text
                    )
                )
                SELECT
                    s.day,
                    s.account,
                    s.store,
                    s.item,
                    s.msku,
                    CASE
                        WHEN :profit_allowed
                         AND p.row_count > 0
                         AND p.missing_profit = 0
                         AND p.incomplete_cost = 0
                         AND p.non_usd_profit = 0
                        THEN p.profit_total
                        ELSE NULL
                    END AS profit_7d,
                    inventory_day.wfs_available_quantity AS wfs_available
                FROM selected s
                LEFT JOIN LATERAL (
                    SELECT
                        COUNT(*) AS row_count,
                        COUNT(*) FILTER (
                            WHERE d.gross_profit_amount IS NULL
                        ) AS missing_profit,
                        COUNT(*) FILTER (
                            WHERE d.cost_status <> 'complete'
                        ) AS incomplete_cost,
                        COUNT(*) FILTER (
                            WHERE COALESCE(
                                d.gross_profit_currency_code,
                                'USD'
                            ) <> 'USD'
                        ) AS non_usd_profit,
                        SUM(d.gross_profit_amount) AS profit_total
                    FROM mart_daily_sales_item_day d
                    WHERE d.source_account_ref = s.account
                      AND d.store_id = s.store
                      AND d.item_id = s.item
                      AND COALESCE(d.msku, '') = s.msku
                      AND d.business_date_la
                          BETWEEN (s.day - 6) AND s.day
                ) p ON TRUE
                LEFT JOIN fact_walmart_listing_inventory_daily inventory_day
                  ON inventory_day.source_account_ref = s.account
                 AND inventory_day.store_id = s.store
                 AND inventory_day.item_id = s.item
                 AND inventory_day.snapshot_date_la = s.day
            """),
                {
                    "metric_keys": dumps(metric_keys, ensure_ascii=False),
                    "profit_allowed": profit_allowed,
                },
            )
            .mappings()
            .all()
        )

        metrics_by_key = {
            (m["day"], m["account"], m["store"], m["item"], m["msku"]): m for m in metrics
        }

    # Options span the full matching result, independent of page and selected names.
    owners = (
        session.scalars(
            text(_SQL + "select distinct owner from filtered order by owner"),
            {**params, "owners_empty": True},
        ).all()
        if access.is_admin
        else sorted({r["owner"] for r in results if r["owner"]})
    )

    rows = []
    revisions = {}

    for r in results:
        row_id = "|".join(
            (
                r["log_date"].isoformat(),
                r["source_account_ref"],
                r["store_id"],
                r["item_id"],
                r["msku"],
            )
        )

        revisions[row_id] = int(r["revision"])

        metric = metrics_by_key.get(
            (
                r["log_date"],
                r["source_account_ref"],
                r["store_id"],
                r["item_id"],
                r["msku"],
            ),
            {},
        )

        legacy = history_by_key.get(
            (
                r["log_date"],
                r["source_account_ref"],
                r["store_id"],
                r["item_id"],
                r["msku"],
            ),
            {"content": "", "count": 0},
        )

        rows.append(
            {
                "id": row_id,
                "date": r["log_date"].isoformat(),
                "sourceAccountRef": r["source_account_ref"],
                "storeId": r["store_id"],
                "msku": r["msku"],
                "productId": r["item_id"],
                "sku": r["sku"],
                "productName": r["title"],
                "store": r["store_name"],
                "owner": r["owner"],
                "workType": r["work_type"],
                "workTypes": list(r["work_types_json"] or []),
                "observeDays": r["observe_days"],
                "conversionRate": None,
                "salePrice": float(r["price"]) if r["price"] is not None else None,
                "keywordEntryStatus": "ok" if r["keyword_url"] else "missing",
                "keywordUrl": r["keyword_url"],
                "adEntryStatus": "ok" if r["ad_url"] else "missing",
                "adUrl": r["ad_url"],
                "systemLogCount": int(r["system_count"]),
                "profit7d": (
                    float(metric["profit_7d"]) if metric.get("profit_7d") is not None else None
                ),
                "wfsAvailableInventory": (
                    float(metric["wfs_available"])
                    if metric.get("wfs_available") is not None
                    else None
                ),
                "manualLog": r["manual_content"],
                "legacyManualLog": legacy["content"],
                "legacyManualCount": legacy["count"],
                "manualEntryCount": (
                    int(r["manual_count"]) + (0 if access.is_admin else legacy["count"])
                ),
                "status": (
                    "已保存"
                    if (
                        r["edit_status"] == "submitted"
                        or (not r["manual_content"] and bool(legacy["content"]))
                    )
                    else "草稿"
                    if r["manual_content"]
                    else "缺记录"
                ),
            }
        )

    events = []

    if include_events and any(int(r["system_count"]) > 0 for r in results):
        event_targets = [r for r in results if int(r["system_count"]) > 0]
        conditions = []

        for i, r in enumerate(event_targets):
            conditions.append(
                f"(e.source_account_ref=:ea{i} "
                f"and e.event_date=:ed{i} "
                f"and e.store_id=:es{i} "
                f"and e.item_id=:ei{i} "
                f"and e.msku=:em{i})"
            )
            params.update(
                {
                    f"ea{i}": r["source_account_ref"],
                    f"ed{i}": r["log_date"],
                    f"es{i}": r["store_id"],
                    f"ei{i}": r["item_id"],
                    f"em{i}": r["msku"],
                }
            )

        records = (
            session.execute(
                text(
                    """
            select e.legacy_id, e.source_account_ref,
                   e.event_date, e.store_id, e.item_id, e.msku,
                   e.action_type, e.object_name, e.log_content
            from ops_system_operation_events e
            where """
                    + " or ".join(conditions)
                    + """
            order by e.event_date desc, e.legacy_id
            limit 20001
            """
                ),
                params,
            )
            .mappings()
            .all()
        )

        if len(records) > 20000:
            raise ApiError(
                code="OPERATION_LOG_EVENTS_TOO_LARGE",
                status_code=422,
            )

        events = [
            {
                "id": str(e["legacy_id"]),
                "time": e["event_date"].isoformat(),
                "date": e["event_date"].isoformat(),
                "sourceAccountRef": e["source_account_ref"],
                "storeId": e["store_id"],
                "msku": e["msku"],
                "productId": e["item_id"],
                "owner": "未确认",
                "type": e["action_type"],
                "object": e["object_name"],
                "before": "",
                "after": "",
                "source": "领星",
                "detail": e["log_content"],
            }
            for e in records
        ]

    return success_response(
        request,
        data={
            "rows": rows,
            "owners": owners,
            "revisions": revisions,
            "systemRecords": events,
            "total": total,
            "page": page,
            "pageSize": page_size,
        },
        meta=None,
    )
