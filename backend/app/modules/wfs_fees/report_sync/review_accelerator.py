"""评价加速器报名清单快照：按状态过滤、scrollId 翻页，写 ods_walmart_review_accelerator_snapshots。

接口 POST /v3/growth/reviews-accelerator/items?scrollId=*，请求体
{"filter": {"itemStatus": <状态>, "dateRange": "7DAYS"}}
（10-11 旧通道调通。走 v4 通用通道，v4 不校验请求体；12-07 的 400「filter must not be null」
是诊断脚本发了空请求体。这一类单独开关、默认关，一家店试拉核对返回结构后再开）。
响应里装商品的键、下一页 scrollId 的键以第一次实拉为准；这里两种常见写法都认，认不出就当没有。
快照只当结算利润的分摊权重（主方案 §8.6），不含费用。每行带 date_range（reviewsCollected 的窗口）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import uuid4

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

ITEM_KEYS: Final = ("items", "itemDetails", "payload")
SCROLL_KEYS: Final = ("nextScrollId", "scrollId")


def _items(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    for key in ITEM_KEYS:
        value = data.get(key)
        if isinstance(value, Mapping):
            value = next((v for v in value.values() if isinstance(v, list)), None)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, Mapping) and row.get("itemId")]
    return []


def _next_scroll(data: Mapping[str, Any], current: str) -> str | None:
    for source in (data, data.get("payload")):
        if not isinstance(source, Mapping):
            continue
        for key in SCROLL_KEYS:
            value = source.get(key)
            if isinstance(value, str) and value and value != current and value != "*":
                return value
    return None


def collect(
    page: Callable[[str, str], Any], statuses: Iterable[str], *, max_pages: int
) -> list[dict[str, Any]]:
    """每个状态从 scrollId=* 翻到空页（或没有下一页、或到页数上限）。

    同一商品后出现的覆盖先出现的。
    """
    by_item: dict[str, dict[str, Any]] = {}
    for status in statuses:
        scroll = "*"
        for _ in range(max_pages):
            result = page(status, scroll)
            data = getattr(result, "data", None)
            data = data if isinstance(data, Mapping) else {}
            rows = _items(data)
            if not rows:
                break
            for row in rows:
                by_item[str(row["itemId"])] = {**row, "_filter_status": status}
            nxt = _next_scroll(data, scroll)
            if nxt is None:
                break
            scroll = nxt
    return list(by_item.values())


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def snapshot_rows(
    job: Any, items: Iterable[Mapping[str, Any]], now: datetime, *, date_range: str
) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        raw = {k: v for k, v in item.items() if not str(k).startswith("_")}
        text = json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)
        rows.append(
            {
                "id": uuid4(),
                "source_account_ref": job.source_account_ref,
                "store_id": job.store_id,
                "source_run_id": job.id,
                "synced_at": now,
                "row_hash": hashlib.sha256(text.encode()).hexdigest(),
                "raw_row": raw,
                "snapshot_date": job.period_start,
                "item_id": str(item["itemId"])[:64],
                "sku": (str(item["sku"]) if item.get("sku") is not None else None),
                "status": str(item.get("itemStatus") or item.get("_filter_status") or "")[:32]
                or None,
                "reviews_collected": _int(item.get("reviewsCollected")),
                "enrolled_at": _time(item.get("enrollmentDate") or item.get("enrolledDate")),
                "category": (str(item["category"]) if item.get("category") is not None else None),
                "date_range": date_range[:16],
            }
        )
    return rows


def write_snapshots(
    session: Session,
    job: Any,
    items: Iterable[Mapping[str, Any]],
    now: datetime,
    *,
    date_range: str,
) -> int:
    from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot

    rows = snapshot_rows(job, items, now, date_range=date_range)
    if not rows:
        return 0
    stmt = pg_insert(ReviewAcceleratorSnapshot).values(rows)
    keep = ("id", "source_account_ref", "store_id", "snapshot_date", "item_id")
    stmt = stmt.on_conflict_do_update(
        constraint="uq_ods_wm_review_accelerator_snapshot",
        set_={column: getattr(stmt.excluded, column) for column in rows[0] if column not in keep}
        | {"updated_at": now},
    )
    session.execute(stmt)
    return len(rows)
