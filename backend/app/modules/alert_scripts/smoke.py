"""Manual smoke sender for the scheduled alert scripts (single test channel).

Set SZZSBJ_ALERT_SCRIPTS_TEST_WEBHOOK_URL to a Feishu custom-bot webhook URL,
then run:  python -m app.modules.alert_scripts.smoke

The URL is read from the environment only and is never written to a file.
This only proves the output text / channel; per-rule recipients are configured
separately via SZZSBJ_ALERT_SCRIPTS_TARGETS_JSON (see recipients.py).
"""

from __future__ import annotations

import os

import httpx

ENV_KEY = "SZZSBJ_ALERT_SCRIPTS_TEST_WEBHOOK_URL"

SAMPLES: tuple[tuple[str, str], ...] = (
    (
        "SALE-01",
        "【测试 · SALE-01 7天不出单】示例店铺 / TEST-SKU-01 / 示例商品A（WFS 6，非WFS 0）"
        "：近7天订单量 0（WFS可售>0）",
    ),
    (
        "SALE-02",
        "【测试 · SALE-02 5天不出单】示例店铺 / TEST-SKU-02 / 示例商品B（WFS 3，非WFS 2）"
        "：近7天订单量 2，近5天订单量 0",
    ),
    (
        "SALE-03",
        "【测试 · SALE-03 3天不出单】示例店铺 / TEST-SKU-03 / 示例商品C（WFS 8，非WFS 0）"
        "：近7天、近5天订单量不为 0，近3天订单量 0",
    ),
    (
        "SALE-04",
        "【测试 · SALE-04 低毛利率】示例店铺 / TEST-SKU-04 / 示例商品D："
        "近7天综合平均毛利率 3.20%（<8%），销售额 USD 1,000",
    ),
    (
        "ARR-03",
        "【测试 · ARR-03 WFS上架可售】示例店铺 / TEST-SKU-05 / 示例商品E："
        "WFS可售库存 0 → 8（绝对值 >5）",
    ),
    (
        "ARR-04",
        "【测试 · ARR-04 可售后无广告每日提醒】示例店铺 / TEST-SKU-06 / 示例商品F："
        "可售日 2026-12-20，已 2 天无广告（广告花费 0、曝光 0）",
    ),
    (
        "ARR-05",
        "【测试 · ARR-05 上架满3日仍未创建广告升级】示例店铺 / TEST-SKU-07 / 示例商品G："
        "可售日 2026-12-20，已 3 天仍未创建广告",
    ),
    (
        "PROD-09",
        "【测试 · PROD-09 下架待归档清理提醒】示例店铺 / TEST-SKU-08 / 示例商品H："
        "UNPUBLISHED，WFS库存 0，在途 0，请处理归档",
    ),
)


def post_text(url: str, text: str) -> dict:
    """Post one Feishu custom-bot text message and return the parsed response."""
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
        response = client.post(url, json={"msg_type": "text", "content": {"text": text}})
    if response.status_code != 200:
        raise RuntimeError(f"FEISHU_HTTP_{response.status_code}")
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("FEISHU_INVALID_RESPONSE")
    if payload.get("code") not in (0, None) and payload.get("StatusCode") not in (0, None):
        raise RuntimeError(f"FEISHU_REJECTED: {payload.get('code') or payload.get('StatusCode')}")
    return payload


def main() -> int:
    url = os.environ.get(ENV_KEY, "").strip()
    if not url:
        print(f"{ENV_KEY} is not set")
        return 2
    for code, text in SAMPLES:
        post_text(url, text)
        print(f"sent {code}")
    print(f"sent {len(SAMPLES)} test messages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
