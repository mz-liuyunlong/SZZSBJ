"""Read-only evaluators for the first batch of scheduled alert scripts.

These rules need cross-day aggregation (3/5/7-day windows) or state that the
notification studio's single-page row comparison cannot express.  Every query
is bounded to one data date; missing data produces no message.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from .pure import (
    classify_no_order,
    evaluate_no_ads,
    is_listing_abnormal,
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


@dataclass(frozen=True)
class AlertMessage:
    rule_code: str
    target: str
    object_key: str
    body: str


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
    """SALE-04 W-02: keys with an approved/in-progress clearance application.

    The status pair follows the T2 W-02 working definition (D-10 pending):
    ``biz_clearance_applications.status IN ('running', 'done')`` matches the
    approved ``clearance_request`` approval count in the snapshot (89).
    """
    if not session.scalar(text("SELECT to_regclass('biz_clearance_applications') IS NOT NULL")):
        return set()
    rows = session.execute(
        text(
            """
            SELECT source_account_ref, store_id, item_id
            FROM biz_clearance_applications
            WHERE status IN ('running', 'done')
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
    """Group candidate rows by resolved owner open_id; unmatched are skipped."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    names: dict[str, str] = {}
    unmatched = 0
    for row in rows:
        target, name = _owner_target(row, owners, open_ids)
        if not target:
            unmatched += 1
            continue
        grouped[target].append(row)
        names[target] = name
    messages: list[AlertMessage] = []
    for target, items in grouped.items():
        display = names.get(target, "") or target
        body = [heading, f'负责人：<at user_id="{target}">{display}</at>（共 {len(items)} 个）', ""]
        body.extend(line(item) for item in items)
        messages.append(
            AlertMessage(
                rule_code=rule_code,
                target=target,
                object_key="|".join(str(i.get("object_key", "")) for i in items)
                if len(items) == 1
                else f"{rule_code}:{target}",
                body="\n".join(body),
            )
        )
    return messages, unmatched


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
        if row["listing_status"] is not None and row["listing_status"] not in ONLINE_STATUSES:
            stats["not_online_skipped"] += 1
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
    for raw in rows:
        row = dict(raw)
        if is_variant_product(row.get("product_tags_json")):
            stats["variant_skipped"] += 1
            continue
        if is_listing_abnormal(row.get("listing_status")):
            stats["listing_abnormal_skipped"] += 1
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
        row["object_key"] = f"{row['source_account_ref']}|{row['store_id']}|{row['item_id']}"
        if decision.remind:
            remind_rows.append(row)
            stats["remind"] += 1
        if decision.escalate and row["object_key"] not in escalated:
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
    broadcasts: dict[str, str] = {}

    def render(keys: set[str]) -> tuple[str, int]:
        return _owner_grouped_broadcast(
            [row for row in escalate_rows if row["object_key"] in keys],
            owners,
            open_ids,
            f"【广告缺失升级通报】数据截至 {data_through}",
            lambda r: (
                f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
                f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}："
                f"可售日 {r['launch_date_cn']}，已 {r['no_ads_days']} 天仍未创建广告"
            ),
        )

    keys = tuple(dict.fromkeys(row["object_key"] for row in escalate_rows))
    if keys:
        broadcasts["ARR-05"], stats["arr-05_owner_unmatched"] = render(set(keys))
    # Evaluation must never consume an escalation, even when outbound is enabled.
    return Evaluation(
        "ARR-04/05",
        data_through,
        messages,
        stats,
        broadcasts=broadcasts,
        escalation_keys=keys,
        render_escalation=lambda subset: render(subset)[0],
    )


def evaluate_prod_09(session: Session, now: datetime) -> Evaluation:
    """PROD-09: active + UNPUBLISHED + no WFS stock / inbound -> archive reminder."""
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
            WHERE COALESCE(l.disabled_reason,'') = ''
              AND l.listing_status = ANY(:unpublished)
              AND COALESCE(a.is_archived,false) = false
              AND COALESCE(l.lifecycle_status,'') NOT IN ('测品期','打品期')
              AND COALESCE(l.wfs_available_quantity,0) = 0
              AND COALESCE(l.inbound_quantity,0) = 0
            """
            ),
            {"unpublished": sorted(UNPUBLISHED_STATUSES)},
        )
        .mappings()
        .all()
    )
    candidates = [
        dict(r, object_key=f"{r['source_account_ref']}|{r['store_id']}|{r['item_id']}")
        for r in rows
    ]
    owners, open_ids = _owner_index(session), _owner_open_ids(session)
    broadcast_text, unmatched = _owner_grouped_broadcast(
        candidates,
        owners,
        open_ids,
        "【下架待归档清理提醒】以下链接已下架且无 WFS 库存/在途，请处理归档",
        lambda r: (
            f"- {r['store_name'] or ''} / SKU {r['local_sku'] or ''} / "
            f"MSKU {r['msku'] or ''} / {r['local_name'] or ''}"
        ),
    )
    return Evaluation(
        "PROD-09",
        None,
        [],
        {"rows": len(rows), "owner_unmatched_skipped": unmatched},
        broadcasts={"PROD-09": broadcast_text},
    )
