"""WFS operations over the protected public gateway."""

from __future__ import annotations

import re
from collections.abc import Mapping
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from app.core.api import ApiError
from app.integrations.walmart.client import WriteLeaseLost

CANCEL = "wfs_inbound_shipment_cancel"
CREATE = "wfs_inbound_shipment_create"
LABEL = "wfs_shipment_label"
READ_BACK = "inbound_shipments"
OPERATIONS = frozenset({CREATE, LABEL, READ_BACK})
ACTOR_UID = "pmc-wfs-creation"


class DefinitiveRejection(Exception):
    """Walmart answered and refused: no shipment was created. ``reason`` is shown to users."""

    def __init__(self, reason: str = "", code: str = "WFS_PLATFORM_REJECTED") -> None:
        super().__init__(reason or code)
        self.reason = reason
        self.code = code


class NotSent(Exception):
    """The request provably never left the server (config, scope, ledger refusal)."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


class ResultUnknown(Exception):
    """The request may have reached Walmart; only a read-back can tell."""

    def __init__(self, code: str = "WFS_RESULT_UNKNOWN") -> None:
        super().__init__(code)
        self.code = code


# ----- body mapping (pure; unit tested) ---------------------------------------------


def gtin14(value: str | None) -> str:
    digits = re.sub(r"\D", "", value or "")
    if not 8 <= len(digits) <= 14:
        raise NotSent("WFS_GTIN_INVALID", f"GTIN 不合法：{value or '空'}")
    return digits.zfill(14)


def walmart_date(value: str) -> str:
    """Walmart wants an ISO instant with milliseconds, e.g. 2026-11-30T00:00:00.000Z."""
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def inbound_order(order_id: str, snapshot: Mapping[str, Any], allocation: Mapping[str, Any]):
    """One planned shipment (ticket) -> one Walmart inbound order; SKU lines aggregated."""
    orders = {str(o["id"]): o for o in snapshot.get("orders") or [snapshot["order"]]}
    items: dict[str, dict[str, Any]] = {}
    for box_range in allocation["ranges"]:
        order = orders.get(str(box_range["order_id"]))
        if order is None:
            raise NotSent("WFS_SNAPSHOT_ORDER_MISSING", "快照里缺少打包单信息")
        seller_sku = order.get("msku") or order["sku"]
        item = items.get(seller_sku)
        pack = int(box_range["units_per_box"])
        if item is None:
            items[seller_sku] = {
                "productId": gtin14(order.get("gtin")),
                "productType": "GTIN",
                "sku": seller_sku,
                "itemDesc": (order.get("product_name") or order["sku"])[:500],
                "itemQty": int(box_range["units"]),
                "innerPackQty": pack,
                "expectedDeliveryDate": walmart_date(snapshot["expected_delivery_at"]),
            }
        elif item["innerPackQty"] != pack:
            raise NotSent("WFS_PACK_QTY_MIXED", f"{seller_sku} 同一票里箱规不一致，请分开建票")
        else:
            item["itemQty"] += int(box_range["units"])
    # Walmart expects the number of cases after aggregation, not units per case.
    for item in items.values():
        units, pack = item["itemQty"], item["innerPackQty"]
        if pack <= 0 or units <= 0 or units % pack:
            raise NotSent("WFS_PACK_QTY_MIXED")
        item["vendorPackQty"] = units // pack
    if not items or sum(i["vendorPackQty"] for i in items.values()) != allocation["boxes"]:
        raise NotSent("ALLOCATION_PREVIEW_CHANGED")
    address = snapshot["return_address"]
    body: dict[str, Any] = {
        "inboundOrderId": str(order_id),
        "returnAddress": {
            "addressLine1": address["address_line1"],
            **({"addressLine2": address["address_line2"]} if address.get("address_line2") else {}),
            "city": address["city"],
            "stateCode": address["state_code"],
            "countryCode": address.get("country_code", "US"),
            "postalCode": address["postal_code"],
        },
        "orderItems": list(items.values()),
    }
    if snapshot.get("its"):
        body["inboundServices"] = {"inventoryTransferService": "Y"}
    return body


def load_types(cartons: int, mixed_boxes: int) -> list[dict[str, str]]:
    """Label carton split; ``mixed_boxes`` comes from WFS 店铺设置 (C1)."""
    mixed = max(0, min(mixed_boxes, cartons))
    result = []
    if cartons - mixed:
        result.append({"loadType": "SINGLE SKU", "count": str(cartons - mixed)})
    if mixed:
        result.append({"loadType": "MIXED SKUS", "count": str(mixed)})
    return result


def _records(data):
    while isinstance(data, dict):
        if "shipmentId" in data:
            return [data]
        keys = [k for k in ("payload", "shipments", "elements", "data") if k in data]
        if len(keys) != 1:
            raise ResultUnknown()
        data = data[keys[0]]
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        raise ResultUnknown()
    return data


def shipments_from(data, inbound_order_id=None):
    records = []
    seen = set()
    for row in _records(data):
        sid = row.get("shipmentId")
        if (
            not isinstance(sid, str)
            or not re.fullmatch(r"[A-Za-z0-9]{1,32}", sid)
            or sid in seen
            or (inbound_order_id and row.get("inboundOrderId") != inbound_order_id)
        ):
            raise ResultUnknown()
        seen.add(sid)
        address = row.get("shipToAddress") or {}
        if not isinstance(address, dict):
            raise ResultUnknown()
        cartons = units = 0
        for item in row.get("shipmentItems") or []:
            if not isinstance(item, dict):
                raise ResultUnknown()
            qty, pack = item.get("itemQty"), item.get("vendorPackQty")
            if type(qty) is not int or type(pack) is not int or min(qty, pack) <= 0 or qty % pack:
                cartons = 0
                break
            cartons += qty // pack
            units += qty
        status = row.get("status")
        fc = address.get("fcName") or row.get("shipNodeName")
        if any(v is not None and not isinstance(v, str) for v in (fc, status)):
            raise ResultUnknown()
        records.append(
            {
                "shipment_id": sid,
                "status": status,
                "fc": fc,
                "cartons": cartons or None,
                **({"units": units} if cartons else {}),
                "ship_to": {
                    k: address[k]
                    for k in ("addressLine1", "city", "stateCode", "postalCode")
                    if address.get(k)
                },
            }
        )
    return records


def _creation_digests(order, snapshot, allocation):
    """Allow exact historical ledger reconciliation only. Never send the old mapping."""
    from app.integrations.walmart.gateway import sha256_hex

    body = inbound_order(order, snapshot, allocation)
    request = {
        "method": "POST",
        "path": "/v3/fulfillment/inbound-shipments",
        "params": {},
        "body": body,
    }
    digests = {sha256_hex(request)}
    if "case_count_version" not in snapshot:
        # A pre-upgrade ticket may already have been sent, or still be queued.
        for item in body["orderItems"]:
            item["vendorPackQty"] = item["innerPackQty"]
        digests.add(sha256_hex(request))
    return digests


class WalmartCreationGateway:
    def __init__(self, walmart, *, store_map, clock=lambda: datetime.now(UTC), factory=None):
        self.heartbeat = None
        self.write_fence = None
        self._walmart = walmart
        self._store_map = dict(store_map)
        self._clock = clock
        self.factory = factory

    enabled = True
    reason = None

    def store_code(self, snapshot):
        sid = snapshot["order"]["store_id"]
        account = snapshot.get("source_account_ref")
        code = self._store_map.get(sid)
        if not code or not account:
            raise NotSent("WFS_STORE_NOT_MAPPED", "店铺未映射")
        if (
            list(self._store_map.values()).count(code) != 1
            or snapshot.get("gateway_store", code) != code
        ):
            raise NotSent("WFS_STORE_MAPPING_AMBIGUOUS")
        if self.factory:
            from sqlalchemy import select

            from app.modules.data_pages.models import LingxingStoreDimension as Store

            with self.factory() as session:
                accounts = set(
                    session.scalars(select(Store.source_account_ref).where(Store.store_id == sid))
                )
            if accounts != {account}:
                raise NotSent("WFS_STORE_MAPPING_AMBIGUOUS")
            if code not in self._walmart.delegated_stores:
                raise NotSent("WFS_STORE_NOT_ENABLED")
        return code

    def _actor(self, store, key):
        from app.integrations.walmart.gateway import Actor

        return Actor.system(ACTOR_UID, operations={key}, store_codes={store})

    def check(self, snapshot, action):
        key = {"cancel": CANCEL, "create": CREATE, "labels": LABEL, "reconcile": READ_BACK}[action]
        try:
            store = self.store_code(snapshot)
            if self.factory and key != READ_BACK:
                from sqlalchemy import text

                with self.factory() as session:
                    if not session.scalar(
                        text(
                            "SELECT has_table_privilege('integration_walmart_calls','INSERT') "
                            "AND has_table_privilege('integration_walmart_write_ledger','INSERT') "
                            "AND has_table_privilege('integration_walmart_write_ledger','UPDATE')"
                        )
                    ):
                        raise ValueError
            op = self._walmart.authorize(
                actor=self._actor(store, key),
                store_code=store,
                operation_key=key,
                approval_ref=None
                if key == READ_BACK
                else snapshot.get("approval_ref", "confirm:preflight"),
            )
            if not op.enabled:
                raise ValueError
            return store
        except NotSent as error:
            raise ApiError(code=error.code, status_code=409) from None
        except Exception:
            code = {
                CANCEL: "WFS_CANCEL_UNAVAILABLE",
                CREATE: "WFS_GATEWAY_UNAVAILABLE",
                READ_BACK: "WFS_READBACK_UNAVAILABLE",
                LABEL: "WFS_LABEL_UNAVAILABLE",
            }[key]
            raise ApiError(code=code, status_code=503) from None

    def validate(self, snapshot):
        if snapshot.get("order", {}).get("is_test"):
            raise ApiError(code="WFS_TEST_ORDER", status_code=409)
        self.check(snapshot, "create")
        self.check(snapshot, "reconcile")

    def _call(self, snapshot, action, key, **kw):
        store = self.check(snapshot, action)
        if key != READ_BACK and snapshot.get("order", {}).get("is_test"):
            raise NotSent("WFS_TEST_ORDER")
        if key != READ_BACK:
            if not snapshot.get("approval_ref"):
                raise NotSent("WFS_APPROVAL_REQUIRED")
            kw["approval_ref"] = snapshot["approval_ref"]
        if (
            self.factory
            and key != READ_BACK
            and (
                snapshot.get("execution_version") != 3
                or snapshot.get("gateway_store") != store
                or (snapshot.get("confirmation") or {}).get("approval_ref") != kw["approval_ref"]
            )
        ):
            raise ResultUnknown()
        if self.factory and key != READ_BACK and self.heartbeat is None:
            raise ResultUnknown()
        if self.heartbeat:
            self.heartbeat()
        if self.factory and key != READ_BACK and self.write_fence is None:
            raise ResultUnknown()
        fence = self.write_fence() if key != READ_BACK and self.write_fence else nullcontext()
        with fence as guard:
            if guard is not None:
                kw["write_guard"] = guard
            try:
                return self._walmart.call(store, key, actor=self._actor(store, key), **kw)
            except WriteLeaseLost:
                raise
            except Exception:
                raise ResultUnknown() from None

    def preview_destinations(self, snapshot, order, uid):
        """Dedicated delegated query. No creation actor, ticket, worker or write fallback."""
        from app.integrations.walmart.gateway import Actor, GatewayError

        key = "wfs_inbound_preview"
        try:
            store = self.store_code(snapshot)
            if store not in self._walmart.delegated_stores:
                raise NotSent("WFS_STORE_NOT_ENABLED")
            actor = Actor.system("pmc-wfs-preview", operations={key}, store_codes={store})
            result = self._walmart.call(
                store,
                key,
                actor=actor,
                body={
                    "header": {"headerAttributes": {"buId": "0", "martId": "0"}},
                    "payload": order,
                },
                idempotency_key="preview:" + order["inboundOrderId"],
                approval_ref=f"preview:{uid}:{order['inboundOrderId']}",
            )
        except NotSent as exc:
            raise ApiError(code=exc.code, status_code=409) from None
        except GatewayError as exc:
            if exc.code == "WALMART_WRITE_VERIFICATION_REQUIRED":
                raise ApiError(code="WFS_PREVIEW_RECEIPT_ONLY", status_code=502) from None
            if exc.status_code == 429 or "RATE_LIMIT" in exc.code:
                raise ApiError(code="WFS_PREVIEW_THROTTLED", status_code=429) from None
            raise ApiError(code="WFS_PREVIEW_UNAVAILABLE", status_code=503) from None
        except Exception:
            raise ApiError(code="WFS_PREVIEW_UNAVAILABLE", status_code=503) from None
        if result.status_code == 429:
            raise ApiError(code="WFS_PREVIEW_THROTTLED", status_code=429)
        if result.verification_required:
            raise ApiError(code="WFS_PREVIEW_RECEIPT_ONLY", status_code=502)
        if result.status_code != 200:
            raise ApiError(code="WFS_PREVIEW_FAILED", status_code=502)
        return result.data

    def unused(self, order):
        return self._walmart.ledger.status("create:" + order) is None

    def cancel_order(self, order_id, snapshot):
        return self._call(
            snapshot,
            "cancel",
            CANCEL,
            params={"inboundOrderId": order_id},
            idempotency_key="cancel:" + order_id,
        )

    def create(self, order_id, snapshot, allocation):
        if not self.unused(order_id):
            raise ResultUnknown()
        body = inbound_order(order_id, snapshot, allocation)
        result = self._call(
            snapshot, "create", CREATE, body=body, idempotency_key="create:" + order_id
        )
        if not result.ok or result.status_code == 202 or result.verification_required:
            raise ResultUnknown()
        rows = _records(result.data)
        if any(
            row.get("storeCode", self._store_map[snapshot["order"]["store_id"]])
            != self._store_map[snapshot["order"]["store_id"]]
            or row.get("storeId", snapshot["order"]["store_id"]) != snapshot["order"]["store_id"]
            for row in rows
        ):
            raise ResultUnknown()
        # Create can return only shipment IDs. Bind them via an authoritative
        # read by our original order ID before reporting any shipment as created.
        if rows and all("inboundOrderId" not in row for row in rows):
            ids = {record["shipment_id"] for record in shipments_from(rows)}
            found = self.reconcile(order_id, snapshot)
            if not found or {record["shipment_id"] for record in found} != ids:
                raise ResultUnknown()
            return found
        records = shipments_from(rows, order_id)
        if not records:
            raise ResultUnknown()
        return records

    def reconcile(self, order_id, snapshot):
        now = self._clock().astimezone(UTC)
        start = datetime.fromisoformat(
            snapshot.get("submitted_at")
            or (snapshot.get("confirmation") or {}).get("at")
            or (now - timedelta(days=29)).isoformat()
        )
        params = {
            "inboundOrderId": order_id,
            "fromCreateDate": walmart_date((start - timedelta(days=1)).isoformat()),
            "toCreateDate": walmart_date((now + timedelta(days=1)).isoformat()),
            "limit": 50,
        }
        records = []
        seen = set()
        total = None
        for _ in range(101):
            result = self._call(
                snapshot, "reconcile", READ_BACK, params={**params, "offset": len(records)}
            )
            if result.status_code == 204 and total in (None, len(records)):
                return records or None
            if not result.ok or result.status_code != 200:
                raise ResultUnknown()
            data = result.data
            more = False
            if isinstance(data, dict):
                for obj in (data, data.get("meta"), data.get("pagination"), data.get("payload")):
                    if not isinstance(obj, dict):
                        continue
                    if (
                        obj.get("nextCursor")
                        or obj.get("nextPageToken")
                        or obj.get("offset", len(records)) != len(records)
                    ):
                        raise ResultUnknown()
                    more = more or bool(
                        obj.get("hasMore") or obj.get("nextOffset") or obj.get("nextPage")
                    )
                    for k in ("total", "totalCount", "totalRecords"):
                        if k in obj:
                            if type(obj[k]) is not int or total not in (None, obj[k]):
                                raise ResultUnknown()
                            total = obj[k]
            rows = _records(data)
            if len(rows) > 50 or any(
                r.get("storeCode", self._store_map[snapshot["order"]["store_id"]])
                != self._store_map[snapshot["order"]["store_id"]]
                or r.get("storeId", snapshot["order"]["store_id"]) != snapshot["order"]["store_id"]
                for r in rows
            ):
                raise ResultUnknown()
            page = shipments_from(rows, order_id)
            for row in page:
                if row["shipment_id"] in seen:
                    raise ResultUnknown()
                seen.add(row["shipment_id"])
                records.append(row)
            if total is not None and (len(records) > total or (not page and len(records) < total)):
                raise ResultUnknown()
            if more:
                if not page or len(records) == total:
                    raise ResultUnknown()
                continue
            if len(records) == total or (total is None and len(page) < 50):
                return records or None
        raise ResultUnknown()

    def resolve(self, order, snapshot, allocation):
        from sqlalchemy import select

        from app.modules.walmart_scf.persistence import WalmartWriteLedgerEntry as Entry

        key = "create:" + order
        if self.factory:
            digests = _creation_digests(order, snapshot, allocation)
            with self.factory() as session:
                entry = session.scalar(select(Entry).where(Entry.idempotency_key == key))
                if (
                    not entry
                    or entry.request_sha256 not in digests
                    or (
                        entry.store_code,
                        entry.operation_key,
                        entry.approval_ref,
                        entry.actor_uid,
                    )
                    != (
                        self.store_code(snapshot),
                        CREATE,
                        snapshot["approval_ref"],
                        ACTOR_UID,
                    )
                ):
                    raise ResultUnknown()
        if self._walmart.ledger.status(key) in ("attempting", "unknown"):
            self._walmart.ledger.resolve(key, outcome="ok", note="verified inbound order")
        if self._walmart.ledger.status(key) != "ok":
            raise ResultUnknown()

    def label(self, shipment_id, snapshot, cartons=None):
        if type(cartons) is not int or cartons <= 0:
            raise ValueError
        body = {
            "shipmentId": shipment_id,
            "labelSize": "X4_6",
            "labelFormat": "PDF",
            "loadTypes": load_types(
                cartons, int(snapshot["creation_defaults"].get("mixed_boxes") or 0)
            ),
        }
        result = self._call(
            snapshot,
            "labels",
            LABEL,
            body=body,
            idempotency_key=f"label:{shipment_id}:{uuid4().hex[:12]}",
        )
        if (
            not result.ok
            or result.status_code != 200
            or result.verification_required
            or not isinstance(result.pdf, bytes)
        ):
            raise ValueError
        return result.pdf
