"""Read-only ADS-04 campaign naming checks. A missing observation is not a fix."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from html import escape

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import service

_SEM = text("""
    SELECT p.source_account_ref, p.store_id, p.campaign_id, p.item_id,
           p.campaign_name, p.report_date, p.sku AS report_sku,
           coalesce(max(l.store_name), p.store_code) AS store_name,
           CASE WHEN count(DISTINCT nullif(btrim(l.local_sku), '')) = 1
                THEN max(nullif(btrim(l.local_sku), '')) END AS local_sku,
           max(l.msku) AS msku
      FROM ods_walmart_sem_performance_daily p
      LEFT JOIN mart_listing_management_current l
        ON l.source_account_ref=p.source_account_ref AND l.store_id=p.store_id
       AND l.item_id=p.item_id
     WHERE p.missing_since IS NULL AND p.report_date=(
        SELECT max(report_date) FROM ods_walmart_sem_performance_daily
         WHERE missing_since IS NULL AND report_date<=:today
     )
     GROUP BY p.source_account_ref, p.store_id, p.campaign_id, p.item_id,
              p.campaign_name, p.report_date, p.sku, p.store_code
     ORDER BY p.source_account_ref, p.store_id, p.campaign_id, p.item_id
""")

# ad_campaign_data.SEED_SQL persists the latest published links. Require every
# link to resolve to the same local SKU. Never infer a product from its ad name.
_SP = text("""
    WITH links AS (
        SELECT c.source_account_ref, c.advertiser_id, c.campaign_id, c.campaign_name,
               c.config_source, nullif(btrim(c.store_id), '') AS campaign_store,
               nullif(btrim(link->>'store'), '') AS link_store,
               nullif(btrim(link->>'item'), '') AS item_id
          FROM biz_ads_campaign_config c
          LEFT JOIN LATERAL jsonb_array_elements(
              CASE WHEN jsonb_typeof(c.settings->'item_links')='array'
                   THEN c.settings->'item_links' ELSE '[]'::jsonb END
          ) link ON true
         WHERE c.ad_type='SP' AND c.archived_at IS NULL AND c.missing_since IS NULL
    )
    SELECT a.source_account_ref, a.advertiser_id, a.campaign_id, a.campaign_name,
           a.config_source, a.campaign_store AS store_id,
           CASE WHEN count(DISTINCT l.store_id)=1 THEN max(l.store_name) END AS store_name,
           CASE WHEN count(DISTINCT nullif(btrim(l.local_sku), ''))=1
                     AND bool_and(nullif(btrim(l.local_sku), '') IS NOT NULL)
                     AND count(DISTINCT a.link_store)<=1
                THEN max(btrim(l.local_sku)) END AS local_sku
      FROM links a
      LEFT JOIN mart_listing_management_current l
        ON l.source_account_ref=a.source_account_ref AND l.item_id=a.item_id
       AND (a.campaign_store IS NULL OR l.store_id=a.campaign_store)
       AND (a.link_store IS NULL OR l.store_id=a.link_store)
     GROUP BY a.source_account_ref, a.advertiser_id, a.campaign_id, a.campaign_name,
              a.config_source, a.campaign_store
     ORDER BY a.source_account_ref, a.advertiser_id, a.campaign_id
""")


def _sem_valid(row) -> bool | None:
    """Check the reported item and month/day, accepting old variant suffixes."""
    parts = (row["campaign_name"] or "").rsplit("-", 2)
    if len(parts) != 3:
        return False
    prefix, item, stamp = parts
    if item != row["item_id"] or not re.fullmatch(r"[0-9]{3,4}", stamp):
        return False
    try:
        date(2000, int(stamp[:-2]), int(stamp[-2:]))
    except ValueError:
        return False
    if not prefix or re.search(r"\s", prefix):
        return False
    codes = {str(row[k] or "").strip() for k in ("local_sku", "msku", "report_sku")} - {""}
    if not codes:
        return None
    if prefix in codes:
        return True
    # A previous variant may no longer equal today's MSKU. Match the base code
    # exactly; only the optional variant component can differ.
    bases = {row["local_sku"]} if row["local_sku"] else {c.split("-")[0] for c in codes}
    return any(
        prefix == base or bool(re.fullmatch(re.escape(base) + r"-[a-zA-Z0-9]+", prefix))
        for base in bases
    )


def _line(row) -> str:
    store = row["store_name"] or row["store_id"] or f"广告账户 {row['advertiser_id']}"
    name = row["campaign_name"] or "（空名称）"
    if row["channel"] == "SP":
        hint = f"名称需包含 SKU {row['local_sku']}"
    else:
        code = row["local_sku"] or row["report_sku"] or row["msku"] or "SKU或MSKU"
        hint = f"请按 {code}-{row['item_id']}-月日 命名，日期为 3 或 4 位数字"
    return escape(f"- [{row['channel']}] {store} / {name}（活动 {row['campaign_id']}）｜{hint}")


def evaluate_ads_04(
    session: Session, now: datetime, *, marked: frozenset[str] = frozenset()
) -> service.Evaluation:
    today = now.astimezone(service.SHANGHAI).date()
    stats = dict(sem_rows=0, sp_rows=0, unresolved=0, violations=0, suppressed=0, missing_owners=0)
    pending = []
    resolved = []
    for channel, table, query in (
        ("SEM", "ods_walmart_sem_performance_daily", _SEM),
        ("SP", "biz_ads_campaign_config", _SP),
    ):
        if not session.scalar(text("SELECT to_regclass(:table) IS NOT NULL"), {"table": table}):
            stats[f"{channel.lower()}_source_missing"] = 1
            continue
        for record in session.execute(query, {"today": today}).mappings():
            row = dict(record)
            stats[f"{channel.lower()}_rows"] += 1
            if channel == "SEM":
                valid = _sem_valid(row)
                identity = (row["store_id"], row["campaign_id"], row["item_id"])
            else:
                # The SP catalog's unique key is account/advertiser/type/campaign.
                # store_id may be filled in later without creating a new campaign.
                identity = (row["advertiser_id"], row["campaign_id"])
                valid = None
                if row["local_sku"] and not (
                    row["config_source"] == "item_daily"
                    and row["campaign_name"] == row["campaign_id"]
                ):
                    valid = row["local_sku"] in (row["campaign_name"] or "")
            if valid is None or not all(identity):
                stats["unresolved"] += 1
                continue
            key = json.dumps([channel, row["source_account_ref"], *identity], separators=(",", ":"))
            if valid:
                if key in marked:
                    resolved.append(key)
                continue
            stats["violations"] += 1
            if key in marked:
                stats["suppressed"] += 1
                continue
            pending.append(dict(row, channel=channel, object_key=key, mark_key=key))
    result = service.Evaluation("ADS-04", today, stats=stats, resolved_keys=tuple(resolved))
    if not (stats["sem_rows"] or stats["sp_rows"]):
        result.skipped = "NO_CAMPAIGN_DATA"
    if pending:
        result.messages, stats["missing_owners"] = service._group_messages(
            "ADS-04",
            pending,
            service._owner_index(session),
            service._owner_open_ids(session),
            "【ADS-04 广告活动命名不合规】请修改以下活动名称",
            _line,
        )
    return result
