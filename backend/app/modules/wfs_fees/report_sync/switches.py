"""评价加速器这一类的单独开关；结算报表回看天数。

导师回复 20、26：默认关；一家店只读试拉、核对返回结构后按票打开（不改通道约定）。

报表两类的开关就是任务中心这条同步的「启用 / 定时」，不另设环境变量。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Final

ENV_REVIEW_ENABLED: Final = "SZZSBJ_WFS_REVIEW_ACCELERATOR_ENABLED"
# 结算报表回看天数（审核 P2-1）：默认 45；报表太大时不改代码缩到 14～44，超出范围或不是整数用默认
ENV_SETTLEMENT_LOOKBACK: Final = "SZZSBJ_WFS_SETTLEMENT_LOOKBACK_DAYS"
LOOKBACK_RANGE: Final = (14, 45)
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


def settlement_lookback_days(env: Mapping[str, str] | None = None) -> int:
    from app.modules.wfs_fees.report_sync.planner import SETTLEMENT_LOOKBACK_DAYS

    env = os.environ if env is None else env
    raw = env.get(ENV_SETTLEMENT_LOOKBACK, "").strip()
    if not raw.isdigit():
        return SETTLEMENT_LOOKBACK_DAYS
    value = int(raw)
    low, high = LOOKBACK_RANGE
    return value if low <= value <= high else SETTLEMENT_LOOKBACK_DAYS
