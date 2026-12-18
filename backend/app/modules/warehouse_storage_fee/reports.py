"""Read-only, per-store Walmart report adapters. Never accept a client report ID."""

import csv
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.integrations.walmart.gateway import Actor, GatewayError, WalmartGateway
from app.integrations.walmart.pagination import PageContract
from app.modules.warehouse_storage_fee.preview import (
    HEADERS,
    MAX_BYTES,
    SOURCE,
    _period,
    validate_snapshot,
)

Record = dict[str, Any]


def records(raw: bytes) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        if (
            len(members) != 1
            or not members[0].filename.lower().endswith(".csv")
            or members[0].file_size > MAX_BYTES
        ):
            raise ValueError("unexpected archive")
        with archive.open(members[0]) as stream:
            content = stream.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ValueError("oversize")
    reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    names = [s.strip() for s in next(reader, [])]
    if not names or not all(names) or len(set(names)) != len(names):
        raise ValueError("invalid columns")
    return [dict(zip(names, row, strict=True)) for row in reader if row]


def ready(payload: Any, typ: str) -> list[Record]:
    if isinstance(payload, dict):
        for key in (
            "requests",
            "reportRequests",
            "requestList",
            "reports",
            "reportRequest",
            "payload",
            "data",
        ):
            if key in payload:
                return ready(payload[key], typ)
        if "requestId" in payload:
            payload = [payload]
    if not isinstance(payload, list) or not all(isinstance(r, dict) for r in payload):
        raise ValueError("unknown report response")
    matches = [
        r
        for r in payload
        if r.get("reportType") == typ
        and r.get("requestStatus") == "READY"
        and isinstance(r.get("requestId"), str)
        and r["requestId"]
    ]
    return sorted(matches, key=lambda r: str(r.get("requestSubmissionDate") or ""), reverse=True)


def month_of(meta: Record) -> str:
    # Never infer the billing month from the report submission date.
    period = meta.get("requestBody") or meta.get("reportRequestBody") or meta
    if isinstance(period, str):
        period = json.loads(period)
    if not isinstance(period, dict):
        raise ValueError("missing period")
    start = str(period.get("dataStartTime", ""))
    end = str(period.get("dataEndTime", ""))
    first, last, _ = _period(start[:7])
    if (
        not re.fullmatch(first + r"(?:T00:00:00(?:[.]0+)?Z)?", start)
        or not re.fullmatch(last + r"(?:T23:59:59(?:[.]9+|[.]0+)?Z)?", end)
        or last >= datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    ):
        raise ValueError("not a closed month")
    return first[:7]


def storage(store: str, month: str, rows: list[dict[str, str]]) -> Record:
    start, end, _ = _period(month)
    output = []
    for row in rows:
        item = {key: row[name] for key, name in HEADERS.items()}
        identity = [store, month.replace("-", ""), item["gtin"], item["sku"], item["item_id"]]
        item.update(
            store=store,
            month=month,
            period_start=start,
            period_end=end,
            row_id=json.dumps(identity, ensure_ascii=False, separators=(",", ":")),
        )
        output.append(item)
    if not output:
        raise ValueError("empty storage report")
    return validate_snapshot(
        dict(
            source=SOURCE,
            stores=[store],
            rows=output,
            reports=[dict(store=store, month=month, rows=len(output))],
            rejected=[],
        )
    )


class ReportReader:
    def __init__(self, gateway: WalmartGateway, actor: Actor, store: str) -> None:
        self.gateway = gateway
        self.actor = actor
        self.store = store

    def get(self, operation: str, **params: Any) -> Any:
        result = self.gateway.call(self.store, operation, actor=self.actor, params=params)
        if result.status_code != 200 or result.provider_error is not None:
            raise GatewayError("WALMART_REPORT_READ_FAILED")
        return result

    def list_ready(self, typ: str) -> list[Record]:
        return ready(
            self.get("report_requests_list", reportType=typ, requestStatus="READY").data, typ
        )

    def download(self, meta: Record) -> list[dict[str, str]]:
        result = self.get("report_download", requestId=meta["requestId"])
        if not result.zip_bytes:
            raise ValueError("missing ZIP")
        return records(result.zip_bytes)

    def fees(self) -> Record:
        seen: set[str] = set()
        result: Record = dict(source=SOURCE, stores=[self.store], rows=[], reports=[], rejected=[])
        for meta in self.list_ready("WFS_STORAGE_FEE")[:3]:
            try:
                month = month_of(meta)
            except ValueError:
                # A list response can omit the original request window.
                if any(k in meta for k in ("dataStartTime", "requestBody", "reportRequestBody")):
                    continue
                detail = self.get("report_request_status_get", requestId=meta["requestId"]).data
                checked = ready(detail, "WFS_STORAGE_FEE")
                if len(checked) != 1 or checked[0]["requestId"] != meta["requestId"]:
                    continue
                try:
                    month = month_of(checked[0])
                except ValueError:
                    continue
            if month in seen:
                continue
            seen.add(month)
            try:
                part = storage(self.store, month, self.download(meta))
            except (ValueError, KeyError, csv.Error, zipfile.BadZipFile):
                result["rejected"].append(dict(store=self.store, month=month))
            else:
                result["reports"].extend(part["reports"])
                result["rows"].extend(part["rows"])
            if len(seen) >= 3:
                break
        if not result["reports"]:
            raise ValueError("no verified full month")
        return validate_snapshot(result)

    def current_items(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        items = self.gateway.pages(
            self.store,
            actor=self.actor,
            contract=PageContract(
                operation="items_list",
                items_path=("ItemResponse",),
                mode="offset",
                total_path=("totalItems",),
                identity_path=("sku",),
                strict_snapshot=True,
            ),
            page_size=50,
            max_pages=100,
            max_items=5000,
            run_id=uuid4().hex,
        )
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("invalid item")
            price = item.get("price") or {}
            fields = {
                "SKU": "sku",
                "WPID": "wpid",
                "GTIN": "gtin",
                "Product Name": "productName",
                "Lifecycle Status": "lifecycleStatus",
                "Publish Status": "publishedStatus",
                "Primary Image URL": "primaryImageUrl",
                "UPC": "upc",
                "Brand": "brand",
            }
            row = {label: str(item.get(key) or "") for label, key in fields.items()}
            row["Item ID"] = str(item.get("itemId") or item.get("martItemId") or "")
            if isinstance(price, dict):
                row["Price"] = str(price.get("amount", ""))
            rows.append(row)
        return rows

    def products(self) -> Record:
        reports = self.list_ready("ITEM")
        items = self.download(reports[0]) if reports else self.current_items()
        observed = (
            reports[0].get("requestSubmissionDate") if reports else datetime.now(UTC).isoformat()
        )
        by_id: dict[tuple[str, str], Record] = {}
        for item in items:
            identity = (item["SKU"], item["Item ID"])
            if not all(identity) or identity in by_id:
                raise ValueError("ambiguous item")
            by_id[identity] = dict(store=self.store, item=item, itemObservedAt=observed, extra={})
        return dict(rows=list(by_id.values()), source="ITEM" if reports else "items_list")

    def promotions(self) -> Record:
        reports = self.list_ready("PROMO")
        if not reports:
            raise ValueError("no promotion report")
        rows = self.download(reports[0])
        if any(not row.get("SKU") or not row.get("Item ID") for row in rows):
            raise ValueError("promo identity missing")
        return dict(rows=rows, observedAt=reports[0].get("requestSubmissionDate"))

    def quality(self, skus: list[str]) -> Record:
        # Query-only POST. One call per explicit selection, never loop over a 1/min budget.
        result = self.gateway.call(
            self.store,
            "insights_listing_quality_items",
            actor=self.actor,
            body={"skus": skus, "limit": len(skus)},
        )
        if result.status_code != 200 or result.provider_error is not None:
            raise GatewayError("WALMART_QUALITY_READ_FAILED")
        payload = result.data
        if isinstance(payload, dict):
            payload = payload.get("payload", payload)
        if isinstance(payload, dict):
            payload = payload.get("items", payload.get("itemDetails"))
        if not isinstance(payload, list):
            raise ValueError("unknown listing quality response")
        return {
            "rows": [
                entry
                for entry in payload
                if isinstance(entry, dict)
                and entry.get("sku") in skus
                and entry.get("itemId") is not None
                and isinstance(entry.get("attributes"), list)
            ],
            "observedAt": datetime.now(UTC).isoformat(),
        }
