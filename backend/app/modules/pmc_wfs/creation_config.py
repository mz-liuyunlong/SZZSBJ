"""创建模式独立于只读回查与取唛。十次空结果转人工保箱。"""

import os
from typing import Final, Literal

Mode = Literal["off", "single", "batch"]
MODE_ENV: Final = "WFS_CREATION_MODE"
MODES: Final = ("off", "single", "batch")
CREATION_MODES: Final = frozenset({"single", "batch"})

POLL_INTERVAL_SECONDS: Final = 180
POLL_MAX_ATTEMPTS: Final = 10


def creation_mode() -> Mode:
    value = os.getenv(MODE_ENV, "off").strip().lower()
    return value if value in MODES else "off"  # type: ignore[return-value]


MODE_REASONS: Final[dict[str, str]] = {
    "off": "WFS 建单通道未启用，当前无法提交货件。更改角色权限不会开启通道。",
    "single": "当前为单个测试模式：每次只能创建 1 个计划货件",
    "batch": "",
}


def write_enabled(action: str) -> bool:
    # Deployment attestation after old consumers and their outbound grants are fenced.
    if os.getenv("WFS_V3_EXCLUSIVE") != "1":
        return False
    return action == "create" or (action == "labels" and os.getenv("WFS_V3_LABELS") == "1")
