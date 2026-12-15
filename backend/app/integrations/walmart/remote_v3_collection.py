"""Page-wise V3 collection with the existing verified JSONL/CSV archive contract.

No credentials, remote shell, SCP or write operation. Only all-success runs become
visible to downstream consumers. A recovered archive never makes provider calls.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.integrations.walmart.collector import _sanitize
from app.integrations.walmart.contracts import canonical_json, sha256_hex
from app.integrations.walmart.gateway import Actor, WalmartGateway, reviewed_store_id_map
from app.integrations.walmart.gtin_input import GTIN_RE, ensure_worker_gtin_limit
from app.integrations.walmart.remote_daily import convert_verified_run
from app.integrations.walmart.remote_dispatch import (
    ALLOWED_KEYS,
    REMOTE_COLLECTION_STORES,
    RUN_PATTERN,
    DispatchRejected,
    collection_store_codes,
    verify_result,
)
from app.integrations.walmart.remote_recovery import _converted_files
from app.modules.walmart_scf.child_gateway import build_child_gateway

PAGE_SIZE = 100
MAX_PAGES = 100
MAX_ROWS = 100000
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_RUN_SECONDS = 40 * 60
WINDOW_DAYS = 90


def _rows(key: str, data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or "payload" not in data:
        raise DispatchRejected("REMOTE_V3_RESPONSE_SHAPE_INVALID")
    payload = data["payload"]
    if key in {"wfs_inventory", "inventory_log"}:
        name = "inventory" if key == "wfs_inventory" else "inventoryLog"
        if not isinstance(payload, dict) or name not in payload:
            raise DispatchRejected("REMOTE_V3_RESPONSE_SHAPE_INVALID")
        payload = payload[name]
    if (
        not isinstance(payload, list)
        or len(payload) > PAGE_SIZE
        or any(not isinstance(row, dict) for row in payload)
    ):
        raise DispatchRejected("REMOTE_V3_RESPONSE_SHAPE_INVALID")
    return payload


def _total(data: dict[str, Any]) -> int | None:
    headers = data.get("headers")
    if headers is None:
        return None
    if not isinstance(headers, dict):
        raise DispatchRejected("REMOTE_V3_RESPONSE_SHAPE_INVALID")
    total = headers.get("totalCount")
    if total is None:
        return None
    if isinstance(total, str) and total.isascii() and total.isdecimal() and len(total) <= 8:
        total = int(total)
    if type(total) is not int or not 0 <= total <= MAX_ROWS:
        raise DispatchRejected("REMOTE_V3_TOTAL_INVALID")
    return total


def _empty(key: str) -> dict[str, Any]:
    if key == "wfs_inventory":
        return {"payload": {"inventory": []}}
    if key == "inventory_log":
        return {"payload": {"inventoryLog": []}}
    return {"payload": []}


class PageCollector:
    def __init__(
        self,
        gateway: WalmartGateway,
        *,
        store: str,
        operations: frozenset[str],
        guard: Callable[[], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.gateway = gateway
        self.store = store
        self.actor = Actor.system(
            "walmart-remote-collection-v3", operations=operations, store_codes={store}
        )
        self.guard = guard
        self.clock = clock
        self.deadline = clock() + MAX_RUN_SECONDS
        self.pages: dict[str, int] = {}
        self.rows: dict[str, int] = {}
        self.redactions = 0

    def check(self) -> None:
        self.guard()
        if self.clock() >= self.deadline:
            raise DispatchRejected("REMOTE_V3_COLLECTION_DEADLINE")

    def collect(
        self,
        key: str,
        base: dict[str, Any],
        output: Path | None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        total: int | None = None
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            self.check()
            params = {**base, "limit": PAGE_SIZE, "offset": len(rows)}
            try:
                result = self.gateway.call(self.store, key, actor=self.actor, params=params)
            except Exception:
                raise DispatchRejected("REMOTE_V3_PAGE_FAILED") from None
            self.check()
            if result.status_code != 204 and not result.ok:
                raise DispatchRejected("REMOTE_V3_PAGE_FAILED")
            data = _empty(key) if result.status_code == 204 else result.data
            # Never emit credential-bearing or unsanitized response text.
            data, hits = _sanitize(data)
            self.redactions += hits
            page = _rows(key, data)
            count = _total(data)
            if count is not None:
                if total is not None and total != count:
                    raise DispatchRejected("REMOTE_V3_TOTAL_CHANGED")
                total = count
            digest = sha256_hex(page)
            if page and digest in seen:
                raise DispatchRejected("REMOTE_V3_REPEATED_PAGE")
            seen.add(digest)
            rows.extend(page)
            self.pages[key] = self.pages.get(key, 0) + 1
            self.rows[key] = self.rows.get(key, 0) + len(page)
            if self.rows[key] > MAX_ROWS or (total is not None and len(rows) > total):
                raise DispatchRejected("REMOTE_V3_TOTAL_INVALID")
            if output is not None:
                _append(
                    output,
                    {
                        "params": params,
                        "body": data,
                        "status_code": result.status_code,
                        "request_id": result.request_id,
                    },
                )
            if total is not None:
                if len(rows) == total:
                    return rows
                if not page:
                    raise DispatchRejected("REMOTE_V3_INCOMPLETE_PAGING")
            elif len(page) < PAGE_SIZE:
                return rows
        raise DispatchRejected("REMOTE_V3_PAGE_LIMIT")


def _append(path: Path, value: dict[str, Any]) -> None:
    line = canonical_json(value) + b"\n"
    if path.stat().st_size + len(line) > MAX_FILE_BYTES:
        raise DispatchRejected("REMOTE_V3_ARCHIVE_LIMIT")
    with path.open("ab") as handle:
        handle.write(line)


def _gtin_source(
    path: Path, store_id: str, inventory: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_item: dict[str, set[str]] = {}
    for row in inventory:
        info = row.get("itemInformation")
        if not isinstance(info, dict):
            continue
        item = str(info.get("itemID") or info.get("itemId") or "")
        gtin = str(info.get("gtin") or "")
        if item and GTIN_RE.fullmatch(gtin):
            by_item.setdefault(item, set()).add(gtin)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        source = list(csv.DictReader(handle))
    if not source or len(source) > MAX_ROWS:
        raise DispatchRejected("REMOTE_V3_GTIN_INPUT_INVALID")
    resolved = []
    for row in source:
        if row.get("store_id") != store_id:
            raise DispatchRejected("REMOTE_V3_GTIN_SCOPE_INVALID")
        item = row.get("item_id") or ""
        gtin = (row.get("gtin") or "").strip()
        candidates = by_item.get(item, set())
        if not gtin and len(candidates) == 1:
            gtin = next(iter(candidates))
        resolved.append({"item_id": item, "gtin": gtin})
    ensure_worker_gtin_limit([row["gtin"] for row in resolved])
    return resolved


def _inventory_log(
    collector: PageCollector,
    *,
    source: list[dict[str, Any]],
    start: date,
    end: date,
    output: Path,
    mapping: Path,
) -> None:
    queried: set[str] = set()
    for item in source:
        gtin = item["gtin"]
        if not gtin:
            status = "SKIPPED_NO_GTIN"
        elif not GTIN_RE.fullmatch(gtin):
            status = "INVALID_GTIN"
        elif gtin in queried:
            status = "DUPLICATE_GTIN"
        else:
            collector.collect(
                "inventory_log",
                {
                    "gtin": gtin,
                    "fromDate": start.isoformat() + "T00:00:00Z",
                    "toDate": end.isoformat() + "T23:59:59Z",
                },
                output,
            )
            queried.add(gtin)
            status = "SUCCESS"
        _append(mapping, {**item, "status": status})
    if not queried:
        raise DispatchRejected("REMOTE_V3_GTIN_DEPENDENCY_MISSING")


def recover_local_collection(
    *,
    store: str,
    store_id: str,
    run_id: str,
    operations: tuple[str, ...],
    archive_root: Path,
    require_v3: bool = True,
) -> dict[str, Any]:
    if (
        store not in REMOTE_COLLECTION_STORES
        or not RUN_PATTERN.fullmatch(run_id)
        or not store_id.isdecimal()
        or not archive_root.is_absolute()
        or archive_root.is_symlink()
    ):
        raise DispatchRejected("REMOTE_V3_ARCHIVE_INVALID")
    local = archive_root / store / run_id
    if local.parent.is_symlink():
        raise DispatchRejected("REMOTE_V3_ARCHIVE_INVALID")
    verified = verify_result(local, run_id=run_id)
    manifest = json.loads((local / "manifest.json").read_text(encoding="utf-8"))
    if (
        (require_v3 and manifest.get("execution_route") != "child-v3")
        or manifest.get("store_id") != store_id
        or manifest.get("store_code", store) != store
        or manifest.get("endpoints_requested") != list(operations)
    ):
        raise DispatchRejected("REMOTE_V3_ARCHIVE_SCOPE_INVALID")
    output = archive_root / "daily"
    count = _converted_files(output, manifest, store_id, run_id)
    if count is None:
        conversion = convert_verified_run(
            run_dir=local, output_root=output, run_id=run_id, store_id=store_id
        )
        count = conversion["files"]
    return {
        "store_code": store,
        "run_id": run_id,
        "status": "verified",
        "files_verified": verified["files_verified"],
        "files_converted": count,
        "remote_cleaned": False,
    }


def collect_v3(
    *,
    store: str,
    store_id: str,
    run_id: str,
    operations: tuple[str, ...],
    archive_root: Path,
    day: date,
    gtin_csv: Path | None,
    guard: Callable[[], None],
) -> dict[str, Any]:
    if (
        not RUN_PATTERN.fullmatch(run_id)
        or not store_id.isdecimal()
        or reviewed_store_id_map(os.environ).get(store_id) != store
        or store not in collection_store_codes()
        or not operations
        or len(set(operations)) != len(operations)
        or not set(operations) <= ALLOWED_KEYS
        or (
            "inbound_shipment_items" in operations
            and (
                "inbound_shipments" not in operations
                or operations.index("inbound_shipments")
                > operations.index("inbound_shipment_items")
            )
        )
        or not archive_root.is_absolute()
        or archive_root.is_symlink()
    ):
        raise DispatchRejected("REMOTE_V3_SCOPE_INVALID")
    allowed = frozenset(operations)
    if "inventory_log" in allowed:
        allowed = allowed | {"wfs_inventory"}
        if gtin_csv is None:
            raise DispatchRejected("REMOTE_V3_GTIN_DEPENDENCY_MISSING")
    parent = archive_root / store
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink():
        raise DispatchRejected("REMOTE_V3_ARCHIVE_INVALID")
    destination = parent / run_id
    if destination.exists() or destination.is_symlink():
        raise DispatchRejected("REMOTE_ARCHIVE_ALREADY_EXISTS")
    try:
        # A run ID is consumed before any provider request; never restart it.
        (parent / ("." + run_id + ".claim")).mkdir(mode=0o700)
    except FileExistsError:
        raise DispatchRejected("REMOTE_ALREADY_UNKNOWN") from None
    stage = Path(tempfile.mkdtemp(prefix=".v3-stage-", dir=parent))
    try:
        raw = stage / "raw"
        raw.mkdir(mode=0o700)
        gateway, transport = build_child_gateway(stores=frozenset({store}), operations=allowed)
        collector = PageCollector(gateway, store=store, operations=allowed, guard=guard)
        collector.check()
        transport.readiness(store)
        start = day - timedelta(days=WINDOW_DAYS)
        start_ms = int(datetime.combine(start, datetime.min.time(), tzinfo=UTC).timestamp() * 1000)
        end_ms = (
            int(
                datetime.combine(
                    day + timedelta(days=1), datetime.min.time(), tzinfo=UTC
                ).timestamp()
                * 1000
            )
            - 1
        )
        outcomes = {}
        inventory: list[dict[str, Any]] | None = None
        shipments: list[dict[str, Any]] | None = None
        for key in operations:
            output = raw / (key + ".jsonl")
            output.touch(mode=0o600)
            if key == "wfs_inventory":
                inventory = collector.collect(key, {}, output)
            elif key == "inbound_shipments":
                shipments = collector.collect(
                    key, {"fromCreatedDate": start_ms, "toCreatedDate": end_ms}, output
                )
            elif key == "inbound_shipment_items":
                if shipments is None:
                    raise DispatchRejected("REMOTE_V3_SHIPMENT_DEPENDENCY_MISSING")
                ids = set()
                for shipment in shipments:
                    identifier = shipment.get("shipmentId") or shipment.get("shipment_id")
                    if type(identifier) not in (str, int) or not identifier:
                        raise DispatchRejected("REMOTE_V3_SHIPMENT_ID_MISSING")
                    identifier = str(identifier)
                    if identifier not in ids:
                        collector.collect(key, {"shipmentId": identifier}, output)
                        ids.add(identifier)
            else:
                assert gtin_csv is not None
                if inventory is None:
                    with gtin_csv.open(encoding="utf-8-sig", newline="") as handle:
                        missing = any(
                            not (row.get("gtin") or "").strip() for row in csv.DictReader(handle)
                        )
                    inventory = collector.collect("wfs_inventory", {}, None) if missing else []
                mapping = raw / "inventory_log_items.jsonl"
                mapping.touch(mode=0o600)
                _inventory_log(
                    collector,
                    source=_gtin_source(gtin_csv, store_id, inventory),
                    start=start,
                    end=day,
                    output=output,
                    mapping=mapping,
                )
            outcomes[key] = {
                "status": "SUCCESS",
                "rows": collector.rows.get(key, 0),
                "pages": collector.pages.get(key, 0),
            }
            if key == "wfs_inventory":
                outcomes[key]["total_count"] = len(inventory or [])
        collector.check()
        files = {}
        for path in sorted(raw.iterdir()):
            files["raw/" + path.name] = {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size,
            }
        manifest = {
            "manifest_version": 2,
            "execution_route": "child-v3",
            "status": "SUCCESS",
            "store_code": store,
            "store_id": store_id,
            "run_id": run_id,
            "date": day.isoformat(),
            "endpoints_requested": list(operations),
            "endpoints": outcomes,
            "credential_files_read": 0,
            "auth_failed": False,
            "redactions": collector.redactions,
            "files": files,
        }
        encoded = canonical_json(manifest)
        (stage / "manifest.json").write_bytes(encoded)
        hashes = {key: value["sha256"] for key, value in files.items()}
        hashes["manifest.json"] = hashlib.sha256(encoded).hexdigest()
        (stage / "SHA256SUMS").write_text(
            "".join(f"{digest}  {name}\n" for name, digest in sorted(hashes.items())),
            encoding="ascii",
        )
        verify_result(stage, run_id=run_id)
        collector.check()
        if destination.exists() or destination.is_symlink():
            raise DispatchRejected("REMOTE_ARCHIVE_ALREADY_EXISTS")
        os.rename(stage, destination)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return recover_local_collection(
        store=store,
        store_id=store_id,
        run_id=run_id,
        operations=operations,
        archive_root=archive_root,
    )
