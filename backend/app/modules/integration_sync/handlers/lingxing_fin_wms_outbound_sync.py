"""结算利润 PR-2：销售出库单（wmsOrderList）同步，给非 WFS 自发货订单的尾程物流费用。

一个店、一个时间窗（按变更时间 update_at）page/page_size 翻页，
写 ods_lingxing_fin_wms_outbound_orders（当前状态，按 出库单号 upsert）。
收件人等个人信息在落原始层之前就删掉（见 lingxing_fin_sync_base.scrub_pii）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from functools import partial
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.integrations.lingxing.client import LingxingRawEnvelope
from app.integrations.lingxing.pmc_domestic_contracts import WAREHOUSE_STATEMENT_ENDPOINT
from app.modules.integration_sync.fin_shipping_catalog import FIN_WMS_OUTBOUND_SYNC_SPEC
from app.modules.integration_sync.handlers import seller_statement_cost as statement
from app.modules.integration_sync.handlers.lingxing_fin_sync_base import (
    SHANGHAI,
    FinSyncError,
    FinSyncHandlerBase,
    decimal_or_none,
    lx_datetime,
    response_list,
    response_total,
    row_hash,
    text_or_none,
    utc_now,
)
from app.modules.integration_sync.models import (
    ApiRawRequestRef,
    IntegrationSyncRun,
    RawRetentionPolicy,
)
from app.modules.settlement_profit.models import FinWmsOutboundOrder
from app.modules.settlement_profit.order_review.calc_inputs import (
    OUTBOUND_CALC_COLUMNS,
    OUTBOUND_ITEM_CALC_KEYS,
)
from app.modules.settlement_profit.order_review.recalc_scope import AffectedKeys
from app.modules.warehouse_wfs.store_discovery import WfsSettlementStore

# 明细只留计算要用的键；其余在原始层里。
_ITEM_KEYS = (
    "wod_id",
    "seller_sku",
    "sku",
    "count",
    "platform_order_no",
    "item_unit_price",
    "item_total_price",
    "currency_code",
    "apportion_freight",
    "apportion_freight_single",
    "logistics_freight_currency_code",
    "stock_cost",
    "bundle_type",
)


class FinWmsOrderPageClient(Protocol):
    def fetch_inbound_page(
        self,
        *,
        api_path: str,
        body: dict[str, Any],
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope: ...

    def fetch_fin_wms_order_page(
        self,
        *,
        store_id: str,
        page_no: int,
        page_size: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope: ...


def parse_wms_order_row(
    row: dict[str, Any], *, store_id: str, source_account_ref: str
) -> dict[str, Any] | None:
    """一行出库单 → 表字段；没有出库单号、或 sid 不是请求的店，返回 None（整页按脏数据失败）。"""
    order_no = text_or_none(row.get("wo_number"), 64)
    if order_no is None:
        return None
    # 请求按 sid_arr=[store_id] 一次一店；返回行带 sid 时必须等于请求的店（#370 复审 P1）。
    row_sid = text_or_none(row.get("sid"), 32)
    if row_sid is not None and row_sid != store_id:
        return None
    platform_orders = row.get("platform_order_no")
    if isinstance(platform_orders, list):
        platform_order_no = text_or_none(platform_orders[0], 64) if platform_orders else None
    else:
        platform_order_no = text_or_none(platform_orders, 64)
    items_raw = row.get("product_info")
    items = (
        [
            {key: item.get(key) for key in _ITEM_KEYS if key in item}
            for item in items_raw
            if isinstance(item, dict)
        ]
        if isinstance(items_raw, list)
        else []
    )
    raw = {key: value for key, value in row.items() if key != "product_info"}
    return {
        "source_account_ref": source_account_ref,
        "store_id": store_id,
        "outbound_order_no": order_no,
        "platform_order_no": platform_order_no,
        "order_status": (
            text_or_none(row.get("status_name"), 32) or text_or_none(row.get("status"), 32)
        ),
        "logistics_fee": decimal_or_none(row.get("logistics_freight")),
        "currency_code": text_or_none(row.get("logistics_freight_currency_code"), 3),
        "outbound_at": (
            lx_datetime(row.get("delivered_at")) or lx_datetime(row.get("stock_delivered_at"))
        ),
        "items": items,
        "row_hash": row_hash(row),
        "raw_row": raw,
    }


class LingxingFinWmsOutboundSyncHandler(FinSyncHandlerBase):
    spec = FIN_WMS_OUTBOUND_SYNC_SPEC
    handler_key = FIN_WMS_OUTBOUND_SYNC_SPEC.handler_key

    def _statements(
        self,
        run: IntegrationSyncRun,
        client: FinWmsOrderPageClient,
        policy: RawRetentionPolicy,
        store_id: str,
        window: statement.Window,
        max_pages: int,
    ) -> statement.Index:
        wid, start, end = window
        rows: dict[str, dict[str, Any]] = {}
        expected = None
        for page_no in range(1, max_pages + 1):
            offset = len(rows)
            body = dict(
                wids=wid,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                sub_types="3801",
                offset=offset,
                length=200,
            )
            work = self._start_work_item(
                run,
                scope_key=f"{store_id}:fbm:{wid}:{start}:{offset}",
                safe_params={"api_path": WAREHOUSE_STATEMENT_ENDPOINT, **body},
                offset=offset,
                length=200,
            )
            fetch = partial(
                client.fetch_inbound_page,
                api_path=WAREHOUSE_STATEMENT_ENDPOINT,
                body=body,
                source_account_ref=run.source_account_ref,
                run_id=str(run.id),
                work_item_id=str(work.id),
            )
            payload, ref = self._fetch_and_store(
                run, work, policy, partial(_statement_evidence, fetch)
            )
            page = response_list(payload, "data")
            total = response_total(payload, "total")
            valid = page is not None and total is not None and expected in (None, total)
            for row in page or []:
                key = statement.clean(row.get("statement_id"))
                if not key or key in rows or statement.clean(row.get("wid")) != wid:
                    valid = False
                    break
                rows[key] = row
            if (
                not valid
                or total is None
                or len(rows) > total
                or (len(rows) < total and (not page or page_no >= max_pages))
            ):
                self._fail_work(run, work, "SYNC_FIN_FBM_INCOMPLETE")
                raise FinSyncError("SYNC_FIN_FBM_INCOMPLETE")
            expected = total
            self._finish_work(run, work, ref, seen=len(page or []), written=0)
            if len(rows) == total:
                return statement.index_statements(list(rows.values()))
        raise FinSyncError("SYNC_FIN_FBM_TOO_MANY_PAGES")

    def _sync_store(
        self,
        run: IntegrationSyncRun,
        client: FinWmsOrderPageClient,
        policy: RawRetentionPolicy,
        store: WfsSettlementStore,
        start: date,
        end: date,
        page_size: int,
        max_pages: int,
    ) -> None:
        cache: dict[statement.Window, statement.Index | None] = {}
        today = self._now().astimezone(SHANGHAI).date()
        seen_total = 0
        previous_codes: set[str] = set()
        for page_no in range(1, max_pages + 1):
            work = self._start_work_item(
                run,
                scope_key=f"{store.store_id}:{start.isoformat()}:{end.isoformat()}:{page_no}",
                safe_params={
                    "sid_arr": [store.store_id],
                    "time_type": "update_at",
                    "start_date": start.isoformat(),
                    "end_date": end.isoformat(),
                    "page": page_no,
                    "page_size": page_size,
                },
                offset=(page_no - 1) * page_size,
                length=page_size,
            )
            payload, ref = self._fetch_and_store(
                run,
                work,
                policy,
                partial(
                    client.fetch_fin_wms_order_page,
                    store_id=store.store_id,
                    page_no=page_no,
                    page_size=page_size,
                    start_date=start,
                    end_date=end,
                    source_account_ref=run.source_account_ref,
                    run_id=str(run.id),
                    work_item_id=str(work.id),
                ),
            )
            rows = response_list(payload, "data")
            if rows is None:
                self._fail_work(run, work, "SYNC_FIN_WMS_RESPONSE_SHAPE")
                raise FinSyncError("SYNC_FIN_WMS_RESPONSE_SHAPE")
            values = [
                parse_wms_order_row(
                    row, store_id=store.store_id, source_account_ref=run.source_account_ref
                )
                for row in rows
            ]
            if any(value is None for value in values):
                self._fail_work(run, work, "SYNC_FIN_WMS_INVALID_ROW")
                raise FinSyncError("SYNC_FIN_WMS_INVALID_ROW")
            codes = {value["outbound_order_no"] for value in values if value is not None}
            if codes and codes == previous_codes:
                # 领星没理会 page、一直返回同一页：立刻停，不白跑到 max_pages。
                self._fail_work(run, work, "SYNC_FIN_WMS_PAGE_REPEATED")
                raise FinSyncError("SYNC_FIN_WMS_PAGE_REPEATED")
            previous_codes = codes
            total = response_total(payload, "total")
            if not rows and total is not None and seen_total < total:
                # 领星说还有，却给了空页：数据没拉齐，这页和这家店都不能记成功。
                self._fail_work(run, work, "SYNC_FIN_WMS_INCOMPLETE")
                raise FinSyncError("SYNC_FIN_WMS_INCOMPLETE")
            # 出库单仍按原分页提交。流水请求失败不能阻断物流费同步，也不能发布半页成本。
            failed = []
            for value in values:
                if value is None or (window := statement.window(value, today)) is None:
                    continue
                if window not in cache:
                    try:
                        cache[window] = self._statements(
                            run, client, policy, store.store_id, window, max_pages
                        )
                    except FinSyncError:
                        cache[window] = None
                index = cache[window]
                if index is not None:
                    statement.attach(value, window[0], index)
                else:
                    failed.append(value)
            if failed:
                _retain_previous_costs(self.session, failed)
            written = _upsert_wms_orders(
                self.session,
                [value for value in values if value is not None],
                run,
                ref,
                keys=self._page_keys,
            )
            self._finish_work(run, work, ref, seen=len(rows), written=written)
            seen_total += len(rows)
            if not rows or (total is not None and seen_total >= total):
                if None in cache.values():
                    raise FinSyncError("SYNC_FIN_FBM_INCOMPLETE")
                return
        raise FinSyncError("SYNC_FIN_WMS_TOO_MANY_PAGES")


def _statement_evidence(fetch: Callable[[], LingxingRawEnvelope]) -> LingxingRawEnvelope:
    envelope = fetch()
    payload = envelope.response_json
    rows = response_list(payload, "data")
    safe: dict[str, Any] = (
        {"code": payload.get("code"), "total": payload.get("total")}
        if isinstance(payload, dict)
        else {}
    )
    if rows is not None:
        safe["data"] = [{k: r[k] for k in statement.FIELDS if k in r} for r in rows]
    return envelope.model_copy(update={"response_json": safe})


def _retain_previous_costs(session: Session, failed: list[dict[str, Any]]) -> None:
    first = failed[0]
    old = {
        o.outbound_order_no: o
        for o in session.scalars(
            select(FinWmsOutboundOrder).where(
                FinWmsOutboundOrder.source_account_ref == first["source_account_ref"],
                FinWmsOutboundOrder.store_id == first["store_id"],
                FinWmsOutboundOrder.outbound_order_no.in_([v["outbound_order_no"] for v in failed]),
            )
        )
    }

    def identity(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [tuple(i.get(k) for k in ("wod_id", "seller_sku", "sku", "count")) for i in items]

    for value in failed:
        prev = old.get(value["outbound_order_no"])
        if (
            prev is None
            or prev.platform_order_no != value["platform_order_no"]
            or identity(prev.items) != identity(value["items"])
        ):
            continue
        for item, before in zip(value["items"], prev.items, strict=True):
            cost = before.get("seller_statement")
            if cost and cost["wid"] == statement.clean(value["raw_row"].get("wid")):
                item["seller_statement"] = cost


def _calc_view(value: Mapping[str, Any]) -> tuple[object, ...]:
    """出库单里计算读的部分：OUTBOUND_CALC_COLUMNS + items 里 _outbound_item 用到的键。"""
    items = value.get("items")
    lines = tuple(
        tuple(item.get(key) for key in OUTBOUND_ITEM_CALC_KEYS)
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict)
    )
    return (*(value.get(name) for name in OUTBOUND_CALC_COLUMNS), lines)


def note_wms_order_changes(
    session: Session, values: list[dict[str, Any]], keys: AffectedKeys
) -> None:
    """新增或计算读的部分变了的出库单：新旧两份的平台订单号都记上。

    重算修复 P0-01 / P0-02：不再比整行 row_hash（领星每天整表重写，时间等字段会变），只比
    _calc_view；自发货订单行按平台订单号找出库单，所以只记订单号，不再按 MSKU 记。
    """
    first = values[0]
    columns = [getattr(FinWmsOutboundOrder, name) for name in OUTBOUND_CALC_COLUMNS]
    existing = {
        row["outbound_order_no"]: row
        for row in session.execute(
            select(
                FinWmsOutboundOrder.outbound_order_no, FinWmsOutboundOrder.items, *columns
            ).where(
                FinWmsOutboundOrder.source_account_ref == first["source_account_ref"],
                FinWmsOutboundOrder.store_id == first["store_id"],
                FinWmsOutboundOrder.outbound_order_no.in_(
                    [value["outbound_order_no"] for value in values]
                ),
            )
        ).mappings()
    }
    for value in values:
        old = existing.get(value["outbound_order_no"])
        if old is not None and _calc_view(old) == _calc_view(value):
            continue
        orders: list[object] = [value.get("platform_order_no")]
        if old is not None:
            orders.append(old["platform_order_no"])
        keys.add(value["store_id"], orders=orders)


def _upsert_wms_orders(
    session: Session,
    values: list[dict[str, Any]],
    run: IntegrationSyncRun,
    ref: ApiRawRequestRef,
    *,
    keys: AffectedKeys | None = None,
) -> int:
    if not values:
        return 0
    # 同一页里同一张出库单出现两次（接口翻页抖动）只留最后一条，避免 ON CONFLICT 撞自己。
    unique: dict[str, dict[str, Any]] = {value["outbound_order_no"]: value for value in values}
    if keys is not None:
        note_wms_order_changes(session, list(unique.values()), keys)
    now = utc_now()
    statement = pg_insert(FinWmsOutboundOrder).values(
        [
            {
                **value,
                "source_run_id": run.id,
                "source_raw_request_ref_id": ref.id,
                "synced_at": now,
                "updated_at": now,
            }
            for value in unique.values()
        ]
    )
    excluded = statement.excluded
    keep = {"id", "source_account_ref", "store_id", "outbound_order_no", "created_at"}
    set_ = {
        column.name: excluded[column.name]
        for column in FinWmsOutboundOrder.__table__.columns
        if column.name not in keep
    }
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["source_account_ref", "store_id", "outbound_order_no"],
            set_=set_,
        )
    )
    return len(unique)
