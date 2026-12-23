"""Bind the transfer mode into the reviewed contract before signing."""

import os
from typing import Any

from app.integrations.walmart.file_stage import APPROVED_ENV, REDIS_ENV
from app.integrations.walmart.public_wire import INLINE_BODY_MAX, MAX_TRANSFER_BYTES

# Allow space for base64, the result envelope and transport metadata.
INLINE_FILE_MAX = 3 * 1024 * 1024


def transfer_limits(request_bytes: int, response_bytes: int) -> dict[str, Any]:
    # Never downgrade an explicitly configured or partially configured deployment.
    # The existing stage loader performs the URL, approval and role checks.
    stage = bool(os.getenv(REDIS_ENV)) or os.getenv(APPROVED_ENV, "") not in {"", "0"}
    return {
        "large_transfer": stage,
        "max_request_bytes": min(request_bytes, MAX_TRANSFER_BYTES if stage else INLINE_BODY_MAX),
        "max_response_bytes": min(response_bytes, MAX_TRANSFER_BYTES if stage else INLINE_FILE_MAX),
    }
