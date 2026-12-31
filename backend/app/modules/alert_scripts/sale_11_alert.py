"""SALE-11 production rule: five actual log dates, not calendar days or edit times."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import Date, bindparam, text
from sqlalchemy.orm import Session

from . import service
from .sale_11 import Listing, candidate_preview
from .sale_11_repository import _LISTINGS, _WHITESPACE

# The operations page can generate empty calendar placeholders. Only persisted
# manual (including legacy) or system rows establish a day. System descriptions
# are separate from the operator's note. Collapse by listing key *before* ranking.
_SCAN = text(f"""
    WITH listings AS ({_LISTINGS}),
    in_stock AS (
        SELECT DISTINCT source_account_ref, store_id, item_id FROM listings
        WHERE product_grade='D' AND wfs_available_quantity > 0 AND NOT archived
    ), rows_by_source AS (
        SELECT source_account_ref, store_id, item_id, log_date AS day,
               CASE WHEN btrim(log_content, :whitespace) <> '' THEN 1 ELSE 0 END AS filled
        FROM ops_manual_operation_logs JOIN in_stock USING (source_account_ref, store_id, item_id)
        WHERE log_date <= :through_day
        UNION ALL
        SELECT source_account_ref, store_id, item_id, event_date, 0
        FROM ops_system_operation_events JOIN in_stock USING (source_account_ref, store_id, item_id)
        WHERE event_date <= :through_day
    ), ranked AS (
        SELECT source_account_ref, store_id, item_id, day, max(filled) AS filled,
               row_number() OVER (
                   PARTITION BY source_account_ref, store_id, item_id ORDER BY day DESC
               ) AS position_in_log
        FROM rows_by_source GROUP BY source_account_ref, store_id, item_id, day
    ), recent AS (
        SELECT source_account_ref, store_id, item_id, count(*) AS days,
               max(filled) AS has_content, min(day) AS first_day, max(day) AS last_day
        FROM ranked WHERE position_in_log <= 5 GROUP BY source_account_ref, store_id, item_id
    )
    SELECT l.*, r.days, r.has_content, r.first_day, r.last_day
    FROM listings l LEFT JOIN recent r USING (source_account_ref, store_id, item_id)
    ORDER BY l.source_account_ref, l.store_id, l.item_id, l.msku, l.local_sku
""").bindparams(bindparam("through_day", type_=Date))


def evaluate_sale_11(
    session: Session, now: datetime, *, marked: frozenset[str] = frozenset()
) -> service.Evaluation:
    if now.utcoffset() is None:
        raise ValueError("SALE-11 requires an aware timestamp")
    through = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
    rows = session.execute(_SCAN, {"through_day": through, "whitespace": _WHITESPACE}).mappings()
    listings = []
    details = {}
    for row in rows:
        key = (row["source_account_ref"], row["store_id"], row["item_id"])
        if not all(part and part.strip() for part in key):
            continue
        stock = row["wfs_available_quantity"]
        listings.append(
            Listing(
                key,
                row["msku"],
                row["product_grade"],
                service._dec(stock) if stock is not None else None,
                row["lifecycle_status"],
                row["archived"],
            )
        )
        details.setdefault(key, row)
    if not details:
        return service.Evaluation("SALE-11", through, skipped="NO_LISTING_DATA")

    candidates = candidate_preview(listings, ()).matches
    resolved = []
    send = []
    stats = {"candidates": len(candidates), "insufficient_days": 0, "already_marked": 0}
    for key, row in details.items():
        marker = "|".join(key)
        if key not in candidates or row["has_content"]:
            # Disappearance or incomplete source data alone cannot prove recovery.
            if marker in marked and (
                row["has_content"]
                or row["archived"]
                or (row["product_grade"] and row["wfs_available_quantity"] is not None)
            ):
                resolved.append(marker)
        elif (row["days"] or 0) < 5:
            stats["insufficient_days"] += 1
        elif marker in marked:
            stats["already_marked"] += 1
        else:
            send.append(dict(row, object_key=marker, mark_key=marker))
    result = service.Evaluation("SALE-11", through, stats=stats, resolved_keys=tuple(resolved))
    stats.update(rows=len(send), resolved=len(resolved))
    if send:
        result.messages, stats["owner_unmatched"] = service._group_messages(
            "SALE-11",
            send,
            service._owner_index(session),
            service._owner_open_ids(session),
            "以下 D 级商品最近 5 个有记录的日志日均未填写运营日志，请跟进并记录处理情况。",
            lambda r: (
                f"- {r['store_name'] or r['store_id']} / SKU {r['local_sku'] or '—'} / "
                f"MSKU {r['msku'] or '—'} / {r['local_name'] or r['item_id']} / "
                f"WFS 可售 {r['wfs_available_quantity']} / {r['first_day']} 至 {r['last_day']}"
            ),
        )
    return result
