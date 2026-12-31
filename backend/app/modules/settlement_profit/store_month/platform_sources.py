"""只读取已有领星 V2 结算采集。配送费事实表不会保留全部零销量交易。"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.integration_sync.models import IntegrationSyncRun
from app.modules.integration_sync.models import IntegrationSyncRunWorkItem as Work
from app.modules.warehouse_wfs.models import WfsSettlementCollection as Collection

from .sources import SOURCE_REF

# 去除历史订单回查以及拆分大窗口时丢弃的首个探测页。只投影核算需要的列。
PAGES = text("""
with pages as (
    select w.scope_key, w.offset_value, w.response_count,
           b.payload_json #> '{data,dataList}' as rows,
           coalesce(b.payload_json #>> '{data,totalCount}', b.payload_json ->> 'total') as total
    from gov_integration_sync_run_work_items w
    join ods_api_raw_request_refs rr on rr.work_item_id=w.id
        and rr.run_id=w.run_id and rr.is_success
    join ods_api_raw_blobs b on b.id=rr.raw_blob_id and b.storage_mode='database'
    where w.run_id=:run and w.status='succeeded'
      and w.request_safe_params->>'store_id'=:store
      and w.request_safe_params->>'endpoint'='/basicOpen/finance/settlement/profitList'
      and w.request_safe_params->>'order_lookup_count'='0'
      and w.request_safe_params->>'start_date' >= :start
      and w.request_safe_params->>'end_date' <= :end
), complete as (
    select scope_key from pages group by scope_key
    having min(offset_value)=0 and count(*)=count(distinct offset_value)
      and min(total)=max(total) and sum(response_count)=max(total)::bigint
      and bool_and(jsonb_array_length(rows)=response_count)
)
select r->>'uniqueId',r->>'storeId',r->>'platformCode',r->>'currency',
       r->>'settlementTime',r->>'platformOrderNo',r->>'msku',r->>'localSku',
       r#>>'{profitItems,customPromotionFee}'
from pages join complete using(scope_key)
cross join lateral jsonb_array_elements(rows) r
order by scope_key,offset_value
""")


class PromotionRows(list[tuple]):
    """Provenance used only for booked entries, without exposing the original payload."""

    def __init__(self) -> None:
        super().__init__()
        self.captured: dict[str, str] = {}


def promotions(session: Session, store: str, days: set[date]) -> tuple[list[tuple], set[date]]:
    """每个结算日选一次最新完整采集。缺页、字段缺失不回退到过期金额。"""
    if not days:
        return [], set()
    query = (
        select(Collection)
        .join(IntegrationSyncRun, IntegrationSyncRun.id == Collection.run_id)
        .where(
            Collection.source_account_ref == SOURCE_REF,
            Collection.store_id == store,
            IntegrationSyncRun.source_account_ref == SOURCE_REF,
            IntegrationSyncRun.interface_key == "wfsProfitOrder",
            select(Work.id)
            .where(
                Work.run_id == Collection.run_id,
                Work.request_safe_params["endpoint"].astext
                == "/basicOpen/finance/settlement/profitList",
                Work.request_safe_params["store_id"].astext == store,
                Work.request_safe_params["order_lookup_count"].astext == "0",
            )
            .exists(),
            Collection.collection_status.in_(("verified", "partial")),
            Collection.finished_at.is_not(None),
            Collection.expected_total == Collection.captured_count,
            Collection.window_start <= max(days),
            Collection.window_end >= min(days),
        )
        .order_by(Collection.finished_at.desc(), Collection.id.desc())
    )
    from app.modules.integration_sync.models import IntegrationSyncRunEvent as Event

    run = IntegrationSyncRun
    proof = (
        select(run)
        .join(Event, Event.run_id == run.id)
        .where(
            run.source_account_ref == SOURCE_REF,
            run.provider == "lingxing",
            run.interface_key == "wfsProfitOrder",
            run.status == "succeeded",
            run.finished_at.is_not(None),
            Event.event_type == "offsite_verified",
            Event.safe_details["offsite_store"].astext == store,
            run.window_start < max(days) + timedelta(days=1),
            run.window_end >= min(days),
        )
    )
    batches = list(session.scalars(query))
    for row in session.scalars(proof):
        batches.append(
            SimpleNamespace(
                run_id=row.id,
                finished_at=row.finished_at,
                window_start=row.window_start.date(),
                window_end=row.window_end.date(),
                captured_count=row.records_seen,
                collection_status="verified",
            )
        )
    rows = PromotionRows()
    remaining = set(days)
    missing = set()
    result: dict[str, tuple] = {}
    seen: dict[str, date] = {}
    conflicts = set()
    for batch in sorted(batches, key=lambda b: b.finished_at, reverse=True):
        selected = {day for day in remaining if batch.window_start <= day <= batch.window_end}
        if not remaining:
            break
        if not selected:
            continue
        if batch.collection_status != "verified":
            continue
        remaining -= selected
        records = session.execute(
            PAGES,
            {
                "run": batch.run_id,
                "store": store,
                "start": batch.window_start.isoformat(),
                "end": batch.window_end.isoformat(),
            },
        ).all()
        if len(records) != batch.captured_count or len({r[0] for r in records}) != len(records):
            missing.update(selected)
            continue
        for uid, sid, platform, currency, stamp, order, msku, sku, raw in records:
            try:
                day = date.fromisoformat((stamp or "")[:10])
            except ValueError:
                missing.update(selected)
                continue
            if day not in selected:
                continue
            try:
                value = Decimal(raw or "")
            except InvalidOperation:
                missing.add(day)
                continue
            if (
                not uid
                or sid != store
                or platform != "10008"
                or currency != "USD"
                or not value.is_finite()
            ):
                missing.add(day)
                continue
            if uid in seen:
                missing.update((day, seen[uid]))
                conflicts.add(uid)
                continue
            seen[uid] = day
            if value:
                rows.captured[uid] = batch.finished_at.isoformat()
                result[uid] = (day, (order or "").strip(), (msku or "").strip(), sku, value, uid)
    rows.extend(result[k] for k in sorted(result.keys() - conflicts) if result[k][0] not in missing)
    return rows, missing | remaining


def packing(session: Session, store: str, days: set[date]) -> tuple[list[tuple], set[date]]:
    """只认实发单的独立打包费。发货明细或同批流水的其他成本不明确时不扣。"""
    from datetime import datetime, time, timedelta
    from zoneinfo import ZoneInfo

    from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds as Flow

    from ..models import FinShippingDetailItem as Item
    from ..models import FinShippingList as Shipment
    from ..order_review.rules import SHIPMENT_PREFIXES, shipment_code
    from .income import shares

    if not days:
        return [], set()
    tz = ZoneInfo("Asia/Shanghai")
    docs = {}
    pending = set()
    for s in session.scalars(
        select(Shipment).where(
            Shipment.source_account_ref == SOURCE_REF,
            Shipment.store_id == store,
            Shipment.shipping_list_status == "2",
            Shipment.delivery_at >= datetime.combine(min(days), time.min, tz),
            Shipment.delivery_at < datetime.combine(max(days) + timedelta(days=1), time.min, tz),
        )
    ):
        day = s.delivery_at.astimezone(tz).date()
        if day not in days:
            continue
        entries = s.raw_row.get("logisticsDetails") or []
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            pending.add(day)
            continue
        marked = [
            e
            for e in entries
            if isinstance(e, dict)
            and str(e.get("otherCostRemark") or "").strip() in ("打包费", "包装费")
        ]
        if not marked:
            if any(
                isinstance(e, dict)
                and any(word in str(e.get("otherCostRemark") or "") for word in ("打包", "包装"))
                for e in entries
            ):
                pending.add(day)
            continue
        if len(marked) != 1 or s.detail_synced_at is None or s.detail_synced_at < s.updated_at:
            pending.add(day)
            continue
        doc = marked[0]
        try:
            amount = Decimal(str(doc.get("otherCost")))
        except InvalidOperation:
            pending.add(day)
            continue
        if not amount.is_finite() or amount < 0 or doc.get("otherCurrency") not in {"USD", "CNY"}:
            pending.add(day)
        elif amount:
            docs[s.shipping_list_code] = (day, amount, doc["otherCurrency"])
    if not docs:
        return [], pending
    quantities: dict[str, dict[str, Decimal]] = defaultdict(dict)
    skus = {}
    rejected = set()
    for i in session.scalars(
        select(Item).where(
            Item.source_account_ref == SOURCE_REF,
            Item.store_id == store,
            Item.shipping_list_code.in_(docs),
        )
    ):
        code = i.shipping_list_code
        if not i.delivery_num or i.delivery_num < 0 or i.other_cost != 0 or not i.msku.strip():
            rejected.add(code)
            continue
        quantities[code][i.msku] = i.delivery_num
        skus[code, i.msku] = i.sku
    checked = set()
    sources = [prefix + code for prefix in SHIPMENT_PREFIXES for code in docs]
    for source, msku, other in session.execute(
        select(Flow.cost_source, Flow.msku, Flow.other_total_amount).where(
            Flow.source_account_ref == SOURCE_REF,
            Flow.store_id == store,
            Flow.is_current.is_(True),
            Flow.cost_source.in_(sources),
        )
    ):
        code = shipment_code(source)
        if other != 0:
            rejected.add(code)
        checked.add((code, msku))
    result = []
    for code, (day, total, currency) in sorted(docs.items()):
        if (
            code in rejected
            or not quantities[code]
            or any((code, m) not in checked for m in quantities[code])
        ):
            pending.add(day)
            continue
        for msku, part in shares(-total, quantities[code]).items():
            result.append((day, msku, skus[code, msku], part, currency, code))
    return result, pending
