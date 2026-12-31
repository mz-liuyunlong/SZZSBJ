"""Interactive Feishu alert cards shared by every scheduled alert script."""

from __future__ import annotations

import os
import re
from typing import Any

RULE_COLORS: dict[str, str] = {
    # 操作优先：需要人处理 / 审批 / 跟进的告警为红色。
    "SALE-01/02/03": "red",
    "SALE-04": "red",
    "SALE-11": "red",
    "PROD-09": "red",
    "WFSFEE-01": "red",
    "ARR-05": "red",
    "ADS-04": "red",
    # 库存类提醒。
    "ARR-03": "orange",
    "ARR-04": "orange",
    # 普通通知 / 报表播报。
    "REPORT-01": "green",
    "REPORT-02": "green",
    "REPORT-03": "green",
    "REPORT-04": "green",
    "REPORT-05": "green",
}

RULE_TITLES: dict[str, str] = {
    "SALE-01/02/03": "不出单产品通报",
    "SALE-04": "低毛利产品提醒",
    "SALE-11": "重点产品连续无动作提醒",
    "PROD-09": "下架待归档清理提醒",
    "WFSFEE-01": "WFS 费用异常提醒",
    "ARR-03": "WFS 库存到货提醒",
    "ARR-04": "广告缺失提醒",
    "ARR-05": "广告缺失升级提醒",
    "ADS-04": "广告活动命名不合规提醒",
    "REPORT-01": "经营周报播报",
    "REPORT-02": "经营月报播报",
    "REPORT-03": "业绩日报播报",
    "REPORT-04": "业绩周报播报",
    "REPORT-05": "业绩月报播报",
}

DEFAULT_ACTION_LABELS = {
    "WFSFEE-01": "查看总表",
    "ARR-05": "填写原因",
}

_AT_TEXT = re.compile(r'<at user_id="([^"]+)">.*?</at>')
_CHAT_ID = re.compile(r"oc_[0-9a-zA-Z_-]{8,128}")


def web_base_url() -> str:
    """Public system origin used by card URL buttons (empty disables links)."""
    return os.getenv("SZZSBJ_ALERT_SCRIPTS_WEB_BASE_URL", "").strip().rstrip("/")


def private_redirect_chat_id() -> str | None:
    """Test/staging-only group that receives all private (``ou_``) alert deliveries.

    Production is deliberately fail-safe: even if the variable is left behind in
    a production environment file it is ignored, so private alerts stay private.
    """
    if os.getenv("APP_ENV", "").strip().lower() == "production":
        return None
    value = os.getenv("SZZSBJ_ALERT_SCRIPTS_PRIVATE_REDIRECT_CHAT_ID", "").strip()
    return value if _CHAT_ID.fullmatch(value) else None


def delivery_target(logical_target: str) -> str:
    """Keep logical owner targets for dedupe/receipts, redirect only at delivery."""
    if logical_target.startswith("ou_"):
        return private_redirect_chat_id() or logical_target
    return logical_target


def normalize_mentions(body: str) -> str:
    """Convert text-message ``<at user_id=...>name</at>`` into card lark_md mentions."""
    return _AT_TEXT.sub(lambda match: f"<at id={match.group(1)}></at>", body)


def alert_card(
    rule_code: str,
    body: str,
    *,
    action_path: str | None = None,
    action_label: str | None = None,
    title_suffix: str | None = None,
) -> dict[str, Any]:
    """Build a display card with rule color and optional system link button."""
    color = RULE_COLORS.get(rule_code, "blue")
    title = RULE_TITLES.get(rule_code, "告警提醒")
    if rule_code not in RULE_TITLES and rule_code not in ("SALE-01", "SALE-02", "SALE-03"):
        title = f"{title} · {rule_code}"
    elif rule_code not in RULE_TITLES:
        title = f"{title} · {rule_code}"
    if title_suffix:
        title = f"{title} · {title_suffix}"

    card: dict[str, Any] = {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": color,
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": normalize_mentions(body)},
            }
        ],
    }
    base = web_base_url()
    label = action_label or DEFAULT_ACTION_LABELS.get(rule_code)
    if base and action_path and label:
        # The web app uses HashRouter (https://host/#/path?query).  The card
        # stores the logical SPA path (e.g. /warehouse/...) and this builder
        # adds the hash fragment so the browser opens the intended page.
        if action_path.startswith("/#"):
            suffix = action_path
        elif action_path.startswith("#"):
            suffix = f"/{action_path}"
        elif action_path.startswith("/"):
            suffix = f"/#{action_path}"
        else:
            suffix = f"/#/{action_path}"
        url = f"{base}{suffix}"
        card["elements"].append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": label},
                        "type": "primary",
                        "url": url,
                    }
                ],
            }
        )
    return card


def decision_card(
    *,
    color: str,
    title: str,
    body: str,
) -> dict[str, Any]:
    """Small helper for approval decision notifications."""
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": color, "title": {"tag": "plain_text", "content": title}},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": normalize_mentions(body)}}
        ],
    }
