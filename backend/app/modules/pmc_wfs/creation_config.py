"""原号回查间隔和空结果上限。达到上限转人工，保留占箱。"""

from typing import Final

from app.core.config import AppEnvironment, get_settings


def verification_only() -> bool:
    """Keep production read-only for Walmart creation during acceptance."""
    return get_settings().app_env == AppEnvironment.PRODUCTION


POLL_INTERVAL_SECONDS: Final = 180
POLL_MAX_ATTEMPTS: Final = 10
