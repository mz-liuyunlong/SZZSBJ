"""Freeze the Walmart settlement business-date interval before dispatch."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.config import Settings


def wfs_settlement_rolling_window(
    now: datetime, settings: Settings
) -> tuple[datetime, datetime]:
    business_date = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
    end = business_date - timedelta(days=settings.wfs_detect_settlement_lag_days)
    start = end - timedelta(days=settings.wfs_detect_lookback_days - 1)
    return datetime.combine(start, datetime.min.time(), UTC), datetime.combine(
        end, datetime.min.time(), UTC
    )
