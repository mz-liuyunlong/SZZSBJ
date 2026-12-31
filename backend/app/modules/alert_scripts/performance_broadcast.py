"""REPORT-03/04/05 performance broadcast evaluators (scheduled alert scripts).

The existing ``performance_report.performance_report`` entry point is bound to an
authenticated :class:`Principal`.  A scheduled task has no user, so this module
reads ``mart_daily_sales_item_day`` itself and reuses the same currency split /
totals helpers as the read model without bypassing permissions.
"""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import performance_report
from .service import SHANGHAI, Evaluation

REPORT_CODES = ("REPORT-03", "REPORT-04", "REPORT-05")
EXCLUDED_STORES_ENV = "SZZSBJ_ALERT_SCRIPTS_EXCLUDED_STORES"
# The legacy performance summary excludes this internal test store.
DEFAULT_EXCLUDED_STORES = ("CN2502-悦斯电子(陈文胜）",)
_TITLES = {
    "REPORT-03": "【业绩日报播报】",
    "REPORT-04": "【业绩周报播报】",
    "REPORT-05": "【业绩月报播报】",
}


def report_window(
    code: str, today: date, latest_business_date: date | None = None
) -> tuple[date, date] | None:
    """Return the inclusive LA business-date window for a report code.

    REPORT-03 uses the latest available business date (the caller supplies it).
    REPORT-04 is the last complete Saturday..Friday week ending on the most
    recent Friday on/before ``today``. REPORT-05 is the previous calendar month.
    """
    if code == "REPORT-03":
        if latest_business_date is None:
            return None
        return latest_business_date, latest_business_date
    if code == "REPORT-04":
        end = today - timedelta(days=(today.weekday() - 4) % 7)
        return end - timedelta(days=6), end
    if code == "REPORT-05":
        last_prev_day = today.replace(day=1) - timedelta(days=1)
        return last_prev_day.replace(day=1), last_prev_day
    raise ValueError("Unsupported performance report code")


def excluded_stores() -> frozenset[str]:
    """Test-store exclusion list; comma separated env with the legacy default."""
    raw = os.environ.get(EXCLUDED_STORES_ENV)
    if raw is None:
        values = DEFAULT_EXCLUDED_STORES
    else:
        values = tuple(part.strip() for part in raw.split(",") if part.strip())
    return frozenset(values)


def _excluded(row: dict[str, Any], values: frozenset[str]) -> bool:
    name = (row.get("store_name") or "").strip()
    code = name.partition("-")[0].strip()
    sid = str(row.get("store_id") or "").strip()
    return (
        name in values
        or bool(sid and f"id:{sid}" in values)
        or bool(code and f"code:{code}" in values)
    )


def _as_mart(row: dict[str, Any]) -> SimpleNamespace:
    """Build the small attribute surface used by performance_report._split."""
    return SimpleNamespace(
        store_id=row.get("store_id"),
        store_name=row.get("store_name"),
        owner_ref=row.get("owner_ref"),
        sales_amount=row.get("sales_amount"),
        gross_profit_amount=row.get("gross_profit_amount"),
        ad_spend_amount=row.get("ad_spend_amount"),
        sem_ad_spend_amount=row.get("sem_ad_spend_amount"),
        sales_currency_code=row.get("sales_currency_code"),
        gross_profit_currency_code=row.get("gross_profit_currency_code"),
        ad_spend_currency_code=row.get("ad_spend_currency_code"),
        cost_status=row.get("cost_status"),
    )


def _load_rows(session: Session, start: date, end: date) -> list[dict[str, Any]]:
    result = (
        session.execute(
            text(
                """
            SELECT business_date_la, store_id, store_name, owner_ref,
                   sales_currency_code, gross_profit_currency_code, ad_spend_currency_code,
                   sales_amount, gross_profit_amount, ad_spend_amount, sem_ad_spend_amount,
                   cost_status
              FROM mart_daily_sales_item_day
             WHERE business_date_la BETWEEN :start AND :end
             ORDER BY business_date_la, store_id, owner_ref, item_id, msku
            """
            ),
            {"start": start, "end": end},
        )
        .mappings()
        .all()
    )
    return [dict(row) for row in result]


def _currency_reports(rows: list[dict[str, Any]]) -> list[performance_report.CurrencyReport]:
    buckets: dict[str | None, list[Any]] = defaultdict(list)
    for raw in rows:
        mart = _as_mart(raw)
        for currency, part in performance_report._split(mart, True):
            buckets[currency].append(part)
    return [
        performance_report._currency_report(currency, items, True, True)
        for currency, items in buckets.items()
    ]


def _dec(value: Decimal | None) -> Decimal:
    return value if value is not None else Decimal("0")


def _fmt_amount(value: Decimal | None) -> str:
    if value is None:
        return "-"
    return f"{value:.2f}"


def _fmt_pct(value: Decimal | None) -> str:
    if value is None:
        return "-"
    return f"{value:.2f}%"


def _render_report(
    code: str,
    start: date,
    end: date,
    reports: list[performance_report.CurrencyReport],
    store_names: dict[str | None, str],
) -> str:
    lines = [f"{_TITLES[code]}统计区间 {start} ~ {end}（洛杉矶业务日）"]
    for cr in reports:
        label = cr.currency_code or "未标币种"
        overview = cr.overall
        lines.append(
            f"[{label}] 合计：销售额 {_fmt_amount(overview.sales)} / 毛利 "
            f"{_fmt_amount(overview.order_profit)} / 毛利率 {_fmt_pct(overview.margin_pct)} / "
            f"{overview.rows} 行"
        )
        stores = sorted(
            cr.stores.items(), key=lambda item: (_dec(item[1].sales), item[0] or ""), reverse=True
        )
        for store_key, total in stores[:5]:
            store_name = store_names.get(store_key) or store_key or "未标店铺"
            lines.append(
                f"- 店铺 {store_name}：销售额 {_fmt_amount(total.sales)} / 毛利 "
                f"{_fmt_amount(total.order_profit)} / 毛利率 {_fmt_pct(total.margin_pct)}"
            )
        owners = sorted(
            cr.owners.items(), key=lambda item: (_dec(item[1].sales), item[0] or ""), reverse=True
        )
        for owner_key, total in owners[:5]:
            lines.append(
                f"- 负责人 {owner_key or '未标负责人'}：销售额 {_fmt_amount(total.sales)} / 毛利 "
                f"{_fmt_amount(total.order_profit)} / 毛利率 {_fmt_pct(total.margin_pct)}"
            )
    return "\n".join(lines)


def evaluate_performance_broadcast(session: Session, code: str, now: datetime) -> Evaluation:
    """Evaluate one REPORT-03/04/05 broadcast window (read-only, no permission)."""
    if code not in REPORT_CODES:
        raise ValueError("Unsupported performance report")
    today = now.astimezone(SHANGHAI).date()

    if code == "REPORT-03":
        latest = session.scalar(
            text(
                "SELECT max(business_date_la) FROM mart_daily_sales_item_day "
                "WHERE business_date_la <= :today"
            ),
            {"today": today},
        )
        window = report_window(code, today, latest_business_date=latest)
    else:
        window = report_window(code, today)
    if window is None:
        return Evaluation(code, skipped="NO_DATA")
    start, end = window

    rows = _load_rows(session, start, end)
    excluded = excluded_stores()
    kept = [row for row in rows if not _excluded(row, excluded)]
    excluded_rows = len(rows) - len(kept)
    if not kept:
        return Evaluation(
            code,
            data_date=end,
            skipped="NO_DATA",
            stats={"source_rows": len(rows), "excluded_rows": excluded_rows},
        )

    reports = _currency_reports(kept)
    store_names = {row.get("store_id"): (row.get("store_name") or "").strip() for row in kept}
    body = _render_report(code, start, end, reports, store_names)
    stats = {
        "source_rows": len(rows),
        "excluded_rows": excluded_rows,
        "rows": len(kept),
        "currencies": len(reports),
        "stores": len({row.get("store_id") for row in kept}),
        "owners": len({row.get("owner_ref") for row in kept if row.get("owner_ref")}),
    }
    return Evaluation(code, end, [], stats, broadcasts={code: body})
