"""Release barrier for the experimental sales-date actual WFS calculation.

Standard WFS fees remain in place until data-source approval, coverage
and surcharge reconciliation are complete. Settlement-date actual fees stay isolated. This is not a
runtime configuration switch. Changing the constant requires separate review.
"""

ACTUAL_WFS_SALES_DATE_RELEASED = False


# Separate release barrier: isolated PostgreSQL and historical coverage must pass.
# This is deliberately not an environment variable or operator UI switch.
OPERATING_LINKAGE_RELEASED = False
WFS_PERIOD_RELEASED = False


def allow_wfs_period_write() -> bool:
    return WFS_PERIOD_RELEASED and (OPERATING_LINKAGE_RELEASED or local_linkage_enabled())


def local_linkage_enabled() -> bool:
    """Explicit dev-only switch. Do not consult or change the settlement-amount gate."""
    import os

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
