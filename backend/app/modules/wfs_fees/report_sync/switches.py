"""评价加速器这一类的单独开关。

导师回复 20：默认关；通道请求体约定放开、云函数切 stable 后按票打开。

报表两类的开关就是任务中心这条同步的「启用 / 定时」，不另设环境变量。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Final

ENV_REVIEW_ENABLED: Final = "SZZSBJ_WFS_REVIEW_ACCELERATOR_ENABLED"
ENV_REVIEW_STATUSES: Final = "SZZSBJ_WFS_REVIEW_ACCELERATOR_STATUSES"
DEFAULT_REVIEW_STATUSES: Final = ("ENROLLED",)
_STATUS: Final = re.compile(r"[A-Z_]{1,32}")


def review_accelerator_enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return env.get(ENV_REVIEW_ENABLED, "").strip() == "1"


def review_statuses(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """逗号分隔，如 ENROLLED,COMPLETE；不合规的值整体回到默认，不带进请求体。"""
    env = os.environ if env is None else env
    raw = [part.strip().upper() for part in env.get(ENV_REVIEW_STATUSES, "").split(",")]
    values = tuple(dict.fromkeys(part for part in raw if part))
    if not values or not all(_STATUS.fullmatch(part) for part in values):
        return DEFAULT_REVIEW_STATUSES
    return values
