"""WFS Listing lifecycle auto-evaluation, opt-in publication and immutable audit.

This is independent from the Listing profitability grade publisher.  It uses
Los Angeles daily WFS facts, sales facts and successful Walmart observations.
Missing evidence is unknown, never a zero-sales/healthy-monitor assumption.
Manual lifecycle, clearance and archive states have higher authority.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.data_pages.models import (
    ListingManagementCurrentMart,
)
from app.modules.listing_rule_config.lifecycle_history import (
    REPAIR_RESUME_PREFIX,
)
from app.modules.listing_rule_config.schemas import ListingGradeRuleConfig
from app.modules.walmart_monitor.models import (
    RawWalmartMonitorEvent,
    StandardizedWalmartMonitorListingObservation,
)

LA = ZoneInfo("America/Los_Angeles")
PROTECTED = frozenset({"测品期", "打品期", "清货期", "已归档"})
AUTO_STAGES = frozenset({"启动期", "上升期", "稳定期", "下滑期", "断货期", "修复期"})
REQUIRED_TABLES = (
    "listing_wfs_first_stock_la_locked",
    "biz_listing_lifecycle_manual_states",
    "biz_listing_lifecycle_auto_history",
    "biz_listing_lifecycle_auto_runs",
)


def _safe_monitor_observation(
    row: StandardizedWalmartMonitorListingObservation,
    *,
    has_strikethrough: bool | None = None,
) -> tuple[bool | None, bool | None]:
    """NORMAL means a visible purchase button, not proof of OUR Buy Box."""
    price_abnormal = None
    if has_strikethrough is False:
        # The successful RAW explicitly says there is no strikethrough price.
        # Do not fall back to old ERP pricing evidence.
        price_abnormal = True
    elif row.strike_price_amount is not None and row.sale_price_amount is not None:
        price_abnormal = row.strike_price_amount <= row.sale_price_amount
    status = (row.buybox_status or "").strip().upper()
    if status in {"LOST", "NOT_OWNED", "NOT_FOUND", "SECONDARY", "OTHER", "未拥有", "未拥有购物车"}:
        buybox_abnormal = True
    elif status in {"PRIMARY", "OWNED", "WON", "WINNING", "拥有"}:
        buybox_abnormal = False
    else:
        # NORMAL means a functioning purchase box, not seller ownership proof.
        # NOT_FOUND is a verified purchase-box absence (abnormal, not proof of loss).
        buybox_abnormal = None
    return price_abnormal, buybox_abnormal


def load_monitor_observations(session: Session, listing, *, start: date, cutoff: date):
    """Read only successful, item-matched Walmart observations by LA date."""
    monitor_start = datetime.combine(start, time.min, LA).astimezone(UTC)
    monitor_end = datetime.combine(cutoff + timedelta(days=1), time.min, LA).astimezone(UTC)
    from app.modules.listing_rule_config.batch_read_evidence import read_monitor_rows

    rows = read_monitor_rows(
        session,
        listing,
        start=monitor_start,
        cutoff=monitor_end,
        observation=StandardizedWalmartMonitorListingObservation,
        raw=RawWalmartMonitorEvent,
    )
    monitor_by_day = {row.captured_at.astimezone(LA).date(): row for row, _, _ in rows}
    parsed_by_id = {
        row.raw_event_id: {"diagnostic": {"matchedSignal": signal}, "hasStrikethrough": strike}
        for row, signal, strike in rows
    }

    result = {}
    for d, monitor in monitor_by_day.items():
        has_strike = None
        if monitor is not None:
            parsed = parsed_by_id.get(monitor.raw_event_id, {})
            diagnostic = parsed.get("diagnostic") or {}
            signal = diagnostic.get("matchedSignal") if isinstance(diagnostic, dict) else None
            if signal is not None and signal != "ITEM_" + listing.item_id:
                # One provider response cannot prove a different Item ID.
                monitor = None
            elif isinstance(parsed.get("hasStrikethrough"), bool):
                has_strike = parsed["hasStrikethrough"]
        price_bad, buybox_bad = (
            _safe_monitor_observation(monitor, has_strikethrough=has_strike)
            if monitor is not None
            else (None, None)
        )
        result[d] = (price_bad, buybox_bad)
    return result


def verify_schema(session: Session) -> None:
    """Publication fails closed unless ALL previously approved migrations exist."""
    missing = [
        name
        for name in REQUIRED_TABLES
        if session.scalar(text("SELECT to_regclass(:name)"), {"name": "public." + name}) is None
    ]
    if missing:
        raise RuntimeError("LIFECYCLE_SCHEMA_NOT_READY:" + ",".join(missing))


def _first_wfs_date(
    session: Session,
    listing: ListingManagementCurrentMart,
) -> tuple[date | None, str | None]:
    """Return first OBSERVED date and provenance; never imply historical launch."""
    from app.modules.listing_rule_config.batch_read_evidence import read_meta

    cached = read_meta(session, listing)
    if cached is not None:
        return cached[0]
    row = (
        session.execute(
            text("""
        SELECT first_wfs_available_date_la, date_source
        FROM public.listing_wfs_first_stock_la_locked
        WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
    """),
            {
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
            },
        )
        .mappings()
        .first()
    )
    if row is None:
        return None, None
    return row["first_wfs_available_date_la"], row["date_source"]


def _manual_override_exists(session: Session, listing: ListingManagementCurrentMart) -> bool:
    from app.modules.listing_rule_config.batch_read_evidence import read_meta

    cached = read_meta(session, listing)
    if cached is not None:
        return cached[1]
    return bool(
        session.scalar(
            text("""
        SELECT EXISTS (
          SELECT 1 FROM public.biz_listing_lifecycle_manual_states
          WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
        )
    """),
            {
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
            },
        )
    )


def _history_event(
    session: Session,
    listing: ListingManagementCurrentMart,
    *,
    stage: str,
    cutoff: date,
    before=None,
):
    return (
        session.execute(
            text("""
        SELECT id, previous_stage, reason, cutoff_date_la, created_at
        FROM public.biz_listing_lifecycle_auto_history
        WHERE source_account_ref=:account AND store_id=:store AND item_id=:item
          AND new_stage=:stage AND cutoff_date_la<=:cutoff
          AND (CAST(:before_at AS timestamptz) IS NULL OR cutoff_date_la<:cutoff
               OR (created_at,id)<(CAST(:before_at AS timestamptz),CAST(:before_id AS uuid)))
        ORDER BY cutoff_date_la DESC, created_at DESC, id DESC
        LIMIT 1
    """),
            {
                "account": listing.source_account_ref,
                "store": listing.store_id,
                "item": listing.item_id,
                "stage": stage,
                "cutoff": cutoff,
                "before_at": before[0] if before is not None else None,
                "before_id": before[1] if before is not None else None,
            },
        )
        .mappings()
        .first()
    )


def _stockout_history(
    session: Session,
    listing: ListingManagementCurrentMart,
    *,
    cutoff: date,
    stage: str | None = None,
) -> tuple[str | None, tuple[str, ...], date | None]:
    target = stage or listing.lifecycle_status
    row = _history_event(session, listing, stage=target, cutoff=cutoff)
    if row is None:
        return None, (), None
    previous = row["previous_stage"]
    reason = str(row["reason"] or "")
    reasons = _repair_reasons_from_history(reason)
    # A short stockout can interrupt a repair without ending that repair.
    # Replay the continuation links to preserve its original cumulative start.
    while target == "修复期" and reason.startswith(
        (REPAIR_RESUME_PREFIX, "V3:SHORT_STOCKOUT_RECOVERY")
    ):
        row = _history_event(
            session,
            listing,
            stage=target,
            cutoff=row["cutoff_date_la"],
            before=(row["created_at"], row["id"]),
        )
        if row is None:
            return previous, (), None
        reason = str(row["reason"] or "")
        reasons = tuple(dict.fromkeys((*reasons, *_repair_reasons_from_history(reason))))
    entered = row["cutoff_date_la"]
    if target == "修复期":
        from app.modules.listing_rule_config.historical_recovery import recovery_date_from_reason

        entered = recovery_date_from_reason(reason, entered)
    return previous, reasons, entered


def _repair_reasons_from_history(reason: str) -> tuple[str, ...]:
    # The history is immutable. Retain each evidenced cause in a combined event.
    return tuple(
        key
        for key, label in (
            ("stockout", "断货"),
            ("strike_price_abnormal", "划线价"),
            ("buybox_abnormal", "购物车"),
        )
        if label in reason or (key == "stockout" and "LONG_STOCKOUT_RECOVERY" in reason)
    )


def lifecycle_history_start(
    cutoff: date,
    config: ListingGradeRuleConfig,
    *,
    repair_entered_at: date | None = None,
    stockout_entered_at: date | None = None,
) -> date:
    """Keep the trend window fixed, but read enough days to prove repair/stockout."""
    rule = config.inventory_repair
    lookback = max(
        30,
        rule.stockout_consecutive_days,
        rule.long_stockout_days + 2,
        rule.strike_price_abnormal_days + 1,
        rule.buybox_abnormal_days + 1,
        rule.abnormal_recovery_days,
    )
    start = cutoff - timedelta(days=lookback - 1)
    if repair_entered_at is not None:
        # Include a streak that started before entry but crossed its threshold
        # during repair, and preserve all cumulative valid stock days.
        monitor_lookback = max(rule.strike_price_abnormal_days, rule.buybox_abnormal_days)
        start = min(start, repair_entered_at - timedelta(days=monitor_lookback))
    if stockout_entered_at is not None:
        # Need the recorded low run, not merely yesterday's inventory.
        start = min(start, stockout_entered_at - timedelta(days=rule.long_stockout_days + 1))
    return start


# LIFECYCLE_ITEM_DAILY_SALES_MULTI_MSKU_V1
def _daily_item_sales(samples: list[tuple[str | None, Decimal]]) -> Decimal | None:
    """Sum distinct MSKU sales contributing to the same scoped Item/day.

    The caller filters by source account, store, Item ID and LA date first.
    A missing row means unknown, not zero. Repeated or null MSKU identity
    among multiple rows is ambiguous, so do not infer a sales total.
    """
    if not samples:
        return None
    if any(qty is None or qty < 0 for _, qty in samples):
        return None
    if len(samples) == 1:
        return samples[0][1]
    msuks = [msku.strip() if isinstance(msku, str) else "" for msku, _ in samples]
    if not all(msuks) or len(msuks) != len(set(msuks)):
        return None
    return sum((qty for _, qty in samples), Decimal("0"))
