"""Read-only evaluators for the first batch of scheduled alert scripts.

These rules need cross-day aggregation (3/5/7-day windows) or state that the
notification studio's single-page row comparison cannot express.  Every query
is bounded to one data date; missing data produces no message.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from .pure import (
    classify_no_order,
    evaluate_no_ads,
    is_low_margin,
    is_variant_product,
    is_wfs_first_available,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
ONLINE_STATUSES = frozenset({"在线", "在售", "ONLINE", "PUBLISHED", "PUBLISH", "published"})
UNPUBLISHED_STATUSES = frozenset(
    {"离线", "下线", "未上架", "UNPUBLISHED", "unpublished", "OFFLINE", "offline"}
)
LOW_MARGIN_THRESHOLD = Decimal("8")
CLEARANCE_EXCLUDED_STATUSES = frozenset({"running", "done"})
FALLBACK_OWNER_TARGET = "ou_b0c2dbb328bcc985cbe206ab5b89a255"
FALLBACK_OWNER_NAME = "张清宇"
WFS_FEE_STATUS_LABELS = {
    "pending_confirm": "未开Case",
    "following": "跟进中",
    "archive_pending": "待归档审核",
    "archived": "已归档",
    "recovered": "已追回",
}


@dataclass(frozen=True)
class AlertMessage:
    rule_code: str
    target: str
    object_key: str
    body: str
    action_path: str | None = None
    mark_keys: tuple[str, ...] = ()


@dataclass
class Evaluation:
    rule_code: str
    data_date: date | None = None
    messages: list[AlertMessage] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    skipped: str | None = None
    broadcasts: dict[str, str] = field(default_factory=dict)
    escalation_keys: tuple[str, ...] = ()
    render_escalation: Callable[[set[str]], str] | None = None
    extra_body: str | None = None
    action_items: list[dict[str, Any]] = field(default_factory=list)
    resolved_keys: tuple[str, ...] = ()


def _dec(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


def _latest_sales_date(session: Session) -> date | None:
    return session.scalar(text("SELECT max(business_date_la) FROM mart_daily_sales_item_day"))


def _latest_inventory_date(session: Session) -> date | None:
    return session.scalar(
        text("SELECT max(snapshot_date_la) FROM fact_walmart_listing_inventory_daily")
    )


def _clearance_excluded_keys(session: Session) -> set[tuple[str, str, str]]:
    """SALE-04 uses the approval decision even after the clearance plan expires."""
    rows = session.execute(
        text(
            """
            SELECT DISTINCT c.source_account_ref, c.store_id, c.item_id
            FROM biz_clearance_applications c
            JOIN app_approval_requests a
              ON a.id=c.approval_id AND a.source_account_ref=c.source_account_ref
            WHERE a.approval_type='clearance_request' AND a.status='approved'
            """
        )
    ).all()
    return {
        (str(row[0]), str(row[1]), str(row[2]))
        for row in rows
        if row[0] is not None and row[1] is not None and row[2] is not None
    }


def _owner_index(session: Session) -> dict[tuple[str, str], tuple[str, str]]:
    """(account, local_sku) -> (owner_uid, owner_name) when unambiguous.

    Listing 管理显示的产品负责人来自产品管理（领星产品资料）的本地 SKU 负责人
    （data_pages/listing_info.py:1-10）；Listing 表自己的 owner_ref 不用于兜底。
    """
    rows = session.execute(
        text(
            """
            SELECT source_account_ref AS account, btrim(lingxing_sku_code) AS sku,
                   max(nullif(btrim(owner_uid), '')) AS owner_uid,
                   max(nullif(btrim(owner_name), '')) AS owner_name
            FROM dwd_lingxing_sku_product_info_current
            WHERE nullif(btrim(lingxing_sku_code), '') IS NOT NULL
            GROUP BY 1, 2
            HAVING count(DISTINCT nullif(btrim(owner_uid), '')) = 1
            """
        )
    ).mappings()
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for row in rows:
        if row["owner_uid"]:
            out[(str(row["account"]), str(row["sku"]))] = (
                str(row["owner_uid"]),
                str(row["owner_name"] or row["owner_uid"]),
            )
    return out


def _owner_open_ids(session: Session) -> dict[tuple[str, str], str]:
    """(account, owner_uid) -> single active Feishu open_id, ambiguous skipped."""
    if not session.scalar(
        text("SELECT to_regclass('ops_lingxing_owner_user_mappings') IS NOT NULL")
    ):
        # Older read-only snapshots have no owner-user mapping table. Match the
        # product-management owner name against active app users instead.
        rows = session.execute(
            text(
                """
                SELECT i.source_account_ref AS account, i.owner_uid AS owner_uid,
                       u.feishu_open_id AS open_id
                FROM (
                    SELECT DISTINCT source_account_ref, owner_uid, owner_name
                    FROM dwd_lingxing_sku_product_info_current
                ) i
                JOIN app_users u
                  ON btrim(coalesce(u.display_name,'')) = btrim(i.owner_name)
                  OR btrim(coalesce(u.feishu_name,'')) = btrim(i.owner_name)
                WHERE u.is_active::int = 1
                  AND u.feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
                GROUP BY 1, 2, 3
                """
            )
        ).mappings()
        grouped: dict[tuple[str, str], set[str]] = defaultdict(set)
        for row in rows:
            grouped[(str(row["account"]), str(row["owner_uid"]))].add(str(row["open_id"]))
        return {key: next(iter(vals)) for key, vals in grouped.items() if len(vals) == 1}
    rows = session.execute(
        text(
            """
            SELECT m.source_account_ref AS account, m.owner_uid AS owner_uid,
                   u.feishu_open_id AS open_id
            FROM ops_lingxing_owner_user_mappings m
            JOIN app_users u ON u.id = m.app_user_id
            WHERE u.is_active::int = 1
              AND u.feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
            GROUP BY 1, 2, 3
            """
        )
    ).mappings()
    grouped: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in rows:
        grouped[(str(row["account"]), str(row["owner_uid"]))].add(str(row["open_id"]))
    return {key: next(iter(vals)) for key, vals in grouped.items() if len(vals) == 1}


def _owner_target(
    row: dict[str, Any],
    owners: dict[tuple[str, str], tuple[str, str]],
    open_ids: dict[tuple[str, str], str],
) -> tuple[str | None, str]:
    local_sku = str(row.get("local_sku") or "").strip()
    found = owners.get((str(row["source_account_ref"]), local_sku)) if local_sku else None
    if not found:
        return None, ""
    uid, name = found
    return open_ids.get((str(row["source_account_ref"]), uid)), name


def _group_messages(
    rule_code: str,
    rows: list[dict[str, Any]],
    owners: dict[tuple[str, str], tuple[str, str]],
    open_ids: dict[tuple[str, str], str],
    heading: str,
    line: Any,
) -> tuple[list[AlertMessage], int]:
    """Group candidate rows by owner open_id; unmatched owners go to 张清宇."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    names: dict[str, str] = {}
    unmatched = 0
    for row in rows:
        target, name = _owner_target(row, owners, open_ids)
        if not target:
            unmatched += 1
            target, name = FALLBACK_OWNER_TARGET, FALLBACK_OWNER_NAME
        grouped[target].append(row)
        names[target] = name
    messages: list[AlertMessage] = []
    for target, owner_rows in grouped.items():
        display = names.get(target, "") or target
        # Keep each first-report card and its receipts together on large scans.
        for items, lines in _digest_batches(owner_rows, line):
            owner = f'负责人：<at user_id="{target}">{display}</at>（共 {len(items)} 个）'
            messages.append(
                AlertMessage(
                    rule_code=rule_code,
                    target=target,
                    object_key=str(items[0].get("object_key", "")) if len(items) == 1
                    else f"{rule_code}:{target}",
                    body="\n".join([heading, owner, "", *lines]),
                    mark_keys=tuple(i["mark_key"] for i in items if i.get("mark_key")),
                )
            )
    return messages, unmatched


def _digest_batches(rows, render):
    items, lines, size = [], [], 0
    for row in rows:
        line = render(row)
        length = len(line.encode("utf-8")) + 1
        if row.get("mark_key") and items and size + length > 12_000:
            yield items, lines
            items, lines, size = [], [], 0
        items.append(row)
        lines.append(line)
        size += length
    if items:
        yield items, lines


def _owner_grouped_broadcast(
    rows: list[dict[str, Any]],
    owners: dict[tuple[str, str], tuple[str, str]],
    open_ids: dict[tuple[str, str], str],
    heading: str,
    line: Any,
) -> tuple[str, int]:
    """Build one group text with @owner blocks and counts (for configured groups)."""
    by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
    names: dict[str, str] = {}
    unmatched: list[dict[str, Any]] = []
    for row in rows:
        target, name = _owner_target(row, owners, open_ids)
        if not target:
            unmatched.append(row)
            continue
        by_target[target].append(row)
        names[target] = name
    parts = [heading]
    for target in sorted(by_target):
        items = by_target[target]
        display = names.get(target, "") or target
        parts.append(f'<at user_id="{target}">{display}</at>（{len(items)} 个）')
        parts.extend(line(item) for item in items)
    if unmatched:
        parts.append(f"未匹配负责人（{len(unmatched)} 个）")
        parts.extend(line(item) for item in unmatched)
    return "\n".join(parts), len(unmatched)


def evaluate_sale_no_order(session: Session, now: datetime) -> Evaluation:
    """SALE-01/02/03: 3/5/7-day no-order bucket, adjusted inventory/archive rules."""
    data_date = _latest_sales_date(session)
    if data_date is None:
        return Evaluation("SALE-01/02/03", skipped="NO_SALES_DATA")
    start7 = data_date - timedelta(days=6)
    start5 = data_date - timedelta(days=4)
    start3 = data_date - timedelta(days=2)
    rows = (
        session.execute(
            text(
                """
            WITH agg AS (
              SELECT source_account_ref, store_id, item_id,
                COALESCE(SUM(CASE WHEN business_date_la >= :start7
                                  THEN order_count END),0) AS orders7,
                COALESCE(SUM(CASE WHEN business_date_la >= :start5
                                  THEN order_count END),0) AS orders5,
                COALESCE(SUM(CASE WHEN business_date_la >= :start3
                                  THEN order_count END),0) AS orders3
              FROM mart_daily_sales_item_day
              WHERE business_date_la BETWEEN :start7 AND :data_date
              GROUP BY 1,2,3
            )
            SELECT l.source_account_ref, l.store_id, l.item_id, l.store_name, l.msku,
                   l.local_sku, l.local_name, l.lifecycle_status, l.listing_status,
                   l.wfs_available_quantity, l.available_quantity,
                   COALESCE(a.is_archived,false) AS is_archived,
                   COALESCE(g.orders7,0)::bigint AS orders7,
                   COALESCE(g.orders5,0)::bigint AS orders5,
                   COALESCE(g.orders3,0)::bigint AS orders3
            FROM mart_listing_management_current l
            LEFT JOIN agg g USING (source_account_ref, store_id, item_id)
            LEFT JOIN listing_archive_states a
              ON a.source_account_ref=l.source_account_ref
             AND a.store_id=l.store_id AND a.item_id=l.item_id
            """
            ),
            {"start7": start7, "start5": start5, "start3": start3, "data_date": data_date},
        )
        .mappings()
        .all()
    )

    stats = {"rows": len(rows), "archived_skipped": 0, "not_online_skipped": 0}
    candidates: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if row["is_archived"]:
            stats["archived_skipped"] += 1
            continue
        if not (_dec(row["wfs_available_quantity"]) > 0 or _dec(row["available_quantity"]) > 1):
            continue
        bucket = classify_no_order(int(row["orders7"]), int(row["orders5"]), int(row["orders3"]))
        if bucket is None:
            continue
        row["bucket"] = bucket
        row["object_key"] = f"{row['source_account_ref']}|{row['store_id']}|{row['item_id']}"
        candidates.append(row)
        stats[f"bucket_{bucket}"] = stats.get(f"bucket_{bucket}", 0) + 1

    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    label = {7: "近7天没出单", 5: "近5天没出单", 3: "近3天没出单"}

    def line(r: dict[str, Any]) -> str:
        return (
            f"- [{label[r['bucket']]}] {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}（WFS "
            f"{r['wfs_available_quantity']}，非WFS {r['available_quantity']}）"
        )

    messages, unmatched = _group_messages(
        "SALE-01/02/03",
        candidates,
        owners,
        open_ids,
        f"【不出单产品通报】数据日 {data_date}",
        line,
    )
    stats["owner_unmatched_skipped"] = unmatched
    extra_body = None
    if candidates:
        extra_body = "\n".join(
            [f"【不出单产品通报】数据日 {data_date}（群版汇总，共 {len(candidates)} 个）"]
            + [line(row) for row in candidates]
        )
    return Evaluation("SALE-01/02/03", data_date, messages, stats, extra_body=extra_body)


def evaluate_sale_low_margin(session: Session, now: datetime) -> Evaluation:
    """SALE-04: 7-day weighted gross margin < 8%, T-2 end date."""
    today = now.astimezone(SHANGHAI).date()
    data_date = today - timedelta(days=2)
    latest = _latest_sales_date(session)
    if latest is None or latest < data_date:
        return Evaluation("SALE-04", skipped="NO_T2_SALES_DATA")
    start = data_date - timedelta(days=6)
    rows = (
        session.execute(
            text(
                """
            WITH agg AS (
              SELECT source_account_ref, store_id, item_id,
                     SUM(sales_amount) AS sales_amount,
                     SUM(gross_profit_amount) AS gross_profit_amount
              FROM mart_daily_sales_item_day
              WHERE business_date_la BETWEEN :start AND :data_date
              GROUP BY 1,2,3
            ),
            cand AS (
              SELECT g.*,
                     CASE WHEN g.sales_amount > 0
                          THEN g.gross_profit_amount / g.sales_amount * 100 END AS margin_pct
              FROM agg g WHERE g.sales_amount > 0
            )
            SELECT l.source_account_ref, l.store_id, l.item_id, l.store_name, l.msku,
                   l.local_sku, l.local_name, l.lifecycle_status,
                   c.sales_amount, c.gross_profit_amount, c.margin_pct,
                   COALESCE(a.is_archived,false) AS is_archived
            FROM cand c
            JOIN mart_listing_management_current l USING (source_account_ref, store_id, item_id)
            LEFT JOIN listing_archive_states a
              ON a.source_account_ref=l.source_account_ref
             AND a.store_id=l.store_id AND a.item_id=l.item_id
            WHERE c.margin_pct < :threshold
            """
            ),
            {"start": start, "data_date": data_date, "threshold": LOW_MARGIN_THRESHOLD},
        )
        .mappings()
        .all()
    )

    clearance_keys = _clearance_excluded_keys(session)
    stats = {
        "rows": len(rows),
        "archived_skipped": 0,
        "lifecycle_skipped": 0,
        "clearance_skipped": 0,
    }
    candidates: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if row["is_archived"]:
            stats["archived_skipped"] += 1
            continue
        if (row.get("lifecycle_status") or "") in {"测品期", "清货期"}:
            stats["lifecycle_skipped"] += 1
            continue
        if (row["source_account_ref"], row["store_id"], row["item_id"]) in clearance_keys:
            stats["clearance_skipped"] += 1
            continue
        if not is_low_margin(row["sales_amount"], row["gross_profit_amount"], LOW_MARGIN_THRESHOLD):
            continue
        row["object_key"] = f"{row['source_account_ref']}|{row['store_id']}|{row['item_id']}"
        candidates.append(row)

    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    messages, unmatched = _group_messages(
        "SALE-04",
        candidates,
        owners,
        open_ids,
        f"【低毛利率产品通报】近7天 {start} ~ {data_date}，加权平均毛利率 < 8%",
        lambda r: (
            f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}："
            f"毛利率 {float(r['margin_pct']):.2f}%（销售额 {r['sales_amount']}）"
        ),
    )
    stats["owner_unmatched_skipped"] = unmatched
    return Evaluation("SALE-04", data_date, messages, stats)


def evaluate_wfs_arrival(session: Session, now: datetime) -> Evaluation:
    """ARR-03: WFS inventory 0→>0 (or first snapshot) and absolute value >5."""
    data_date = _latest_inventory_date(session)
    if data_date is None:
        return Evaluation("ARR-03", skipped="NO_INVENTORY_SNAPSHOT")
    prev_date = session.scalar(
        text(
            "SELECT max(snapshot_date_la) FROM fact_walmart_listing_inventory_daily "
            "WHERE snapshot_date_la < :d"
        ),
        {"d": data_date},
    )
    rows = (
        session.execute(
            text(
                """
            SELECT c.source_account_ref, c.store_id, c.item_id, c.msku,
                   l.store_name, l.local_sku, l.local_name,
                   c.wfs_available_quantity AS current_wfs,
                   p.wfs_available_quantity AS previous_wfs
            FROM fact_walmart_listing_inventory_daily c
            LEFT JOIN fact_walmart_listing_inventory_daily p
              ON p.source_account_ref=c.source_account_ref AND p.store_id=c.store_id
             AND p.item_id=c.item_id AND p.snapshot_date_la=:prev_date
            LEFT JOIN mart_listing_management_current l
              ON l.source_account_ref=c.source_account_ref AND l.store_id=c.store_id
             AND l.item_id=c.item_id
            WHERE c.snapshot_date_la=:data_date
              AND c.wfs_available_quantity > 5
              AND (p.wfs_available_quantity IS NULL OR p.wfs_available_quantity = 0)
            """
            ),
            {"data_date": data_date, "prev_date": prev_date},
        )
        .mappings()
        .all()
    )
    candidates = []
    stats = {"rows": len(rows)}
    for raw in rows:
        row = dict(raw)
        if not is_wfs_first_available(row["previous_wfs"], row["current_wfs"]):
            continue
        row["object_key"] = f"{row['source_account_ref']}|{row['store_id']}|{row['item_id']}"
        candidates.append(row)
    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    messages, unmatched = _group_messages(
        "ARR-03",
        candidates,
        owners,
        open_ids,
        f"【上架可售通报】数据日 {data_date}（WFS库存 0 → >0，且 >5）",
        lambda r: (
            f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}："
            f"WFS可售库存 {r['previous_wfs'] if r['previous_wfs'] is not None else '无前值'} → "
            f"{r['current_wfs']}"
        ),
    )
    stats["owner_unmatched_skipped"] = unmatched
    return Evaluation("ARR-03", data_date, messages, stats)


def evaluate_wfs_no_ads(session: Session, now: datetime) -> Evaluation:
    """ARR-04/05: no ad coverage after the WFS sellable date (daily data date)."""
    data_through = session.scalar(
        text("SELECT max(business_date_la) FROM fact_walmart_ad_item_sp_daily")
    )
    if data_through is None:
        return Evaluation("ARR-04/05", skipped="NO_AD_DATA")
    rows = (
        session.execute(
            text(
                """
            SELECT f.source_account_ref, f.store_id, f.item_id, f.msku, f.launch_date_cn,
                   l.store_name, l.local_sku, l.local_name,
                   l.product_tags_json, l.listing_status, l.product_tags_match_status,
                   COALESCE(SUM(a.ad_spend_amount),0) AS ad_spend_sum,
                   COALESCE(SUM(a.num_ads_shown),0) AS impressions_sum,
                   count(a.id) AS ad_row_count
            FROM listing_wfs_first_stock f
            JOIN mart_listing_management_current l
              ON l.source_account_ref=f.source_account_ref AND l.store_id=f.store_id
             AND l.item_id=f.item_id
            LEFT JOIN fact_walmart_ad_item_sp_daily a
              ON a.source_account_ref=f.source_account_ref AND a.store_id=f.store_id
             AND a.item_id=f.item_id
             AND a.business_date_la BETWEEN f.launch_date_cn AND :data_through
            WHERE f.launch_date_cn IS NOT NULL
            GROUP BY 1,2,3,4,5,6,7,8,9,10,11
            ORDER BY f.launch_date_cn
            """
            ),
            {"data_through": data_through},
        )
        .mappings()
        .all()
    )

    escalated: set[str] = set()
    if session.scalar(text("SELECT to_regclass('ops_alert_script_marks') IS NOT NULL")):
        escalated = {
            str(v)
            for v in session.scalars(
                text("SELECT object_key FROM ops_alert_script_marks WHERE rule_code='ARR-05'")
            )
        }
    approved_cycles: dict[str, set[int]] = defaultdict(set)
    if session.scalar(text("SELECT to_regclass('app_approval_requests') IS NOT NULL")):
        for ref, cycle_value in session.execute(
            text(
                """
                SELECT business_ref, NULLIF(snapshot->>'cycle', '')::int
                FROM app_approval_requests
                WHERE approval_type='arr05_reason' AND status='approved'
                """
            )
        ).all():
            if cycle_value is not None:
                approved_cycles[str(ref)].add(int(cycle_value))
    latest_escalated_cycle: dict[str, int] = {}
    for marked_key in escalated:
        if "|cycle=" in marked_key:
            base, raw_cycle = marked_key.rsplit("|cycle=", 1)
            try:
                cycle_value = int(raw_cycle)
            except ValueError:
                continue
            latest_escalated_cycle[base] = max(
                latest_escalated_cycle.get(base, 0), cycle_value
            )
        else:
            # Legacy once-ever marks from the previous policy stay suppressed.
            latest_escalated_cycle[marked_key] = 10**6
    stats = {
        "rows": len(rows),
        "remind": 0,
        "escalate": 0,
        "resolved": 0,
        "variant_skipped": 0,
        "listing_abnormal_skipped": 0,
        "tag_unmatched": 0,
    }
    remind_rows: list[dict[str, Any]] = []
    escalate_rows: list[dict[str, Any]] = []
    action_items: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if is_variant_product(row.get("product_tags_json")):
            stats["variant_skipped"] += 1
            continue
        if (row.get("product_tags_match_status") or "matched") != "matched":
            stats["tag_unmatched"] += 1
        decision = evaluate_no_ads(
            sellable_date=row["launch_date_cn"],
            data_through=data_through,
            ad_spend_sum=_dec(row["ad_spend_sum"]),
            impressions_sum=_dec(row["impressions_sum"]),
            ad_row_count=int(row["ad_row_count"]),
            already_escalated=False,
        )
        if decision.resolved:
            stats["resolved"] += 1
            continue
        row["no_ads_days"] = decision.no_ads_days
        base_key = f"{row['source_account_ref']}|{row['store_id']}|{row['item_id']}"
        row["base_key"] = base_key
        if decision.remind:
            row["object_key"] = base_key
            remind_rows.append(row)
            stats["remind"] += 1
        # ARR-05 runs every +3 sellable days.  Once a cycle has been escalated,
        # the next cycle only opens after the current cycle is approved; an
        # approval therefore postpones the next escalation instead of closing the
        # item forever.
        cycle = (decision.no_ads_days // 3) * 3 if decision.no_ads_days >= 3 else 0
        latest = latest_escalated_cycle.get(base_key)
        if latest is not None and latest > cycle:
            # Legacy once-ever marks and future cycles remain suppressed.
            continue
        if latest is not None and latest not in approved_cycles.get(base_key, set()):
            # Late submissions and corrections must close the notified cycle.
            cycle = latest
        cycle_key = f"{base_key}|cycle={cycle}"
        row["cycle_key"] = cycle_key
        cycle_eligible = latest is None or cycle >= latest + 3
        if decision.escalate and cycle > 0:
            action_items.append(
                {
                    "source_account_ref": row["source_account_ref"],
                    "store_id": row["store_id"],
                    "item_id": row["item_id"],
                    "store_name": row["store_name"],
                    "local_sku": row["local_sku"],
                    "msku": row["msku"],
                    "local_name": row["local_name"],
                    "launch_date_cn": row["launch_date_cn"],
                    "no_ads_days": decision.no_ads_days,
                    "cycle": cycle,
                    "base_key": base_key,
                    "cycle_key": cycle_key,
                }
            )
            if cycle_eligible and cycle_key not in escalated:
                escalate_rows.append(row)
                stats["escalate"] += 1
    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    messages: list[AlertMessage] = []
    built, unmatched = _group_messages(
        "ARR-04",
        remind_rows,
        owners,
        open_ids,
        f"【广告缺失提醒】数据截至 {data_through}",
        lambda r: (
            f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}："
            f"可售日 {r['launch_date_cn']}，已 {r['no_ads_days']} 天无广告"
        ),
    )
    messages.extend(built)
    stats["arr-04_owner_unmatched"] = unmatched
    arr05_messages, unmatched05 = _group_messages(
        "ARR-05",
        escalate_rows,
        owners,
        open_ids,
        f"【广告缺失升级通报】数据截至 {data_through}",
        lambda r: (
            f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}："
            f"可售日 {r['launch_date_cn']}，已 {r['no_ads_days']} 天仍未创建广告"
        ),
    )
    keys_by_target: dict[str, list[str]] = defaultdict(list)
    for row in escalate_rows:
        target, _ = _owner_target(row, owners, open_ids)
        target = target or FALLBACK_OWNER_TARGET
        keys_by_target[target].append(row["cycle_key"])
    for message in arr05_messages:
        messages.append(
            replace(
                message,
                action_path=(
                    "/data-center/approval-workspace?arr05_target="
                    f"{quote(message.target, safe='')}"
                ),
                mark_keys=tuple(dict.fromkeys(keys_by_target.get(message.target, ()))),
                object_key=f"ARR-05:{message.target}",
            )
        )
    for item in action_items:
        target, owner_name = _owner_target(item, owners, open_ids)
        item["target"] = target or FALLBACK_OWNER_TARGET
        item["owner_name"] = owner_name if target else FALLBACK_OWNER_NAME
    stats["arr-05_owner_unmatched"] = unmatched05
    keys = tuple(dict.fromkeys(row["cycle_key"] for row in escalate_rows))
    # Evaluation must never consume an escalation, even when outbound is enabled.
    return Evaluation(
        "ARR-04/05",
        data_through,
        messages,
        stats,
        escalation_keys=keys,
        action_items=action_items,
    )


def evaluate_prod_09(session: Session, now: datetime) -> Evaluation:
    """PROD-09: non-trial non-archived links with no WFS stock or inbound stock."""
    rows = (
        session.execute(
            text(
                """
            SELECT l.source_account_ref, l.store_id, l.item_id, l.store_name, l.msku,
                   l.local_sku, l.local_name, l.lifecycle_status, l.listing_status,
                   l.wfs_available_quantity, l.inbound_quantity,
                   COALESCE(a.is_archived,false) AS is_archived
            FROM mart_listing_management_current l
            LEFT JOIN listing_archive_states a
              ON a.source_account_ref=l.source_account_ref
             AND a.store_id=l.store_id AND a.item_id=l.item_id
            WHERE COALESCE(a.is_archived,false) = false
              AND COALESCE(l.lifecycle_status,'') NOT IN ('测品期','打品期')
              AND COALESCE(l.wfs_available_quantity,0) = 0
              AND COALESCE(l.inbound_quantity,0) = 0
            """
            )
        )
        .mappings()
        .all()
    )
    candidates = [
        dict(r, object_key=f"{r['source_account_ref']}|{r['store_id']}|{r['item_id']}")
        for r in rows
    ]
    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    messages, unmatched = _group_messages(
        "PROD-09",
        candidates,
        owners,
        open_ids,
        "【下架待归档清理提醒】以下链接无 WFS 库存/在途，请处理归档",
        lambda r: (
            f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}"
        ),
    )
    return Evaluation(
        "PROD-09",
        None,
        messages,
        {"rows": len(rows), "owner_unmatched_skipped": unmatched},
    )


def evaluate_wfs_fee_anomaly(session: Session, now: datetime) -> Evaluation:
    """WFSFEE-01: WFS fee anomaly cases whose displayed 立案时间 is today."""
    today = now.astimezone(SHANGHAI).date()
    if not session.scalar(
        text("SELECT to_regclass('ops_wfs_fee_anomaly_cases') IS NOT NULL")
    ):
        return Evaluation("WFSFEE-01", skipped="NO_WFS_FEE_CASE_TABLE")
    rows = (
        session.execute(
            text(
                """
                SELECT c.id, c.source_account_ref, c.store_id,
                       c.store_name_snapshot, c.msku, c.local_sku_snapshot,
                       c.product_name_snapshot, c.owner_ref,
                       c.owner_name_snapshot, c.currency_code,
                       c.manual_unit_fee, c.actual_unit_fee, c.unit_fee_diff,
                       c.estimated_recover_amount, c.latest_settlement_date,
                       c.status, c.detection_status, c.first_alert_at,
                       c.case_opened_at, c.created_at,
                       l.store_name AS listing_store_name,
                       l.local_sku AS listing_sku,
                       l.local_name AS listing_name
                FROM ops_wfs_fee_anomaly_cases c
                LEFT JOIN mart_listing_management_current l
                  ON l.source_account_ref=c.source_account_ref
                 AND l.store_id=c.store_id AND l.item_id=c.item_id
                WHERE COALESCE(c.is_deleted,false) = false
                  AND (
                      COALESCE(c.case_opened_at, c.first_alert_at)
                      AT TIME ZONE 'Asia/Shanghai'
                  )::date = :today
                ORDER BY c.first_alert_at, c.id
                """
            ),
            {"today": today},
        )
        .mappings()
        .all()
    )
    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    name_rows = session.execute(
        text(
            """
            SELECT btrim(coalesce(display_name,'')) AS display_name,
                   btrim(coalesce(feishu_name,'')) AS feishu_name,
                   feishu_open_id
            FROM app_users
            WHERE is_active::int = 1
              AND feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
            """
        )
    ).all()
    by_name: dict[str, set[str]] = defaultdict(set)
    for display_name, feishu_name, open_id in name_rows:
        if display_name:
            by_name[str(display_name)].add(str(open_id))
        if feishu_name:
            by_name[str(feishu_name)].add(str(open_id))

    def money(value: Any, currency: str) -> str:
        amount = _dec(value)
        symbol = "$" if (currency or "USD").upper() == "USD" else f"{currency} "
        return f"{symbol}{amount:,.2f}"

    messages: list[AlertMessage] = []
    stats = {"rows": len(rows), "owner_fallback": 0}
    for raw in rows:
        row = dict(raw)
        target, owner_name = _owner_target(
            {
                "source_account_ref": row["source_account_ref"],
                "local_sku": row.get("listing_sku") or row.get("local_sku_snapshot") or "",
            },
            owners,
            open_ids,
        )
        if not target and row.get("owner_name_snapshot"):
            candidates = by_name.get(str(row["owner_name_snapshot"]).strip(), set())
            if len(candidates) == 1:
                target = next(iter(candidates))
                owner_name = str(row["owner_name_snapshot"])
        if not target:
            target = FALLBACK_OWNER_TARGET
            owner_name = FALLBACK_OWNER_NAME
            stats["owner_fallback"] += 1
        display_owner = row.get("owner_name_snapshot") or row.get("owner_ref") or "未分配"
        display_store = row.get("store_name_snapshot") or row.get("store_id") or ""
        card_store = row.get("listing_store_name") or display_store
        display_msku = row.get("msku") or ""
        display_sku = (
            row.get("local_sku_snapshot")
            or row.get("listing_sku")
            or ""
        )
        first_alert = row.get("first_alert_at") or row.get("created_at")
        discovered_at = (
            first_alert.astimezone(SHANGHAI).date()
            if isinstance(first_alert, datetime)
            else (first_alert or today)
        )
        currency = row.get("currency_code") or "USD"
        status = str(row.get("status") or "")
        status_label = WFS_FEE_STATUS_LABELS.get(status, status)
        body = "\n".join(
            [
                "【WFS 费用异常 · 今日立案】",
                f"店铺：{card_store}",
                f"MSKU：{display_msku}｜SKU：{display_sku}｜"
                f"商品：{row.get('product_name_snapshot') or row.get('listing_name') or '-'}",
                f'负责人：<at user_id="{target}">{owner_name}</at>',
                f"立案时间：{today}（上海日期）",
                (
                    f"标准单件 WFS：{money(row.get('manual_unit_fee'), currency)}｜"
                    f"实际单件：{money(row.get('actual_unit_fee'), currency)}｜"
                    f"单件差：{money(row.get('unit_fee_diff'), currency)}"
                ),
                (
                    f"预计追回：{money(row.get('estimated_recover_amount'), currency)}｜"
                    f"最新结算日：{row.get('latest_settlement_date') or '-'}"
                ),
                (
                    f"状态：{status_label}｜检测状态：{row.get('detection_status') or '-'}"
                ),
            ]
        )
        params = [
            ("case_id", str(row["id"])),
            ("store", str(display_store)),
            ("owner", str(display_owner)),
            ("msku", str(display_msku)),
            ("status", status_label),
            ("date_from", str(discovered_at)),
            ("date_to", str(today)),
        ]
        action_path = "/warehouse/wfs-fee-alert?" + "&".join(
            f"{key}={quote(value, safe='')}" for key, value in params
        )
        messages.append(
            AlertMessage(
                rule_code="WFSFEE-01",
                target=target,
                object_key=f"WFSFEE-01:{row['id']}",
                body=body,
                action_path=action_path,
            )
        )
    return Evaluation("WFSFEE-01", today, messages, stats)
