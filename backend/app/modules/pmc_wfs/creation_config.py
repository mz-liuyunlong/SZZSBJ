"""WFS 建货件上线开关（Rocky 2026-11-04 / 2026-12-08）。

``WFS_CREATION_MODE`` 是服务器环境变量，只有刘云龙能改；请求里的任何数据都改不了它。

* ``off``    （默认）什么都不发给 Walmart，「创建 WFS 货件」置灰并写明原因，箱子不占用。
* ``single`` 打开建货件，但每次确认只能建 1 个计划货件（上线后的单店真实测试用）。
* ``batch``  正常建货件，不限票数。

没有「探测」档（Rocky 2026-12-08：探测不带）。回查频率由 Rocky 定死：每 3 分钟一次，最多 10 次，
仍查不到判失败。
"""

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
    "off": "建 WFS 货件的功能还没打开（管理员在服务器上开启后可用），现在只能查看待创建的打包单",
    "single": "当前为单个测试模式：每次只能创建 1 个计划货件",
    "batch": "",
}
