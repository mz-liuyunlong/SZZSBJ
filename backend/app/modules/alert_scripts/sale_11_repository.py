"""Authorized internal reads only. No transaction or connection management."""

from datetime import date, datetime

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

from .sale_11 import Fill, FillDecision, Listing, Log, Preview, candidate_preview, decide_fills

_LISTINGS = text("""
    SELECT l.source_account_ref, l.store_id, l.item_id, l.msku, l.product_grade,
           l.wfs_available_quantity, l.lifecycle_status, l.local_sku, l.local_name, l.store_name,
           EXISTS (
               SELECT 1 FROM listing_archive_states a
               WHERE a.source_account_ref = l.source_account_ref
                 AND a.store_id = l.store_id AND a.item_id = l.item_id AND a.is_archived
           ) AS archived
    FROM mart_listing_management_current l
""")

_LOGS = text("""
    SELECT source_account_ref, store_id, item_id, msku, 'manual' AS source,
           id AS row_id, log_date AS day
    FROM ops_manual_operation_logs WHERE log_date BETWEEN :start AND :end
    UNION ALL
    SELECT source_account_ref, store_id, item_id, msku, 'system' AS source,
           legacy_id AS row_id, event_date AS day
    FROM ops_system_operation_events WHERE event_date BETWEEN :start AND :end
""")


def load_preview(conn: Connection, start: date, end: date) -> Preview:
    """Caller supplies an authorized read connection and inclusive source dates.

    Missing tables and query errors must propagate, never masquerade as zero coverage.
    """
    if start > end:
        raise ValueError("start must not exceed end")
    listings = conn.execute(_LISTINGS)
    logs = conn.execute(_LOGS, {"start": start, "end": end})
    return candidate_preview(
        (
            Listing(
                (r.source_account_ref, r.store_id, r.item_id),
                r.msku,
                r.product_grade,
                r.wfs_available_quantity,
                r.lifecycle_status,
                r.archived,
            )
            for r in listings
        ),
        (
            Log((r.source_account_ref, r.store_id, r.item_id), r.msku, r.source, r.row_id, r.day)
            for r in logs
        ),
    )


# A zero-row result needs an explicit witness too. Never prefilter by the business
# day, import timestamp or draft creation: a later first fill can cross the window.
_FILL_LISTINGS = text(f"""
    SELECT count(l.present) OVER () AS total_rows, l.*
    FROM (SELECT 1) AS witness
    LEFT JOIN (SELECT true AS present, item.* FROM ({_LISTINGS}) AS item) AS l ON true
""")
# Same whitespace as Python str.strip(), including full-width spaces. Do not
# transfer the body of every historical log across the connection.
_WHITESPACE = (
    " \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)
_FILLS = text("""
    SELECT count(m.id) OVER () AS total_rows, m.id, m.source_kind,
           m.source_account_ref, m.store_id, m.item_id,
           btrim(m.log_content, :whitespace) <> '' AS has_content,
           m.revision, m.created_at, m.updated_at
    FROM (SELECT 1) AS witness
    LEFT JOIN ops_manual_operation_logs AS m ON true
""")


def load_fill_decision(
    conn: Connection, notify_at: datetime, *, sources_complete: bool = False
) -> FillDecision:
    """Require caller evidence of full scope and history through the cutoff.

    The caller owns the consistent read transaction. Row counts only detect
    truncated results, not missing upstream imports or a restricted connection.
    """
    listings: list[Listing] = []
    fills: list[Fill] = []
    issue = None
    try:
        listing_total = None
        for r in conn.execute(_FILL_LISTINGS):
            if listing_total is None:
                listing_total = r.total_rows
            if listing_total != r.total_rows:
                issue = "incomplete_listings"
            if r.total_rows == 0 and r.present is None:
                continue
            listings.append(
                Listing(
                    (r.source_account_ref, r.store_id, r.item_id),
                    r.msku,
                    r.product_grade,
                    r.wfs_available_quantity,
                    r.lifecycle_status,
                    r.archived,
                )
            )
        if len(listings) != listing_total:
            issue = "incomplete_listings"
        expected = None
        for r in conn.execute(_FILLS, {"whitespace": _WHITESPACE}):
            if expected is None:
                expected = r.total_rows
            if expected != r.total_rows:
                issue = "incomplete_logs"
            if r.id is None and r.total_rows == 0:
                continue
            if r.id is None or not isinstance(r.has_content, bool):
                issue = "incomplete_logs"
                continue
            # Native insert saves revision 1 atomically with content. Subsequent
            # revisions lose the first nonblank time; legacy creation is import.
            first = None
            if (
                r.source_kind == "manual"
                and r.has_content
                and r.revision == 1
                and r.created_at == r.updated_at
            ):
                first = r.created_at
            fills.append(
                Fill(
                    (r.source_account_ref, r.store_id, r.item_id),
                    r.source_kind,
                    r.id,
                    r.has_content,
                    first,
                    revision=r.revision,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
            )
        if expected != len(fills) or len({fill.row_id for fill in fills}) != len(fills):
            issue = "incomplete_logs"
    except (SQLAlchemyError, RuntimeError, AttributeError, TypeError, ValueError):
        # Discard partially fetched logs: later rows might contradict them.
        issue = "query_failed"
        fills.clear()
    return decide_fills(listings, fills, notify_at, complete=sources_complete, query_issue=issue)
