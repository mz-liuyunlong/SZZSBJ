"""Governed syncs for the PMC WFS shipment board (PRPs/pmc-wfs-shipment-board.md §6.2 / §6.7).

Two task-center interfaces share this module:

* ``wfsShipmentList`` → 领星「查询WFS货件列表」→ ``ods_lingxing_wfs_shipments`` / ``_items``;
* ``wfsShippingList`` → 领星「查询平台仓发货单列表」→ ``ods_lingxing_shipping_lists`` /
  ``_items`` / ``_logistics``.

Rules:

* the provider only filters by creation time, so every run re-pulls the whole window (default:
  the last 366 Beijing days up to tomorrow, 200 per page) for every store;
* each page's response is stored in the RAW layer first; ODS rows are only written after every
  page succeeded and the record count equals the provider total — then one transaction upserts
  by key (shipment: account + store key + shipment ID; shipping list: account + code);
* nothing is deleted: a document created inside the window but not returned gets
  ``missing_since``; a child row that disappears from its document gets ``missing_since``;
  both clear when the row comes back. ``last_seen_at`` moves on every run that returns the row;
  ``content_changed_at`` only when ``row_hash`` changed;
* empty provider quantities stay NULL; provider Beijing times are stored as UTC;
* a record whose **key** field is unusable (shipment / shipping-list code, item without MSKU
  and GTIN, logistics numbers) fails the run; any other time / quantity / short text that
  cannot be parsed is stored as NULL, listed in ``payload_json.parse_warnings`` and counted
  in ``records_with_warnings`` — one dirty value never blocks the whole sync;
* price / fee fields are dropped from ``payload_json`` (the RAW layer keeps the response);
* one run per interface and account at a time (PostgreSQL advisory lock on a dedicated
  connection plus a live-lease check), the same as the WFS cost valuation sync.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import Connection, func, select, text
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, Settings, get_settings
from app.integrations.lingxing.client import LingxingRawEnvelope, LingxingReadonlyClient
from app.integrations.lingxing.pmc_wfs_contracts import (
    PMC_WFS_MAX_PAGE_SIZE,
    PmcWfsContractError,
    pmc_wfs_provider_code,
    pmc_wfs_records,
    pmc_wfs_response_succeeded,
    pmc_wfs_total,
    validate_pmc_wfs_window,
)
from app.integrations.lingxing.security import canonical_json, redact_json
from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager
from app.modules.integration_sync.handlers.lingxing_wfs_cost_valuation_sync import (
    StoreDirectory,
    load_store_directory,
    store_code_from_seller_name,
    window_date,
)
from app.modules.integration_sync.models import (
    ApiRawBlob,
    ApiRawRequestRef,
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunWorkItem,
    RawRetentionPolicy,
    utc_now,
)
from app.modules.integration_sync.pmc_wfs_catalog import (
    PMC_WFS_SHIPMENT_SYNC_SPEC,
    PMC_WFS_SHIPPING_LIST_SYNC_SPEC,
    PmcWfsSyncInterfaceSpec,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.pmc_wfs.lingxing_models import (
    UNMAPPED_STORE_KEY_PREFIX,
    LingxingShippingList,
    LingxingShippingListItem,
    LingxingShippingListLogistics,
    LingxingWfsShipment,
    LingxingWfsShipmentItem,
)

logger = logging.getLogger("app.integration_sync.pmc_wfs")

BEIJING = timezone(timedelta(hours=8))
ALLOWED_TRIGGERS = frozenset({"manual", "schedule", "retry", "backfill"})
# 默认窗口：北京时间今天 + 1 往前共 366 天（按创建时间整窗重拉，PRP §6.2）
DEFAULT_WINDOW_DAYS = 366
# 带价格 / 费用的字段不进 ODS 的 payload_json（原始层保留）；类型字段例外
PRICE_KEY_PARTS = ("price", "cost", "tax", "fee", "currency", "amount")
PRICE_KEY_ALLOWED = frozenset({"head_fee_type"})
DROPPED_KEYS = frozenset(
    {"shipping_first_lets", "shipping_accessories", "shipping_list_files", "goods_url"}
)
HASH_EXCLUDED_KEYS = frozenset({"goods_url", "image_url", "imageUrl", "pic_url"})
PLAUSIBLE_YEARS = (2000, 2100)
MAX_QUANTITY = 2_000_000_000

type Columns = dict[str, Any]


class PmcWfsPageClient(Protocol):
    def fetch_pmc_wfs_page(
        self,
        *,
        api_path: str,
        start_date: date,
        end_date: date,
        offset: int,
        length: int,
        page_no: int,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope: ...


class PmcWfsSyncError(RuntimeError):
    """Safe sync error without provider payloads or credentials."""


@dataclass(frozen=True, slots=True)
class PmcWfsSyncResult:
    run_id: UUID
    status: str
    error_code: str | None
    records_written: int
    records_changed: int
    records_missing: int
    # 有字段没认出来（存 NULL、行上记 parse_warnings）的单据数；不挡整批（#452 审核 P2）
    records_with_warnings: int = 0


# --------------------------------------------------------------------------- runtime
def _require_runtime(settings: Settings) -> None:
    if settings.app_env is not AppEnvironment.PRODUCTION or not settings.lingxing_enable_real_calls:
        raise PmcWfsSyncError("SYNC_PMC_WFS_RUNTIME_NOT_AUTHORIZED")


@contextmanager
def pmc_wfs_client() -> Iterator[LingxingReadonlyClient]:
    settings = get_settings()
    _require_runtime(settings)
    client = LingxingReadonlyClient(
        settings,
        token_provider=get_shared_lingxing_token_manager(settings),
        success_evaluator=pmc_wfs_response_succeeded,
    )
    try:
        yield client
    finally:
        client.close()


@contextmanager
def _provided(client: PmcWfsPageClient) -> Iterator[PmcWfsPageClient]:
    yield client


def default_window(now: datetime) -> tuple[date, date]:
    end = now.astimezone(BEIJING).date() + timedelta(days=1)
    return end - timedelta(days=DEFAULT_WINDOW_DAYS - 1), end


def window_bounds_utc(window: tuple[date, date]) -> tuple[datetime, datetime]:
    """Creation-time bounds of a Beijing date window, as UTC instants [start, end)."""
    start = datetime.combine(window[0], time.min, BEIJING).astimezone(UTC)
    end = datetime.combine(window[1] + timedelta(days=1), time.min, BEIJING).astimezone(UTC)
    return start, end


# --------------------------------------------------------------------------- parsing
def _invalid() -> PmcWfsSyncError:
    return PmcWfsSyncError("SYNC_PMC_WFS_RECORD_INVALID")


def _text(value: JsonValue, *, limit: int | None = None) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (dict, list)):
        result = canonical_json(value) if value else ""
    else:
        result = str(value).strip()
    if not result:
        return None
    if limit is not None and len(result) > limit:
        raise _invalid()
    return result


def _key_text(value: JsonValue, *, limit: int) -> str:
    return _text(value, limit=limit) or ""


def parse_quantity(value: JsonValue) -> int | None:
    """Provider quantity → int; empty stays NULL (never 0), non-integers fail the record."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool) or isinstance(value, (dict, list)):
        raise _invalid()
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise _invalid() from None
    if not number.is_finite() or number != number.to_integral_value():
        raise _invalid()
    result = int(number)
    if abs(result) > MAX_QUANTITY:
        raise _invalid()
    return result


def parse_time(value: JsonValue) -> datetime | None:
    """Provider time → aware UTC; Beijing wall-clock strings are read as +08:00.

    Accepts epoch milliseconds / seconds (number or digit string), ISO-like strings with or
    without time / offset, and ``YYYY/MM/DD``. Empty, ``0`` and all-zero dates mean "not set".
    """
    if value is None or isinstance(value, bool):
        if value is None:
            return None
        raise _invalid()
    if isinstance(value, (dict, list)):
        raise _invalid()
    if isinstance(value, (int, float)):
        raw = str(int(value)) if float(value).is_integer() else ""
        if not raw:
            raise _invalid()
    else:
        raw = str(value).strip()
    if not raw or raw in {"0", "-"} or raw.startswith("0000-00-00"):
        return None
    if raw.isdigit():
        number = int(raw)
        if number < 10**9:
            raise _invalid()
        # 领星偶尔回超大 / 异常时间戳：任何换算错误都算这个字段认不出（存 NULL + warnings），
        # 不让 OverflowError / ValueError 冒出去拖垮整批（#452 复审）
        try:
            parsed_epoch = datetime.fromtimestamp(
                number / 1000 if number >= 10**12 else number, UTC
            )
        except (OverflowError, OSError, ValueError):
            raise _invalid() from None
        return _plausible(parsed_epoch)
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        for pattern in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(raw, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        raise _invalid()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING)
    try:
        return _plausible(parsed.astimezone(UTC))
    except (OverflowError, ValueError):
        raise _invalid() from None


def _plausible(value: datetime) -> datetime:
    """业务时间只认 2000～2100 年；其外的（如 0001 年、9999 年）当作认不出。"""
    if not PLAUSIBLE_YEARS[0] <= value.year <= PLAUSIBLE_YEARS[1]:
        raise _invalid()
    return value


def _code_list(value: JsonValue) -> list[str]:
    if value is None:
        return []
    items: list[JsonValue]
    if isinstance(value, list):
        items = value
    elif isinstance(value, str):
        items = [part for part in value.replace("，", ",").split(",")]
    else:
        items = [value]
    codes: list[str] = []
    for item in items:
        code = _text(item, limit=64)
        if code is not None and code not in codes:
            codes.append(code)
    return codes


def _is_price_key(key: str) -> bool:
    lowered = key.lower()
    return key not in PRICE_KEY_ALLOWED and any(part in lowered for part in PRICE_KEY_PARTS)


def strip_sensitive(value: JsonValue) -> JsonValue:
    """Drop price / fee / image / file fields recursively (ODS payload only)."""
    if isinstance(value, dict):
        return {
            key: strip_sensitive(item)
            for key, item in value.items()
            if key not in DROPPED_KEYS and not _is_price_key(key)
        }
    if isinstance(value, list):
        return [strip_sensitive(item) for item in value]
    return value


def row_hash(value: JsonValue) -> str:
    def without_images(item: JsonValue) -> JsonValue:
        if isinstance(item, dict):
            return {
                key: without_images(child)
                for key, child in item.items()
                if key not in HASH_EXCLUDED_KEYS
            }
        if isinstance(item, list):
            return [without_images(child) for child in item]
        return item

    encoded = canonical_json(without_images(strip_sensitive(value))).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _payload(record: JsonValue) -> dict[str, object]:
    cleaned = redact_json(strip_sensitive(record))
    return cleaned if isinstance(cleaned, dict) else {"value": cleaned}


def resolve_store(
    stores: StoreDirectory, lingxing_store_id: str | None, store_name: JsonValue
) -> tuple[str | None, str]:
    """Walmart numeric store ID (or None) and its mapping status."""
    code = store_code_from_seller_name(store_name)
    store_id = stores.resolve(lingxing_store_id, code or "")
    if store_id is not None and not store_id.isdigit():
        store_id = None
    return store_id, "mapped" if store_id is not None else "unmapped"


def store_key(store_id: str | None, lingxing_store_id: str | None) -> str:
    if store_id is not None:
        return store_id
    return f"{UNMAPPED_STORE_KEY_PREFIX}{lingxing_store_id or ''}"


def _merge_rows(
    rows: list[tuple[tuple[str, ...], Columns]], qty_fields: tuple[str, ...]
) -> dict[tuple[str, ...], Columns]:
    """Same key twice in one document: quantities add up (NULL + NULL stays NULL)."""
    merged: dict[tuple[str, ...], Columns] = {}
    for key, columns in rows:
        current = merged.get(key)
        if current is None:
            merged[key] = columns
            continue
        for field in qty_fields:
            left, right = current.get(field), columns.get(field)
            current[field] = None if left is None and right is None else (left or 0) + (right or 0)
        current["payload_json"] = {
            "merged": [
                *current["payload_json"].get("merged", [current["payload_json"]]),
                columns["payload_json"],
            ]
        }
        current["row_hash"] = hashlib.sha256(
            (current["row_hash"] + columns["row_hash"]).encode("utf-8")
        ).hexdigest()
    return merged


SHIPMENT_ITEM_QTY = ("declared_qty", "shipped_qty", "received_qty", "damaged_qty")
SHIPPING_ITEM_QTY = ("shipped_qty", "applied_qty", "box_count")


def _raw_preview(value: JsonValue) -> str:
    if isinstance(value, (dict, list)):
        return type(value).__name__
    return str(value)[:64]


class _Warnings:
    """Non-key fields that could not be parsed: stored as NULL and listed on the row (#452 P2)."""

    def __init__(self) -> None:
        self.items: list[dict[str, str]] = []

    def time(self, value: JsonValue, field: str) -> datetime | None:
        try:
            return parse_time(value)
        except PmcWfsSyncError:
            self.items.append({"field": field, "raw": _raw_preview(value)})
            return None

    def quantity(self, value: JsonValue, field: str) -> int | None:
        try:
            return parse_quantity(value)
        except PmcWfsSyncError:
            self.items.append({"field": field, "raw": _raw_preview(value)})
            return None

    def text(self, value: JsonValue, field: str, limit: int) -> str | None:
        try:
            return _text(value, limit=limit)
        except PmcWfsSyncError:
            self.items.append({"field": field, "raw": _raw_preview(value)})
            return None

    def payload(self, record: JsonValue) -> dict[str, object]:
        payload = _payload(record)
        if self.items:
            payload["parse_warnings"] = list(self.items)
        return payload


def payload_has_warnings(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("parse_warnings"):
        return True
    merged = payload.get("merged")
    return isinstance(merged, list) and any(payload_has_warnings(item) for item in merged)


def parse_shipment(record: JsonValue, stores: StoreDirectory) -> tuple[Columns, dict]:
    """One WFS cargo record → (shipment columns, {(msku, gtin): item columns}).

    Key fields (cargo_code, store ID, an item without MSKU and GTIN, a non-list goods array)
    fail the whole run; other fields that cannot be parsed are stored as NULL and listed in the
    row's ``payload_json.parse_warnings``.
    """
    if not isinstance(record, dict):
        raise _invalid()
    shipment_id = _text(record.get("cargo_code"), limit=64)
    if shipment_id is None:
        raise _invalid()
    lingxing_store_id = _text(record.get("store_id"), limit=64)
    store_id, mapping = resolve_store(stores, lingxing_store_id, record.get("store_name"))
    warn = _Warnings()
    columns: Columns = {
        "store_key": store_key(store_id, lingxing_store_id),
        "store_id": store_id,
        "lingxing_store_id": lingxing_store_id,
        "store_mapping_status": mapping,
        "shipment_id": shipment_id,
        "lingxing_shipment_ref": warn.text(record.get("id"), "id", 64),
        "inbound_order_id": warn.text(record.get("in_bound_order_id"), "in_bound_order_id", 64),
        "shipment_status": warn.text(record.get("cargo_status"), "cargo_status", 64),
        "lingxing_status_code": warn.text(record.get("status"), "status", 16),
        "lingxing_status_name": _text(record.get("status_name")),
        "sync_status": warn.text(record.get("cargo_sync_status"), "cargo_sync_status", 64),
        "fc_code": warn.text(record.get("logistics_code"), "logistics_code", 64),
        "distribution_address": _text(record.get("distribution_addresses")),
        "return_address": _text(record.get("return_addresses")),
        "shipping_list_codes": _code_list(record.get("shipping_list_codes")),
        "creator": _text(record.get("creator")),
        "lx_created_at": warn.time(record.get("cargo_create_date"), "cargo_create_date"),
        "lx_updated_at": warn.time(record.get("update_date"), "update_date"),
        "to_pending_at": warn.time(record.get("to_pending_time"), "to_pending_time"),
        "to_await_at": warn.time(record.get("to_await_time"), "to_await_time"),
        "to_receive_at": warn.time(record.get("to_receive_time"), "to_receive_time"),
        "to_closed_at": warn.time(record.get("to_closed_time"), "to_closed_time"),
        "to_cancelled_at": warn.time(record.get("to_cancelled_time"), "to_cancelled_time"),
        "row_hash": row_hash(record),
    }
    columns["payload_json"] = warn.payload(record)
    goods = record.get("cargo_good_list")
    if goods is not None and not isinstance(goods, list):
        raise _invalid()
    rows: list[tuple[tuple[str, ...], Columns]] = []
    for good in goods or []:
        if not isinstance(good, dict):
            raise _invalid()
        msku = _key_text(good.get("msku"), limit=255)
        gtin = _key_text(good.get("gtin"), limit=64)
        if not msku and not gtin:
            raise _invalid()
        damaged = good.get("dameged_qty", good.get("damaged_qty"))
        item_warn = _Warnings()
        item: Columns = {
            "store_id": store_id,
            "lingxing_store_id": lingxing_store_id,
            "store_mapping_status": mapping,
            "shipment_id": shipment_id,
            "msku": msku,
            "gtin": gtin,
            "local_sku": _text(good.get("sku")),
            "product_name": _text(good.get("product_name")),
            "declared_qty": item_warn.quantity(good.get("declare_num"), "declare_num"),
            "shipped_qty": item_warn.quantity(good.get("shipments_num"), "shipments_num"),
            "received_qty": item_warn.quantity(good.get("received_num"), "received_num"),
            "damaged_qty": item_warn.quantity(damaged, "dameged_qty"),
            "row_hash": row_hash(good),
        }
        item["payload_json"] = item_warn.payload(good)
        rows.append(((msku, gtin), item))
    return columns, _merge_rows(rows, SHIPMENT_ITEM_QTY)


def parse_shipping_list(record: JsonValue, stores: StoreDirectory) -> tuple[Columns, dict, dict]:
    """One shipping-list record → (header, {(cargo, lx store, msku, sku): item}, logistics).

    Key fields (shipping_code, item cargo / MSKU / SKU, logistics numbers, non-list arrays) fail
    the whole run; other fields that cannot be parsed are stored as NULL with ``parse_warnings``.
    """
    if not isinstance(record, dict):
        raise _invalid()
    code = _text(record.get("shipping_code"), limit=64)
    if code is None:
        raise _invalid()
    goods = record.get("shipping_goods")
    logistics = record.get("shipping_logistics")
    if (goods is not None and not isinstance(goods, list)) or (
        logistics is not None and not isinstance(logistics, list)
    ):
        raise _invalid()
    item_rows: list[tuple[tuple[str, ...], Columns]] = []
    cargo_codes: list[str] = []
    for good in goods or []:
        if not isinstance(good, dict):
            raise _invalid()
        cargo_code = _key_text(good.get("cargo_code"), limit=64)
        if cargo_code and cargo_code not in cargo_codes:
            cargo_codes.append(cargo_code)
        item_warn = _Warnings()
        lingxing_store_id = item_warn.text(good.get("store_id"), "store_id", 64)
        store_id, mapping = resolve_store(stores, lingxing_store_id, good.get("store_name"))
        msku = _key_text(good.get("msku"), limit=255)
        local_sku = _key_text(good.get("sku"), limit=255)
        item: Columns = {
            "shipping_list_code": code,
            "cargo_code": cargo_code,
            "lingxing_store_key": lingxing_store_id or "",
            "store_id": store_id,
            "lingxing_store_id": lingxing_store_id,
            "store_mapping_status": mapping,
            "msku": msku,
            "local_sku": local_sku,
            "gtin": _text(good.get("gtin")),
            "product_name": _text(good.get("product_name")),
            "shipped_qty": item_warn.quantity(good.get("shipments_num"), "shipments_num"),
            "applied_qty": item_warn.quantity(good.get("apply_num"), "apply_num"),
            "box_count": item_warn.quantity(good.get("box_num"), "box_num"),
            "quantity_in_case": item_warn.quantity(
                good.get("quantity_in_case"), "quantity_in_case"
            ),
            "row_hash": row_hash(good),
        }
        item["payload_json"] = item_warn.payload(good)
        # 键带上领星店铺 ID（#452 复审）：同一发货单里两个店铺的同一 MSKU 不能并成一行、
        # 数量算到第一个店上；用领星 ID 而不是沃尔玛店铺号，店铺后来映射上也不换行
        item_rows.append(((cargo_code, lingxing_store_id or "", msku, local_sku), item))
    logistics_rows: dict[tuple[str, ...], Columns] = {}
    for entry in logistics or []:
        if not isinstance(entry, dict):
            raise _invalid()
        number = _key_text(entry.get("logistics_number"), limit=128)
        tracking = _key_text(entry.get("tracking_number"), limit=128)
        if not number and not tracking:
            continue
        logistics_rows[(number, tracking)] = {
            "shipping_list_code": code,
            "logistics_number": number,
            "tracking_number": tracking,
            "row_hash": row_hash({"logistics_number": number, "tracking_number": tracking}),
        }
    actual_due = record.get("actual_due_time", record.get("actual_due_ime"))
    warn = _Warnings()
    header: Columns = {
        "shipping_list_code": code,
        "shipping_status": warn.text(record.get("shipping_status"), "shipping_status", 64),
        "logistics_status": _text(record.get("order_logistics_status")),
        "logistics_provider_id": warn.text(
            record.get("logistics_provider_id"), "logistics_provider_id", 64
        ),
        "logistics_channel_id": warn.text(
            record.get("logistics_channel_id"), "logistics_channel_id", 64
        ),
        "logistics_center_code": warn.text(record.get("logistics_code"), "logistics_code", 64),
        "warehouse_id": warn.text(record.get("warehouse_id"), "warehouse_id", 64),
        "head_fee_type": warn.text(record.get("head_fee_type"), "head_fee_type", 64),
        "creator": _text(record.get("creator")),
        "principal_user_name": _text(record.get("principal_user_name")),
        "remark": _text(record.get("shipping_remark")),
        "cargo_codes": cargo_codes,
        "lx_created_at": warn.time(record.get("gmt_create"), "gmt_create"),
        "delivery_at": warn.time(record.get("delivery_time"), "delivery_time"),
        "actual_delivery_at": warn.time(record.get("actual_delivery_time"), "actual_delivery_time"),
        "sail_at": warn.time(record.get("sail_time"), "sail_time"),
        "expected_arrival_at": warn.time(
            record.get("expected_arrival_time"), "expected_arrival_time"
        ),
        "arrival_at": warn.time(record.get("arrival_time"), "arrival_time"),
        "actual_due_at": warn.time(actual_due, "actual_due_time"),
        "row_hash": row_hash(record),
    }
    header["payload_json"] = warn.payload(record)
    return header, _merge_rows(item_rows, SHIPPING_ITEM_QTY), logistics_rows


@dataclass(slots=True)
class _Parsed:
    raw_ref_id: UUID
    header: Columns
    children: tuple[dict, ...]


def _parsed_has_warnings(item: _Parsed) -> bool:
    if payload_has_warnings(item.header.get("payload_json")):
        return True
    return any(
        payload_has_warnings(child.get("payload_json"))
        for children in item.children
        for child in children.values()
    )


def advisory_lock_key(interface_key: str, source_account_ref: str) -> int:
    digest = hashlib.sha256(f"pmc_wfs|{interface_key}|{source_account_ref}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


# --------------------------------------------------------------------------- handler
class LingxingPmcWfsSyncHandler:
    spec: PmcWfsSyncInterfaceSpec
    handler_key: str

    def __init__(
        self,
        session: Session,
        *,
        client: PmcWfsPageClient | None = None,
        settings: Settings | None = None,
        heartbeat: Callable[[], None] | None = None,
        commit_guard: Callable[[], None] | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)
        self._client = client
        self.settings = settings or get_settings()
        self.heartbeat = heartbeat or (lambda: None)
        # 执行层的租约围栏（#452 刘云龙 P2-2）：在写 ODS 的同一事务里锁住并续租本批次的租约行，
        # 租约已被回收（行不存在）或已过期（#452 复审：过期但还没被清理也算）就抛错、整批回滚，
        # 不提交任何 ODS 数据；heartbeat 同样不续过期的租约
        self._commit_guard = commit_guard or (lambda: None)
        self._now = now
        self._lock_connection: Connection | None = None

    # ------------------------------------------------------------------ entry
    def execute(self, run: IntegrationSyncRun, interface: IntegrationInterface) -> PmcWfsSyncResult:
        try:
            config, policy, window = self._preflight(run, interface)
        except PmcWfsSyncError as error:
            return self._fail(run, None, str(error))
        page_size = config.page_size or self.spec.default_page_size
        max_pages = config.max_pages or self.spec.default_max_pages
        if not 1 <= page_size <= PMC_WFS_MAX_PAGE_SIZE or max_pages < 1:
            return self._fail(run, None, "SYNC_PMC_WFS_PAGINATION_INVALID")
        if self._other_run_active(run):
            return self._fail(run, None, "SYNC_PMC_WFS_CONCURRENT_RUN")
        if not self._acquire_lock(run.source_account_ref):
            return self._fail(run, None, "SYNC_PMC_WFS_CONCURRENT_RUN")
        try:
            if self._client is None:
                try:
                    _require_runtime(self.settings)
                except PmcWfsSyncError as error:
                    return self._fail(run, None, str(error))
            if run.status != "running":
                run.status = "running"
                run.started_at = run.started_at or utc_now()
                self.session.commit()
            stores = load_store_directory(self.session, run.source_account_ref)
            context = _provided(self._client) if self._client is not None else pmc_wfs_client()
            with context as client:
                return self._pull(run, client, policy, window, page_size, max_pages, stores)
        finally:
            self._release_lock(run.source_account_ref)

    def _preflight(
        self, run: IntegrationSyncRun, interface: IntegrationInterface
    ) -> tuple[IntegrationSyncConfig, RawRetentionPolicy, tuple[date, date]]:
        if (
            run.provider != "lingxing"
            or run.interface_key != self.spec.interface_key
            or interface.handler_key != self.spec.handler_key
            or interface.endpoint_path != self.spec.endpoint_path
            or not interface.outbound_enabled
            or run.trigger_type not in ALLOWED_TRIGGERS
            or run.config_id is None
        ):
            raise PmcWfsSyncError("SYNC_PMC_WFS_EXECUTION_NOT_AUTHORIZED")
        config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))
        if config is None or not config.is_enabled:
            raise PmcWfsSyncError("SYNC_PMC_WFS_CONFIG_DISABLED")
        policy = self.repository.get_retention_policy(self.spec.retention_policy_key)
        if policy is None:
            raise PmcWfsSyncError("SYNC_PMC_WFS_RETENTION_POLICY_MISSING")
        if run.window_start is None and run.window_end is None:
            window = default_window(self._now())
        elif run.window_start is None or run.window_end is None:
            raise PmcWfsSyncError("SYNC_PMC_WFS_WINDOW_INVALID")
        else:
            window = (window_date(run.window_start), window_date(run.window_end))
        try:
            validate_pmc_wfs_window(*window)
        except PmcWfsContractError:
            raise PmcWfsSyncError("SYNC_PMC_WFS_WINDOW_INVALID") from None
        return config, policy, window

    # ------------------------------------------------------------- locking
    def _other_run_active(self, run: IntegrationSyncRun) -> bool:
        """Only a running run with a live lease counts (expired ones are failed upstream)."""
        other = self.session.scalar(
            select(func.count())
            .select_from(IntegrationSyncRun)
            .join(IntegrationSyncLock, IntegrationSyncLock.run_id == IntegrationSyncRun.id)
            .where(
                IntegrationSyncRun.provider == run.provider,
                IntegrationSyncRun.interface_key == self.spec.interface_key,
                IntegrationSyncRun.source_account_ref == run.source_account_ref,
                IntegrationSyncRun.status == "running",
                IntegrationSyncRun.id != run.id,
                IntegrationSyncLock.expires_at > utc_now(),
            )
        )
        return bool(other)

    def _acquire_lock(self, source_account_ref: str) -> bool:
        if self.session.get_bind().dialect.name != "postgresql":
            return True
        connection = (
            self.session.get_bind().connect().execution_options(isolation_level="AUTOCOMMIT")
        )
        try:
            acquired = bool(
                connection.scalar(
                    text("SELECT pg_try_advisory_lock(:key)"),
                    {"key": advisory_lock_key(self.spec.interface_key, source_account_ref)},
                )
            )
        except Exception:
            connection.close()
            raise
        if not acquired:
            connection.close()
            return False
        self._lock_connection = connection
        return True

    def _release_lock(self, source_account_ref: str) -> None:
        connection = self._lock_connection
        self._lock_connection = None
        if connection is None:
            return
        try:
            connection.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": advisory_lock_key(self.spec.interface_key, source_account_ref)},
            )
        except Exception:
            logger.warning("pmc_wfs_unlock_failed")
            connection.invalidate()
        finally:
            connection.close()

    # ------------------------------------------------------------------ pull
    def _pull(
        self,
        run: IntegrationSyncRun,
        client: PmcWfsPageClient,
        policy: RawRetentionPolicy,
        window: tuple[date, date],
        page_size: int,
        max_pages: int,
        stores: StoreDirectory,
    ) -> PmcWfsSyncResult:
        offset = 0
        expected_total: int | None = None
        parsed: list[_Parsed] = []
        for page_no in range(1, max_pages + 1):
            if not self._beat():
                return self._recover_and_fail(run.id, "SYNC_PMC_WFS_LEASE_LOST")
            work = self._start_work_item(run, page_no, offset, page_size, window)
            try:
                envelope = client.fetch_pmc_wfs_page(
                    api_path=self.spec.endpoint_path,
                    start_date=window[0],
                    end_date=window[1],
                    offset=offset,
                    length=page_size,
                    page_no=page_no,
                    source_account_ref=run.source_account_ref,
                    run_id=str(run.id),
                    work_item_id=str(work.id),
                )
            except Exception:
                self.session.rollback()
                return self._fail(run, work, "SYNC_PMC_WFS_TRANSPORT_FAILED")
            raw_ref = None
            if envelope.response_json is not None:
                raw_ref = self._persist_raw(run, work, policy, envelope)
            if not envelope.is_success or envelope.response_json is None or raw_ref is None:
                return self._fail(run, work, envelope.error_code or "SYNC_PMC_WFS_RESPONSE_FAILED")
            records = pmc_wfs_records(envelope.response_json)
            total = pmc_wfs_total(envelope.response_json)
            if records is None or total is None:
                return self._fail(run, work, "SYNC_PMC_WFS_RESPONSE_SHAPE_INVALID")
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                return self._fail(run, work, "SYNC_PMC_WFS_TOTAL_CHANGED")
            if len(records) > page_size or offset + len(records) > expected_total:
                return self._fail(run, work, "SYNC_PMC_WFS_TOTAL_MISMATCH")
            if not records and offset < expected_total:
                return self._fail(run, work, "SYNC_PMC_WFS_INCOMPLETE_PAGE")
            if records and len(records) < page_size and offset + len(records) < expected_total:
                return self._fail(run, work, "SYNC_PMC_WFS_INCOMPLETE_PAGE")
            try:
                parsed.extend(self._parse(raw_ref.id, record, stores) for record in records)
            except PmcWfsSyncError as error:
                return self._fail(run, work, str(error))
            work.status = "succeeded"
            work.finished_at = utc_now()
            run.work_items_succeeded += 1
            self.session.commit()
            offset += len(records)
            if offset >= expected_total:
                # #452 刘云龙 P2-1：条数等于 total 还不够，翻页时领星数据挪位会让同一张单出现两次、
                # 另一张没拉到。按业务键去重后少于 total → 整批失败，不写 ODS、不标 missing_since
                unique = len({self._record_key(item) for item in parsed})
                if unique != expected_total:
                    logger.warning(
                        "pmc_wfs_duplicate_records run_id=%s interface=%s total=%s unique=%s",
                        run.id,
                        self.spec.interface_key,
                        expected_total,
                        unique,
                    )
                    return self._fail(run, None, "SYNC_PMC_WFS_DUPLICATE_RECORDS")
                if not self._beat():
                    return self._recover_and_fail(run.id, "SYNC_PMC_WFS_LEASE_LOST")
                return self._apply(run, window, parsed)
        return self._fail(run, None, "SYNC_PMC_WFS_MAX_PAGES_REACHED")

    def _beat(self) -> bool:
        """续租；租约已过期或已被回收（执行层拒绝续租）→ False，调用方整批失败、不写。"""
        try:
            self.heartbeat()
        except Exception:
            self.session.rollback()
            logger.warning("pmc_wfs_lease_lost_on_heartbeat")
            return False
        return True

    def _parse(self, raw_ref_id: UUID, record: JsonValue, stores: StoreDirectory) -> _Parsed:
        raise NotImplementedError

    def _record_key(self, item: _Parsed) -> tuple[str, ...]:
        raise NotImplementedError

    def _start_work_item(
        self,
        run: IntegrationSyncRun,
        page_no: int,
        offset: int,
        length: int,
        window: tuple[date, date],
    ) -> IntegrationSyncRunWorkItem:
        work = IntegrationSyncRunWorkItem(
            id=uuid4(),
            run_id=run.id,
            ordinal=page_no,
            request_kind="offset_page",
            status="running",
            attempt_count=0,
            offset_value=offset,
            length_value=length,
            request_safe_params={
                "offset": offset,
                "length": length,
                "start_time": window[0].isoformat(),
                "end_time": window[1].isoformat(),
            },
            started_at=utc_now(),
        )
        self.repository.add_work_items([work])
        run.work_items_total += 1
        self.session.commit()
        return work

    def _persist_raw(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        policy: RawRetentionPolicy,
        envelope: LingxingRawEnvelope,
    ) -> ApiRawRequestRef:
        payload = redact_json(envelope.response_json)
        encoded = canonical_json(payload).encode("utf-8")
        response_hash = hashlib.sha256(encoded).hexdigest()
        blob = self.repository.find_blob_by_hash(response_hash)
        if blob is None:
            blob = self.repository.add_raw_blob(
                ApiRawBlob(
                    id=uuid4(),
                    response_hash=response_hash,
                    payload_json=payload,
                    payload_bytes=len(encoded),
                    content_type="application/json",
                    storage_mode="database",
                    retention_policy_id=policy.id,
                    received_at=envelope.pulled_at,
                )
            )
        records = pmc_wfs_records(payload)
        count = len(records) if records is not None else None
        ref = self.repository.add_raw_request_ref(
            ApiRawRequestRef(
                id=uuid4(),
                run_id=run.id,
                work_item_id=work.id,
                raw_blob_id=blob.id,
                request_kind="offset_page",
                attempt_no=envelope.attempt_no,
                request_safe_params=work.request_safe_params,
                http_status=envelope.response_code,
                provider_code=pmc_wfs_provider_code(payload),
                is_success=envelope.is_success,
                response_count=count,
                requested_at=work.started_at or envelope.pulled_at,
                received_at=envelope.pulled_at,
            )
        )
        work.attempt_count = envelope.attempt_no
        work.response_count = count
        run.records_seen += count or 0
        self.session.commit()
        return ref

    # ----------------------------------------------------------------- apply
    def _apply(
        self, run: IntegrationSyncRun, window: tuple[date, date], parsed: list[_Parsed]
    ) -> PmcWfsSyncResult:
        run_id = run.id
        now = utc_now()
        warned = sum(1 for item in parsed if _parsed_has_warnings(item))
        try:
            written, changed, missing = self._upsert(run, window, parsed, now)
        except Exception:
            self.session.rollback()
            logger.exception("pmc_wfs_apply_failed run_id=%s", run_id)
            return self._recover_and_fail(run_id, "SYNC_PMC_WFS_APPLY_FAILED")
        try:
            self._commit_guard()
        except Exception:
            self.session.rollback()
            logger.warning("pmc_wfs_lease_lost_before_commit run_id=%s", run_id)
            return self._recover_and_fail(run_id, "SYNC_PMC_WFS_LEASE_LOST")
        try:
            run.status = "succeeded"
            run.records_written += written
            run.finished_at = utc_now()
            self.session.commit()
        except Exception:
            self.session.rollback()
            logger.exception("pmc_wfs_apply_failed run_id=%s", run_id)
            return self._recover_and_fail(run_id, "SYNC_PMC_WFS_APPLY_FAILED")
        logger.info(
            "pmc_wfs_sync_succeeded run_id=%s interface=%s written=%s changed=%s missing=%s "
            "records_with_warnings=%s",
            run_id,
            self.spec.interface_key,
            written,
            changed,
            missing,
            warned,
        )
        return PmcWfsSyncResult(
            run_id=run_id,
            status="succeeded",
            error_code=None,
            records_written=written,
            records_changed=changed,
            records_missing=missing,
            records_with_warnings=warned,
        )

    def _upsert(
        self,
        run: IntegrationSyncRun,
        window: tuple[date, date],
        parsed: list[_Parsed],
        now: datetime,
    ) -> tuple[int, int, int]:
        raise NotImplementedError

    @staticmethod
    def _touch(row: Any, columns: Columns, now: datetime, *, is_new: bool) -> bool:
        """Copy columns onto a row; returns True when the content (row hash) changed."""
        changed = is_new or row.row_hash != columns["row_hash"]
        for name, value in columns.items():
            setattr(row, name, value)
        if is_new:
            row.first_seen_at = now
        if changed:
            row.content_changed_at = now
        row.last_seen_at = now
        row.missing_since = None
        return changed

    def _sync_children(
        self,
        model: type[Any],
        parent_field: str,
        parent_id: UUID,
        existing: dict[tuple[str, ...], Any],
        incoming: dict[tuple[str, ...], Columns],
        account: str,
        now: datetime,
    ) -> None:
        for key, columns in incoming.items():
            row = existing.pop(key, None)
            is_new = row is None
            if row is None:
                row = model(id=uuid4(), **{parent_field: parent_id})
                row.source_account_ref = account
                self.session.add(row)
            self._touch(row, columns, now, is_new=is_new)
        for row in existing.values():
            if row.missing_since is None:
                row.missing_since = now

    def _mark_missing(
        self,
        model: type[Any],
        seen: set[UUID],
        account: str,
        window: tuple[date, date],
        now: datetime,
    ) -> int:
        start, end = window_bounds_utc(window)
        rows = self.session.scalars(
            select(model).where(
                model.source_account_ref == account,
                model.lx_created_at >= start,
                model.lx_created_at < end,
                model.missing_since.is_(None),
            )
        ).all()
        count = 0
        for row in rows:
            if row.id not in seen:
                row.missing_since = now
                count += 1
        return count

    # --------------------------------------------------------------- failure
    def _recover_and_fail(self, run_id: UUID, error_code: str) -> PmcWfsSyncResult:
        run = self.repository.get_run_for_update(run_id)
        if run is None:
            raise PmcWfsSyncError("SYNC_PMC_WFS_RUN_MISSING")
        return self._fail(run, None, error_code)

    def _fail(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem | None,
        error_code: str,
    ) -> PmcWfsSyncResult:
        now = utc_now()
        if work is not None and work.status == "running":
            work.status = "failed"
            work.error_code = error_code
            work.finished_at = now
            run.work_items_failed += 1
        run.status = "failed"
        run.error_code = error_code
        run.finished_at = now
        self.session.commit()
        logger.warning(
            "pmc_wfs_sync_failed run_id=%s interface=%s code=%s",
            run.id,
            self.spec.interface_key,
            error_code,
        )
        return PmcWfsSyncResult(
            run_id=run.id,
            status="failed",
            error_code=error_code,
            records_written=0,
            records_changed=0,
            records_missing=0,
        )


class LingxingWfsShipmentListSyncHandler(LingxingPmcWfsSyncHandler):
    spec = PMC_WFS_SHIPMENT_SYNC_SPEC
    handler_key = PMC_WFS_SHIPMENT_SYNC_SPEC.handler_key

    def _parse(self, raw_ref_id: UUID, record: JsonValue, stores: StoreDirectory) -> _Parsed:
        header, items = parse_shipment(record, stores)
        return _Parsed(raw_ref_id=raw_ref_id, header=header, children=(items,))

    def _record_key(self, item: _Parsed) -> tuple[str, ...]:
        return (item.header["store_key"], item.header["shipment_id"])

    def _upsert(
        self,
        run: IntegrationSyncRun,
        window: tuple[date, date],
        parsed: list[_Parsed],
        now: datetime,
    ) -> tuple[int, int, int]:
        account = run.source_account_ref
        # 重复记录在 _pull 里已判失败（P2-1），这里按键建表只是防御
        latest: dict[tuple[str, str], _Parsed] = {}
        for item in parsed:
            latest[(item.header["store_key"], item.header["shipment_id"])] = item
        shipment_ids = sorted({key[1] for key in latest})
        existing_rows: list[LingxingWfsShipment] = []
        for start in range(0, len(shipment_ids), 500):
            existing_rows.extend(
                self.session.scalars(
                    select(LingxingWfsShipment).where(
                        LingxingWfsShipment.source_account_ref == account,
                        LingxingWfsShipment.shipment_id.in_(shipment_ids[start : start + 500]),
                    )
                ).all()
            )
        by_key = {(row.store_key, row.shipment_id): row for row in existing_rows}
        by_lingxing = {
            (row.lingxing_store_id, row.shipment_id): row
            for row in existing_rows
            if row.lingxing_store_id is not None
        }
        items_by_parent: dict[UUID, dict[tuple[str, ...], LingxingWfsShipmentItem]] = {}
        parent_ids = [row.id for row in existing_rows]
        for start in range(0, len(parent_ids), 500):
            for child in self.session.scalars(
                select(LingxingWfsShipmentItem).where(
                    LingxingWfsShipmentItem.shipment_ref_id.in_(parent_ids[start : start + 500])
                )
            ).all():
                items_by_parent.setdefault(child.shipment_ref_id, {})[(child.msku, child.gtin)] = (
                    child
                )
        seen: set[UUID] = set()
        written = changed = 0
        for (key_store, shipment_id), item in latest.items():
            header = item.header
            row = by_key.get((key_store, shipment_id))
            if row is None and header["lingxing_store_id"] is not None:
                # 店铺映射变了（未映射 → 已映射或反过来）：同一领星店铺的同一货件改键，不新开一行
                candidate = by_lingxing.get((header["lingxing_store_id"], shipment_id))
                if candidate is not None and candidate.id not in seen:
                    row = candidate
            is_new = row is None
            if row is None:
                row = LingxingWfsShipment(id=uuid4(), source_account_ref=account)
                self.session.add(row)
            if self._touch(
                row,
                {**header, "last_run_id": run.id, "raw_request_ref_id": item.raw_ref_id},
                now,
                is_new=is_new,
            ):
                changed += 1
            self.session.flush()
            seen.add(row.id)
            written += 1
            self._sync_children(
                LingxingWfsShipmentItem,
                "shipment_ref_id",
                row.id,
                items_by_parent.get(row.id, {}),
                item.children[0],
                account,
                now,
            )
        self.session.flush()
        missing = self._mark_missing(LingxingWfsShipment, seen, account, window, now)
        return written, changed, missing


class LingxingWfsShippingListSyncHandler(LingxingPmcWfsSyncHandler):
    spec = PMC_WFS_SHIPPING_LIST_SYNC_SPEC
    handler_key = PMC_WFS_SHIPPING_LIST_SYNC_SPEC.handler_key

    def _parse(self, raw_ref_id: UUID, record: JsonValue, stores: StoreDirectory) -> _Parsed:
        header, items, logistics = parse_shipping_list(record, stores)
        return _Parsed(raw_ref_id=raw_ref_id, header=header, children=(items, logistics))

    def _record_key(self, item: _Parsed) -> tuple[str, ...]:
        return (item.header["shipping_list_code"],)

    def _upsert(
        self,
        run: IntegrationSyncRun,
        window: tuple[date, date],
        parsed: list[_Parsed],
        now: datetime,
    ) -> tuple[int, int, int]:
        account = run.source_account_ref
        latest = {item.header["shipping_list_code"]: item for item in parsed}
        codes = sorted(latest)
        existing: dict[str, LingxingShippingList] = {}
        for start in range(0, len(codes), 500):
            for row in self.session.scalars(
                select(LingxingShippingList).where(
                    LingxingShippingList.source_account_ref == account,
                    LingxingShippingList.shipping_list_code.in_(codes[start : start + 500]),
                )
            ).all():
                existing[row.shipping_list_code] = row
        parent_ids = [row.id for row in existing.values()]
        items_by_parent: dict[UUID, dict[tuple[str, ...], LingxingShippingListItem]] = {}
        logistics_by_parent: dict[UUID, dict[tuple[str, ...], LingxingShippingListLogistics]] = {}
        for start in range(0, len(parent_ids), 500):
            chunk = parent_ids[start : start + 500]
            for child in self.session.scalars(
                select(LingxingShippingListItem).where(
                    LingxingShippingListItem.shipping_list_ref_id.in_(chunk)
                )
            ).all():
                items_by_parent.setdefault(child.shipping_list_ref_id, {})[
                    (child.cargo_code, child.lingxing_store_key, child.msku, child.local_sku)
                ] = child
            for entry in self.session.scalars(
                select(LingxingShippingListLogistics).where(
                    LingxingShippingListLogistics.shipping_list_ref_id.in_(chunk)
                )
            ).all():
                logistics_by_parent.setdefault(entry.shipping_list_ref_id, {})[
                    (entry.logistics_number, entry.tracking_number)
                ] = entry
        seen: set[UUID] = set()
        written = changed = 0
        for code, item in latest.items():
            row = existing.get(code)
            is_new = row is None
            if row is None:
                row = LingxingShippingList(id=uuid4(), source_account_ref=account)
                self.session.add(row)
            if self._touch(
                row,
                {**item.header, "last_run_id": run.id, "raw_request_ref_id": item.raw_ref_id},
                now,
                is_new=is_new,
            ):
                changed += 1
            self.session.flush()
            seen.add(row.id)
            written += 1
            self._sync_children(
                LingxingShippingListItem,
                "shipping_list_ref_id",
                row.id,
                items_by_parent.get(row.id, {}),
                item.children[0],
                account,
                now,
            )
            self._sync_children(
                LingxingShippingListLogistics,
                "shipping_list_ref_id",
                row.id,
                logistics_by_parent.get(row.id, {}),
                item.children[1],
                account,
                now,
            )
        self.session.flush()
        missing = self._mark_missing(LingxingShippingList, seen, account, window, now)
        return written, changed, missing


PMC_WFS_HANDLERS: dict[str, type[LingxingPmcWfsSyncHandler]] = {
    PMC_WFS_SHIPMENT_SYNC_SPEC.interface_key: LingxingWfsShipmentListSyncHandler,
    PMC_WFS_SHIPPING_LIST_SYNC_SPEC.interface_key: LingxingWfsShippingListSyncHandler,
}
