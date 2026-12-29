"""Configured recipients for non-owner alert-script audiences.

The user table assigns these rules to configured groups / people rather than
to the row owner:
- PROD-09 -> 两个管理群 (group chat ids)
- ARR-05  -> 升级接收人（配置，默认黄少如）

Set SZZSBJ_ALERT_SCRIPTS_TARGETS_JSON to a JSON object:
    {"PROD-09": ["oc_xxx", "oc_yyy"], "ARR-05": ["ou_xxx"]}
"""

from __future__ import annotations

import json
import os
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

ENV_KEY = "SZZSBJ_ALERT_SCRIPTS_TARGETS_JSON"
DEFAULT_ARR05_NAME = "黄少如"


def configured_targets(rule_code: str) -> list[str]:
    raw = os.environ.get(ENV_KEY, "").strip()
    if not raw:
        return []
    try:
        values: Any = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(values, dict):
        return []
    targets = values.get(rule_code)
    if not isinstance(targets, list):
        return []
    return [
        item
        for item in targets
        if isinstance(item, str) and (item.startswith("oc_") or item.startswith("ou_"))
    ]


def default_arr05_targets(session: Session) -> list[str]:
    """Resolve the configured default 升级接收人 黄少如 from active app users."""
    rows = session.scalars(
        text(
            """
            SELECT feishu_open_id
            FROM app_users
            WHERE is_active::int = 1
              AND feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
              AND (
                btrim(coalesce(display_name,'')) = :name
                OR btrim(coalesce(username,'')) = :name
                OR btrim(coalesce(feishu_name,'')) = :name
              )
            ORDER BY id
            """
        ),
        {"name": DEFAULT_ARR05_NAME},
    ).all()
    return list(dict.fromkeys(str(row) for row in rows if row))


def targets_for_rule(session: Session, rule_code: str) -> list[str]:
    targets = configured_targets(rule_code)
    if not targets and rule_code == "ARR-05":
        targets = default_arr05_targets(session)
    return targets


def extra_targets_for_rule(rule_code: str) -> list[str]:
    """Extra configured groups/people for SALE-01/02/03 (W-05).

    They read the same ``SZZSBJ_ALERT_SCRIPTS_TARGETS_JSON`` mapping under the
    combined rule key. Empty list = feature unconfigured, no error.
    """
    if rule_code != "SALE-01/02/03":
        return []
    return configured_targets(rule_code)
