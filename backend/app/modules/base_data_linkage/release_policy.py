"""Process-start release switches. Nothing here starts a sync or changes PostgreSQL."""

import os


def _switch(name: str) -> bool:
    value = os.getenv("SZZSBJ_" + name, "0").strip()
    if value not in ("0", "1"):
        raise ValueError("Expected 0 or 1 for SZZSBJ_" + name)
    return value == "1"


ACTUAL_WFS_SALES_DATE_RELEASED = _switch("ACTUAL_WFS_SALES_DATE_RELEASED")
OPERATING_LINKAGE_RELEASED = _switch("OPERATING_LINKAGE_RELEASED")
WFS_PERIOD_RELEASED = _switch("WFS_PERIOD_RELEASED")

if ACTUAL_WFS_SALES_DATE_RELEASED and WFS_PERIOD_RELEASED:
    raise ValueError("Choose one WFS cost source before starting the process")


def allow_wfs_period_write() -> bool:
    return WFS_PERIOD_RELEASED


def use_order_prices() -> bool:
    return allow_wfs_period_write() or ACTUAL_WFS_SALES_DATE_RELEASED


def allow_operating() -> bool:
    return OPERATING_LINKAGE_RELEASED or local_linkage_enabled()


def local_linkage_enabled() -> bool:
    """Explicit dev-only switch. Do not consult or change the settlement-amount gate."""
    if os.environ.get("SZZSBJ_LOCAL_LINKAGE") != "1":
        return False
    from app.core.config import AppEnvironment, get_database_url, get_settings

    settings = get_settings()
    url = get_database_url(settings)
    return (
        settings.app_env in {AppEnvironment.LOCAL, AppEnvironment.DEV, AppEnvironment.TEST}
        and url.host in {"127.0.0.1", "localhost", "::1"}
        and not url.query
    )
