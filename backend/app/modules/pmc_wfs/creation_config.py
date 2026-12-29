"""原号回查间隔和空结果上限。达到上限转人工，保留占箱。"""

from typing import Final

POLL_INTERVAL_SECONDS: Final = 180
POLL_MAX_ATTEMPTS: Final = 10
